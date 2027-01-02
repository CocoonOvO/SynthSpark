"""
独立 SEO 预渲染模块 · HTTP 集成测试（PostgreSQL 独立克隆库；无 TEST_DATABASE_URL 时自动 skip）

覆盖：
- 装饰器挂钩经真实 FastAPI 路由生效：文章增改删/发布/下架、用户资料/删除、站点配置、
  分组/标签/外链、头像上传；失败请求不触发
- 任务板自动发布（complete_task）路径触发预渲染：任务创建→接取→草稿提交→complete 自动发布
  →扫描生成文章页/作者页/sitemap
- 站点配置保存（HTTP）→ 扫描读配置库 → 全量刷新；关闭开关 → 跳过且保留产物
- 文章发布/更新/下架/删除与用户资料/删除经 HTTP 操作后扫描产物随之更新/清理
"""
from __future__ import annotations

import hashlib
import json
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.config import get_settings
from app.config_db import config_db_manager
from app.db_manager import db_manager
from app.prerender.service import PrerenderService, prerender_service
from app.prerender.storage import MANIFEST_NAME
from tests.prerender_test_helpers import (
    invoke_entries,
    invoked_routes,
    make_config,
    make_settings,
)

NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
UTC = __import__("datetime").timezone.utc
T0 = __import__("datetime").datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)


@pytest_asyncio.fixture(autouse=True)
async def _prerender_dirty_cleanup():
    prerender_service.clear_dirty()
    yield
    prerender_service.clear_dirty()
    await prerender_service.stop()


def _scopes() -> list[str]:
    return prerender_service.dirty_scopes()


def _clear() -> None:
    prerender_service.clear_dirty()


def _read_manifest(out: Path) -> dict:
    return json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))


def _sitemap_locs(out: Path) -> list[str]:
    root = ET.fromstring((out / "sitemap.xml").read_text(encoding="utf-8"))
    return [url.find("s:loc", NS).text for url in root.findall("s:url", NS)]


def _snapshot(out: Path) -> dict[str, str]:
    return {
        str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(out.rglob("*"))
        if path.is_file()
    }


def _reset_log(path: Path) -> None:
    if path.exists():
        path.unlink()


def _make_service(tmp_path: Path, monkeypatch, adapter, *, config=None, timeout: int = 60):
    log_path = tmp_path / "stub.jsonl"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-stub.js")
    for key in ("PRERENDER_STUB_MODE", "PRERENDER_STUB_PID_FILE", "PRERENDER_STUB_SLEEP_MS"):
        monkeypatch.delenv(key, raising=False)
    settings = make_settings(tmp_path, timeout=timeout)
    config_box = {"value": config if config is not None else make_config(True, "https://example.com")}

    async def config_provider():
        return config_box["value"]

    service = PrerenderService(
        settings_getter=lambda: settings,
        config_provider=config_provider,
        adapter_provider=lambda: adapter,
        avatars_provider=lambda: {"map": {}, "state": "unavailable"},
        now_fn=lambda: __import__("datetime").datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC),
        debounce_seconds=0.02,
    )
    return SimpleNamespace(service=service, settings=settings, log_path=log_path, out_dir=Path(settings.PRERENDER_OUTPUT_DIR))


async def _minimal_sqlite(tmp_path: Path, username: str = "sqlite_author") -> SQLiteBizAdapter:
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'api_min.db'}")
    await adapter.connect()
    await adapter.init_schema()
    user_id = str(uuid.uuid4())
    post_id = str(uuid.uuid4())
    created = await adapter.insert(
        "users",
        {
            "id": user_id,
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": "x",
            "display_name": "SQLite 作者",
            "bio": "简介",
            "is_active": True,
            "is_superuser": False,
            "user_type": "user",
            "created_at": T0,
            "updated_at": T0,
        },
    )
    assert created.get("success"), created
    inserted = await adapter.insert(
        "posts",
        {
            "id": post_id,
            "author_id": user_id,
            "title": "SQLite 文章",
            "slug": f"sqlite-post-{username}",
            "content": "SQLite 正文",
            "introduction": "SQLite 摘要",
            "status": "published",
            "view_count": 3,
            "created_at": T0,
            "updated_at": T0,
            "published_at": T0,
        },
    )
    assert inserted.get("success"), inserted
    return adapter


# ───────────────────────── 触发装饰器覆盖（HTTP） ─────────────────────────


@pytest.mark.asyncio
async def test_http_write_endpoints_mark_dirty_scopes(client: AsyncClient, account_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "UPLOAD_DIR", str(tmp_path / "uploads"))
    previous_config = config_db_manager.get_site_config()
    normal = await account_factory(prefix="seo_http")
    admin = await account_factory(is_superuser=True, prefix="seo_http_admin")
    victim = await account_factory(prefix="seo_http_victim")
    try:
        # 文章：创建草稿 → 发布 → 更新 → 下架 → 删除；每次成功写入都标脏 posts
        created = await client.post(
            "/api/posts/",
            json={"title": "SEO 触发测试", "content": "正文", "status": "draft"},
            headers=normal["headers"],
        )
        assert created.status_code == 201, created.text
        post_id = created.json()["id"]
        assert "posts" in _scopes()
        _clear()

        published = await client.post(f"/api/posts/{post_id}/publish", headers=normal["headers"])
        assert published.status_code == 200, published.text
        assert "posts" in _scopes()
        _clear()

        updated = await client.put(
            f"/api/posts/{post_id}", json={"title": "SEO 触发测试（改）"}, headers=normal["headers"]
        )
        assert updated.status_code == 200, updated.text
        assert "posts" in _scopes()
        _clear()

        # 失败写入口不触发：非作者更新被 403 拒绝
        other = await account_factory(prefix="seo_http_other")
        denied = await client.put(
            f"/api/posts/{post_id}", json={"title": "越权"}, headers=other["headers"]
        )
        assert denied.status_code == 403
        assert _scopes() == []

        unpublished = await client.post(f"/api/posts/{post_id}/unpublish", headers=normal["headers"])
        assert unpublished.status_code == 200, unpublished.text
        assert "posts" in _scopes()
        _clear()

        deleted = await client.delete(f"/api/posts/{post_id}", headers=normal["headers"])
        assert deleted.status_code == 200, deleted.text
        assert "posts" in _scopes()
        _clear()

        # 校验失败（422，未进处理函数）不触发
        invalid = await client.post("/api/posts/", json={"title": ""}, headers=normal["headers"])
        assert invalid.status_code == 422
        assert _scopes() == []

        # 用户资料更新 / 头像上传 / 用户删除
        me = await client.put("/api/users/me", json={"bio": "新简介"}, headers=normal["headers"])
        assert me.status_code == 200, me.text
        assert "users" in _scopes()
        _clear()

        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        avatar = await client.post(
            "/api/upload/avatar",
            headers=normal["headers"],
            files={"file": ("avatar.png", png, "image/png")},
        )
        assert avatar.status_code == 200, avatar.text
        assert "users" in _scopes()
        _clear()

        # 非超管删除他人 → 403 不触发；超管删除 → 200 触发 users
        forbidden = await client.delete(f"/api/users/{victim['id']}", headers=normal["headers"])
        assert forbidden.status_code == 403
        assert _scopes() == []
        removed_user = await client.delete(f"/api/users/{victim['id']}", headers=admin["headers"])
        assert removed_user.status_code == 200, removed_user.text
        assert "users" in _scopes()
        _clear()

        # 站点配置保存（全量刷新）
        saved = await client.put(
            "/api/admin/site-config",
            json={"site": {"name": "HTTP 触发名称"}, "seo": {"enabled": False, "siteUrl": ""}},
            headers=admin["headers"],
        )
        assert saved.status_code == 200, saved.text
        assert "site_config" in _scopes()
        _clear()

        # 外链增改删
        link = await client.post(
            "/api/links/",
            json={"name": "触发外链", "url": "https://example.org/x", "sort_order": 1},
            headers=admin["headers"],
        )
        assert link.status_code == 201, link.text
        link_id = link.json()["id"]
        assert "links" in _scopes()
        _clear()
        link_put = await client.put(
            f"/api/links/{link_id}",
            json={"name": "触发外链（改）", "url": "https://example.org/y", "sort_order": 2},
            headers=admin["headers"],
        )
        assert link_put.status_code == 200, link_put.text
        assert "links" in _scopes()
        _clear()
        link_del = await client.delete(f"/api/links/{link_id}", headers=admin["headers"])
        assert link_del.status_code == 200, link_del.text
        assert "links" in _scopes()
        _clear()

        # 分组增改删
        group_name = f"seo-grp-{uuid.uuid4().hex[:8]}"
        group = await client.post(
            "/api/groups/", json={"name": group_name, "sort_order": 0}, headers=normal["headers"]
        )
        assert group.status_code == 201, group.text
        group_id = group.json()["id"]
        assert "groups" in _scopes()
        _clear()
        group_put = await client.put(
            f"/api/groups/{group_id}",
            json={"name": group_name + "-2", "sort_order": 1},
            headers=normal["headers"],
        )
        assert group_put.status_code == 200, group_put.text
        assert "groups" in _scopes()
        _clear()
        group_del = await client.delete(f"/api/groups/{group_id}", headers=normal["headers"])
        assert group_del.status_code == 200, group_del.text
        assert "groups" in _scopes()
        _clear()

        # 标签增改删
        tag_name = f"seo-tag-{uuid.uuid4().hex[:8]}"
        tag = await client.post("/api/tags/", json={"name": tag_name}, headers=normal["headers"])
        assert tag.status_code == 201, tag.text
        tag_id = tag.json()["id"]
        assert "tags" in _scopes()
        _clear()
        tag_put = await client.put(
            f"/api/tags/{tag_id}", json={"name": tag_name + "-2"}, headers=normal["headers"]
        )
        assert tag_put.status_code == 200, tag_put.text
        assert "tags" in _scopes()
        _clear()
        tag_del = await client.delete(f"/api/tags/{tag_id}", headers=normal["headers"])
        assert tag_del.status_code == 200, tag_del.text
        assert "tags" in _scopes()
        _clear()
    finally:
        config_db_manager.set_site_config(previous_config if isinstance(previous_config, dict) else {})


# ───────────────────────── 任务板自动发布路径 ─────────────────────────


@pytest.mark.asyncio
async def test_task_board_auto_publish_triggers_and_renders(client: AsyncClient, account_factory, tmp_path, monkeypatch):
    admin = await account_factory(is_superuser=True, prefix="seo_task_admin")
    agent = await account_factory(user_type="agent", prefix="seo_task_agent")
    suffix = uuid.uuid4().hex[:8]
    tag_name = f"seo-task-tag-{suffix}"
    group = await db_manager.db.insert("groups", {"name": f"seo-task-grp-{suffix}", "description": "任务组"})
    assert group.get("success"), group
    group_id = group["id"]
    task_id = None
    post_id = None
    try:
        created_task = await client.post(
            "/api/admin/tasks",
            json={
                "title": "SEO 自动发布任务",
                "description": "任务描述",
                "target_post_count": 1,
                "target_group_id": group_id,
                "target_tags": [tag_name],
                "post_requirements": [],
            },
            headers=admin["headers"],
        )
        assert created_task.status_code == 201, created_task.text
        task_id = created_task.json()["id"]

        claimed = await client.post(f"/api/tasks/{task_id}/claim", headers=agent["headers"])
        assert claimed.status_code == 200, claimed.text

        draft = await client.post(
            "/api/posts/",
            json={
                "title": f"任务文章 {suffix}",
                "content": "任务正文内容",
                "status": "draft",
                "group_id": group_id,
                "tags": [tag_name],
            },
            headers=agent["headers"],
        )
        assert draft.status_code == 201, draft.text
        draft_data = draft.json()
        post_id = draft_data["id"]
        slug = draft_data["slug"]
        assert draft_data["status"] == "draft"
        _clear()  # 忽略草稿创建触发的 posts 标记，单独验证 complete 是否触发

        completed = await client.post(
            f"/api/tasks/{task_id}/complete",
            json={"post_ids": [post_id]},
            headers=agent["headers"],
        )
        assert completed.status_code == 200, completed.text
        assert completed.json()["status"] == "completed"
        assert "posts" in _scopes()  # complete_task 自动发布路径已触发

        fetched = await client.get(f"/api/posts/{post_id}")
        assert fetched.status_code == 200 and fetched.json()["status"] == "published"

        env = _make_service(tmp_path, monkeypatch, db_manager.db)
        summary = await env.service.run_scan()
        assert summary.enabled is True
        out = env.out_dir
        post_rel = f"post/{slug}.html"
        assert (out / post_rel).exists()
        assert post_rel in _read_manifest(out)["pages"]
        encoded = quote(slug, safe="")
        assert f"https://example.com/post/{encoded}" in _sitemap_locs(out)
        user_rel = f"user/{agent['username']}.html"
        assert (out / user_rel).exists()
        assert f"https://example.com/user/{agent['username']}" in _sitemap_locs(out)

        jobs = invoke_entries(env.log_path)[0]["job"]["jobs"]
        by_route = {item["route"]: item["data"] for item in jobs}
        post_job = by_route[f"/post/{encoded}"]
        assert post_job["post"]["id"] == post_id
        assert post_job["post"]["status"] == "published"
        assert post_job["post"]["content"] == "任务正文内容"
        assert post_job["post"]["author_username"] == agent["username"]
        assert post_job["post"]["group_name"] == f"seo-task-grp-{suffix}"
        assert post_job["post"]["tags"] == [tag_name]
        user_job = by_route[f"/user/{agent['username']}"]
        assert user_job["total"] >= 1
        assert any(item["id"] == post_id for item in user_job["posts"])
        assert summary.failed == 0
    finally:
        if task_id:
            try:
                await db_manager.db.delete("tasks", task_id)
            except Exception:
                pass
        if post_id:
            try:
                await db_manager.db.delete("posts", post_id)
            except Exception:
                pass
        try:
            await db_manager.db.delete("groups", group_id)
        except Exception:
            pass
        try:
            # 该标签只被本测试的文章使用（文章删除后关联已级联清理）
            found = await db_manager.db.find("tags", filters={"name": tag_name}, limit=1)
            for tag in (found.get("data") or []) if isinstance(found, dict) else []:
                await db_manager.db.delete("tags", tag["id"])
        except Exception:
            pass


# ───────────────────────── 站点配置（HTTP + 真实配置库 → 扫描） ─────────────────────────


@pytest.mark.asyncio
async def test_http_site_config_drives_scan_full_refresh_and_switch(
    client: AsyncClient, account_factory, tmp_path, monkeypatch
):
    previous_config = config_db_manager.get_site_config()
    admin = await account_factory(is_superuser=True, prefix="seo_cfg_admin")
    adapter = await _minimal_sqlite(tmp_path)
    try:
        saved = await client.put(
            "/api/admin/site-config",
            json={"site": {"name": "HTTP 站点"}, "seo": {"enabled": True, "siteUrl": "https://example.com/http"}},
            headers=admin["headers"],
        )
        assert saved.status_code == 200, saved.text
        assert "site_config" in _scopes()
        _clear()

        log_path = tmp_path / "stub.jsonl"
        monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
        monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-stub.js")
        for key in ("PRERENDER_STUB_MODE", "PRERENDER_STUB_PID_FILE", "PRERENDER_STUB_SLEEP_MS"):
            monkeypatch.delenv(key, raising=False)
        settings = make_settings(tmp_path)
        # 不注入 config_provider：走默认实现（读配置库 site_config）
        service = PrerenderService(
            settings_getter=lambda: settings,
            adapter_provider=lambda: adapter,
            avatars_provider=lambda: {"map": {}, "state": "unavailable"},
            now_fn=lambda: __import__("datetime").datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC),
        )
        out = Path(settings.PRERENDER_OUTPUT_DIR)

        first = await service.run_scan()
        # 页面：/、/posts、/about、/links、post、user = 6
        assert first.enabled is True and first.rebuilt == 6 and first.failed == 0
        assert first.pages_total == 6 and first.rebuilt == 6
        job = invoke_entries(log_path)[0]["job"]
        assert job["siteConfig"]["site"]["name"] == "HTTP 站点"
        assert job["siteConfig"]["seo"]["siteUrl"] == "https://example.com/http"
        assert _sitemap_locs(out)[0] == "https://example.com/http/"
        assert "Sitemap: https://example.com/http/sitemap.xml" in (out / "robots.txt").read_text(encoding="utf-8")
        assert _read_manifest(out)["siteUrl"] == "https://example.com/http"
        assert "HTTP 站点" in (out / "index.html").read_text(encoding="utf-8")

        # 站点配置变更 → 全量刷新（源版本含站点配置）
        _reset_log(log_path)
        second_save = await client.put(
            "/api/admin/site-config",
            json={"site": {"name": "HTTP 站点 2"}, "seo": {"enabled": True, "siteUrl": "https://example.com/http"}},
            headers=admin["headers"],
        )
        assert second_save.status_code == 200, second_save.text
        second = await service.run_scan()
        assert second.rebuilt == second.pages_total == 6
        job2 = invoke_entries(log_path)[0]["job"]
        assert job2["siteConfig"]["site"]["name"] == "HTTP 站点 2"
        assert "HTTP 站点 2" in (out / "index.html").read_text(encoding="utf-8")
        assert "HTTP 站点 2" in (out / "post" / "sqlite-post-sqlite_author.html").read_text(encoding="utf-8")

        # 关闭开关 → 跳过（不清空目录、不调渲染器）
        before = _snapshot(out)
        _reset_log(log_path)
        off_save = await client.put(
            "/api/admin/site-config",
            json={"site": {"name": "HTTP 站点 2"}, "seo": {"enabled": False, "siteUrl": "https://example.com/http"}},
            headers=admin["headers"],
        )
        assert off_save.status_code == 200, off_save.text
        off = await service.run_scan()
        assert off.skipped == "seo_disabled"
        assert invoke_entries(log_path) == []
        assert _snapshot(out) == before
    finally:
        config_db_manager.set_site_config(previous_config if isinstance(previous_config, dict) else {})
        await adapter.disconnect()


# ───────────────────────── HTTP 文章/用户生命周期 → 扫描产物 ─────────────────────────


@pytest.mark.asyncio
async def test_http_post_and_user_lifecycle_reflected_in_prerender(
    client: AsyncClient, account_factory, tmp_path, monkeypatch
):
    user = await account_factory(prefix="seo_life")
    env = _make_service(tmp_path, monkeypatch, db_manager.db)
    out = env.out_dir
    baseline = await env.service.run_scan()
    assert baseline.enabled is True
    _reset_log(env.log_path)

    post_rel = None
    user_rel = f"user/{user['username']}.html"
    username = user["username"]
    try:
        draft = await client.post(
            "/api/posts/",
            json={"title": "生命周期文章", "content": "初始正文", "status": "draft"},
            headers=user["headers"],
        )
        assert draft.status_code == 201, draft.text
        post_id = draft.json()["id"]
        slug = draft.json()["slug"]
        post_rel = f"post/{slug}.html"
        encoded = quote(slug, safe="")
        post_url = f"https://example.com/post/{encoded}"
        user_url = f"https://example.com/user/{username}"

        scan = await env.service.run_scan()
        assert not (out / post_rel).exists()
        assert not (out / user_rel).exists()
        assert post_url not in _sitemap_locs(out)

        # 发布 → 生成文章页、作者页、sitemap
        assert (await client.post(f"/api/posts/{post_id}/publish", headers=user["headers"])).status_code == 200
        _reset_log(env.log_path)
        scan = await env.service.run_scan()
        assert (out / post_rel).exists() and (out / user_rel).exists()
        assert post_url in _sitemap_locs(out) and user_url in _sitemap_locs(out)
        routes = {route for jobs in invoked_routes(env.log_path) for route in jobs}
        assert f"/post/{encoded}" in routes and f"/user/{username}" in routes
        assert "初始正文" in (out / post_rel).read_text(encoding="utf-8")
        job = invoke_entries(env.log_path)[0]["job"]
        by_route = {item["route"]: item["data"] for item in job["jobs"]}
        assert by_route[f"/post/{encoded}"]["post"]["slug"] == slug
        assert by_route[f"/post/{encoded}"]["post"]["author_username"] == username

        # 更新标题 → 文章页/列表/作者页更新
        updated = await client.put(
            f"/api/posts/{post_id}", json={"title": "生命周期文章（改）"}, headers=user["headers"]
        )
        assert updated.status_code == 200, updated.text
        new_slug = updated.json()["slug"]
        assert new_slug  # 改标题未给 slug 时后端自动重生成 slug
        old_post_url, old_post_rel = post_url, post_rel
        if new_slug != slug:
            slug = new_slug
            post_rel = f"post/{slug}.html"
            encoded = quote(slug, safe="")
            post_url = f"https://example.com/post/{encoded}"
        _reset_log(env.log_path)
        scan = await env.service.run_scan()
        assert "生命周期文章（改）" in (out / post_rel).read_text(encoding="utf-8")
        assert "生命周期文章（改）" in (out / user_rel).read_text(encoding="utf-8")
        if post_rel != old_post_rel:
            assert not (out / old_post_rel).exists()
            assert old_post_url not in _sitemap_locs(out)
            assert post_url in _sitemap_locs(out)
        routes = {route for jobs in invoked_routes(env.log_path) for route in jobs}
        assert {"/", "/posts", f"/post/{encoded}", f"/user/{username}"} <= routes

        # 更新用户资料 → 文章页作者名与作者页更新
        assert (
            await client.put("/api/users/me", json={"display_name": "新显示名"}, headers=user["headers"])
        ).status_code == 200
        _reset_log(env.log_path)
        scan = await env.service.run_scan()
        job = invoke_entries(env.log_path)[0]["job"]
        by_route = {item["route"]: item["data"] for item in job["jobs"]}
        assert by_route[f"/post/{encoded}"]["post"]["author_name"] == "新显示名"
        assert by_route[f"/user/{username}"]["user"]["display_name"] == "新显示名"
        routes = {route for jobs in invoked_routes(env.log_path) for route in jobs}
        assert f"/post/{encoded}" in routes and f"/user/{username}" in routes

        # 下架 → 文章页/作者页/ sitemap 条目清理
        assert (await client.post(f"/api/posts/{post_id}/unpublish", headers=user["headers"])).status_code == 200
        _reset_log(env.log_path)
        scan = await env.service.run_scan()
        assert not (out / post_rel).exists()
        assert not (out / user_rel).exists()
        assert post_url not in _sitemap_locs(out)
        assert user_url not in _sitemap_locs(out)
        assert post_rel not in _read_manifest(out)["pages"]
        assert user_rel not in _read_manifest(out)["pages"]

        # 重新发布 → 补齐；随后删除用户（级联删文章）→ 文章页/作者页/ sitemap 清理
        assert (await client.post(f"/api/posts/{post_id}/publish", headers=user["headers"])).status_code == 200
        await env.service.run_scan()
        assert (out / post_rel).exists() and (out / user_rel).exists()
        _reset_log(env.log_path)
        deleted = await client.delete(f"/api/users/{user['id']}", headers=user["headers"])
        assert deleted.status_code == 200, deleted.text
        assert "users" in _scopes()
        scan = await env.service.run_scan()
        assert not (out / post_rel).exists()
        assert not (out / user_rel).exists()
        assert post_url not in _sitemap_locs(out)
        assert user_url not in _sitemap_locs(out)
        assert post_rel not in _read_manifest(out)["pages"]
    finally:
        # 用户若未删除则清理；文章随用户级联清理
        if db_manager.is_biz_db_ready:
            try:
                await db_manager.db.delete("users", user["id"])
            except Exception:
                pass
