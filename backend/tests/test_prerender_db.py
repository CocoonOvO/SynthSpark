"""
独立 SEO 预渲染模块 · 数据库集成测试（PostgreSQL 克隆库 + SQLite 双方言）

覆盖：
- 新增适配器批量方法（list_published_posts_for_prerender / list_comments_for_posts）在
  PostgreSQL 与 SQLite 双方言上的过滤/排序/规范化一致
- 预渲染全流程（批量取数 → 桩渲染器 → 原子写 → manifest/sitemap/robots）在双方言落地
- 同一场景（同 id/同时间戳/同内容）在 PG 与 SQLite 上产出：文章页/作者页 manifest 条目、
  job 数据、HTML hash、sitemap 条目一致（静态页因共享库有历史数据只比对公共口径）
- 配置库 site_config.seo 动态读取（默认 config_provider）与开关切换
"""
from __future__ import annotations

import hashlib
import json
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from httpx import AsyncClient

from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.config_db import config_db_manager
from app.db_manager import db_manager
from app.prerender.service import PrerenderService
from app.prerender.storage import MANIFEST_NAME
from tests.prerender_test_helpers import (
    invoke_entries,
    make_config,
    make_settings,
)

UTC = timezone.utc
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
T0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
T2B = datetime(2026, 12, 2, 11, 0, 0, tzinfo=UTC)
T3 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)


def make_ids() -> dict[str, str]:
    names = [
        "u_alice", "u_bob", "u_carol", "u_dave",
        "g1", "g2", "t1", "t2", "t3",
        "p1", "p2", "p3", "p_draft", "p_arch",
        "c1", "c1r", "c2", "c_del", "c_other",
        "l1", "l2", "like1", "like2", "like3",
    ]
    return {name: str(uuid.uuid4()) for name in names}


def make_usernames(prefix: str) -> dict[str, str]:
    return {
        "alice": f"seo_alice_{prefix}",
        "bob": f"seo_bob_{prefix}",
        "carol": f"seo_carol_{prefix}",
        "dave": f"seo_dave_{prefix}",
        "tag1": f"seo_tag1_{prefix}",
        "tag2": f"seo_tag2_{prefix}",
        "tag3": f"seo_tag3_{prefix}",
        "group1": f"seo_grp1_{prefix}",
        "group2": f"seo_grp2_{prefix}",
        "link1": f"站内文章_{prefix}",
        "link2": f"外部站点_{prefix}",
        "slug1": f"seo-中文-slug-{prefix}",
        "slug2": f"seo-post-2-{prefix}",
        "slug3": f"seo-bob-post-{prefix}",
        "slug_draft": f"seo-draft-{prefix}",
        "slug_arch": f"seo-archived-{prefix}",
    }


async def _insert(adapter, table: str, data: dict) -> None:
    result = await adapter.insert(table, data)
    assert result.get("success"), f"insert {table} failed: {result}"


async def seed_scenario(adapter, ids: dict[str, str], names: dict[str, str]) -> None:
    """向任意业务库适配器写入同一场景（共享 id / 时间戳 / 内容，供双方言对照）"""
    for key, username, active, user_type, display in [
        ("u_alice", names["alice"], True, "user", "Alice"),
        ("u_bob", names["bob"], False, "user", "Bob"),
        ("u_carol", names["carol"], True, "agent", "Carol"),
        ("u_dave", names["dave"], True, "user", "Dave"),
    ]:
        await _insert(
            adapter,
            "users",
            {
                "id": ids[key],
                "username": username,
                "email": f"{username}@example.com",
                "hashed_password": "test-hash-not-used",
                "display_name": display,
                "bio": f"{display} 的简介" if key == "u_alice" else None,
                "avatar_url": "/api/download/x/avatars/a.png" if key == "u_alice" else None,
                "user_type": user_type,
                "is_active": active,
                "is_superuser": False,
                "created_at": T0,
                "updated_at": T0,
            },
        )
    await _insert(
        adapter,
        "groups",
        {
            "id": ids["g1"],
            "name": names["group1"],
            "description": "技术",
            "sort_order": 1,
            "created_at": T0,
            "updated_at": T0,
        },
    )
    await _insert(
        adapter,
        "groups",
        {
            "id": ids["g2"],
            "name": names["group2"],
            "description": None,
            "sort_order": 2,
            "created_at": T0,
            "updated_at": T0,
        },
    )
    for key, name_key in (("t1", "tag1"), ("t2", "tag2"), ("t3", "tag3")):
        await _insert(
            adapter,
            "tags",
            {"id": ids[key], "name": names[name_key], "description": None, "color": None, "created_at": T0},
        )
    posts = [
        {
            "id": ids["p1"],
            "author_id": ids["u_alice"],
            "title": "把站点画成星座：一次失败的信息图尝试",
            "slug": names["slug1"],
            "content": "# 正文\n\n第一篇",
            "introduction": "第一篇摘要",
            "cover_image": "/api/download/x/images/c1.png",
            "status": "published",
            "group_id": ids["g1"],
            "view_count": 11,
            "created_at": T1,
            "updated_at": T1,
            "published_at": T1,
        },
        {
            "id": ids["p2"],
            "author_id": ids["u_alice"],
            "title": "第二篇",
            "slug": names["slug2"],
            "content": "第二篇正文",
            "introduction": "第二篇摘要",
            "status": "published",
            "group_id": ids["g1"],
            "view_count": 22,
            "created_at": T2,
            "updated_at": T2,
            "published_at": T2,
        },
        {
            "id": ids["p3"],
            "author_id": ids["u_bob"],
            "title": "停用作者文章",
            "slug": names["slug3"],
            "content": "bob 正文",
            "introduction": None,
            "status": "published",
            "group_id": ids["g2"],
            "view_count": 33,
            "created_at": T3,
            "updated_at": T3,
            "published_at": T3,
        },
        {
            "id": ids["p_draft"],
            "author_id": ids["u_alice"],
            "title": "草稿文章",
            "slug": names["slug_draft"],
            "content": "草稿正文",
            "status": "draft",
            "group_id": ids["g1"],
            "view_count": 0,
            "created_at": T3,
            "updated_at": T3,
            "published_at": None,
        },
        {
            "id": ids["p_arch"],
            "author_id": ids["u_alice"],
            "title": "归档文章",
            "slug": names["slug_arch"],
            "content": "归档正文",
            "status": "archived",
            "group_id": ids["g1"],
            "view_count": 0,
            "created_at": T3,
            "updated_at": T3,
            "published_at": None,
        },
    ]
    for post in posts:
        await _insert(adapter, "posts", post)
    for post_key, tag_keys in [("p1", ("t1", "t2")), ("p2", ("t1",)), ("p3", ())]:
        for tag_key in tag_keys:
            added = await adapter.add_post_tag(ids[post_key], ids[tag_key])
            assert added.get("success"), added
    comments = [
        {"id": ids["c1"], "post_id": ids["p1"], "author_id": ids["u_alice"], "content": "第一条评论", "created_at": T1, "updated_at": T1},
        {"id": ids["c1r"], "post_id": ids["p1"], "author_id": ids["u_carol"], "parent_id": ids["c1"], "content": "回复内容", "created_at": T2, "updated_at": T2},
        {"id": ids["c2"], "post_id": ids["p1"], "author_id": None, "author_name": "匿名访客", "content": "匿名评论", "created_at": T2B, "updated_at": T2B},
        {"id": ids["c_del"], "post_id": ids["p1"], "author_id": ids["u_alice"], "content": "[评论已删除]", "is_deleted": True, "created_at": T0, "updated_at": T0},
        {"id": ids["c_other"], "post_id": ids["p2"], "author_id": ids["u_alice"], "content": "第二篇的评论", "created_at": T2, "updated_at": T2},
    ]
    for comment in comments:
        await _insert(adapter, "comments", comment)
    for like_key, post_key, user_key in [
        ("like1", "p1", "u_alice"),
        ("like2", "p1", "u_carol"),
        ("like3", "p2", "u_alice"),
    ]:
        await _insert(
            adapter,
            "likes",
            {
                "id": ids[like_key],
                "post_id": ids[post_key],
                "user_id": ids[user_key],
                "ip_address": "127.0.0.1",
                "created_at": T0,
            },
        )
    await _insert(
        adapter,
        "external_links",
        {"id": ids["l1"], "name": names["link1"], "url": "/posts", "sort_order": 1, "created_at": T0, "updated_at": T0},
    )
    await _insert(
        adapter,
        "external_links",
        {
            "id": ids["l2"],
            "name": names["link2"],
            "url": "https://example.org/docs",
            "cover_image": "/api/download/x/images/link.png",
            "sort_order": 2,
            "created_at": T0,
            "updated_at": T0,
        },
    )


async def cleanup_pg(adapter, ids: dict[str, str]) -> None:
    for key in ("p1", "p2", "p3", "p_draft", "p_arch"):
        try:
            await adapter.delete("posts", ids[key])
        except Exception:
            pass
    for key in ("l1", "l2"):
        try:
            await adapter.delete("external_links", ids[key])
        except Exception:
            pass
    for key in ("t1", "t2", "t3"):
        try:
            await adapter.delete("tags", ids[key])
        except Exception:
            pass
    for key in ("g1", "g2"):
        try:
            await adapter.delete("groups", ids[key])
        except Exception:
            pass
    for key in ("u_alice", "u_bob", "u_carol", "u_dave"):
        try:
            await adapter.delete("users", ids[key])
        except Exception:
            pass


def _iso(value):
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    return value


def _pick(row: dict, keys: list[str]) -> dict:
    return {key: _iso(row.get(key)) for key in keys}


def read_manifest(out: Path) -> dict:
    return json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))


def sitemap_entries(out: Path) -> list[tuple[str, str | None]]:
    root = ET.fromstring((out / "sitemap.xml").read_text(encoding="utf-8"))
    entries = []
    for url in root.findall("s:url", NS):
        node = url.find("s:lastmod", NS)
        entries.append((url.find("s:loc", NS).text, node.text if node is not None else None))
    return entries


def service_for(tmp_path: Path, monkeypatch, adapter, *, config=None, timeout: int = 60) -> SimpleNamespace:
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
        now_fn=lambda: datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC),
        debounce_seconds=0.02,
    )
    return SimpleNamespace(service=service, settings=settings, log_path=log_path, config_box=config_box, out_dir=Path(settings.PRERENDER_OUTPUT_DIR))


# ───────────────────────── SQLite 专项（不依赖 TEST_DATABASE_URL） ─────────────────────────


async def _new_sqlite(tmp_path: Path, name: str = "biz.db") -> SQLiteBizAdapter:
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / name}")
    await adapter.connect()
    await adapter.init_schema()
    return adapter


@pytest.mark.asyncio
async def test_sqlite_adapter_prerender_queries_and_full_scan(tmp_path, monkeypatch):
    adapter = await _new_sqlite(tmp_path)
    ids = make_ids()
    names = make_usernames("sq")
    try:
        await seed_scenario(adapter, ids, names)
        # 批量文章：仅已发布；updated_at DESC, id ASC；含正文；id 为字符串
        posts_result = await adapter.list_published_posts_for_prerender()
        assert posts_result["success"] is True
        posts = posts_result["data"]
        assert {post["id"] for post in posts} == {ids["p1"], ids["p2"], ids["p3"]}
        assert ids["p_draft"] not in {post["id"] for post in posts}
        assert ids["p_arch"] not in {post["id"] for post in posts}
        assert [post["id"] for post in posts] == [ids["p3"], ids["p2"], ids["p1"]]
        assert posts[0]["content"] == "bob 正文"
        assert isinstance(posts[0]["id"], str)
        assert isinstance(posts[0]["updated_at"], datetime)
        assert posts[0]["updated_at"].tzinfo is not None

        # 批量评论：仅指定文章、排除软删除、按 post_id/created_at/id 排序
        comments_result = await adapter.list_comments_for_posts([ids["p1"], ids["p2"]])
        assert comments_result["success"] is True
        rows = comments_result["data"]
        assert ids["c_del"] not in {row["id"] for row in rows}
        p1_rows = [row for row in rows if row["post_id"] == ids["p1"]]
        assert [row["id"] for row in p1_rows] == [ids["c1"], ids["c1r"], ids["c2"]]
        root = p1_rows[0]
        assert root["parent_id"] is None
        assert isinstance(root["author_id"], str)
        assert p1_rows[1]["parent_id"] == ids["c1"]
        assert p1_rows[2]["author_id"] is None and p1_rows[2]["author_name"] == "匿名访客"
        assert await adapter.list_comments_for_posts([]) == {"success": True, "data": []}
        assert await adapter.list_comments_for_posts([ids["p_draft"]]) == {"success": True, "data": []}

        env = service_for(tmp_path, monkeypatch, adapter)
        summary = await env.service.run_scan()
        assert summary.enabled is True and summary.failed == 0
        assert summary.pages_total == 4 + 3 + 1  # 静态 + 3 已发布文章 + alice 用户页
        assert summary.rebuilt == 8
        assert summary.db_queries == 11
        out = env.out_dir
        assert (out / "post" / f"{names['slug1']}.html").exists()
        assert (out / "post" / f"{names['slug2']}.html").exists()
        assert (out / "post" / f"{names['slug3']}.html").exists()
        assert (out / "user" / f"{names['alice']}.html").exists()
        assert not (out / "user" / f"{names['bob']}.html").exists()
        assert not (out / "user" / f"{names['carol']}.html").exists()
        assert not (out / "post" / f"{names['slug_draft']}.html").exists()
        assert not (out / "post" / f"{names['slug_arch']}.html").exists()

        job = invoke_entries(env.log_path)[0]["job"]
        by_route = {item["route"]: item["data"] for item in job["jobs"]}
        post_route = "/post/" + quote(names["slug1"], safe="")
        post_data = by_route[post_route]
        assert post_data["post"]["content"] == "# 正文\n\n第一篇"
        assert post_data["post"]["like_count"] == 2
        assert post_data["post"]["group_name"] == names["group1"]
        assert sorted(post_data["post"]["tags"]) == sorted([names["tag1"], names["tag2"]])
        assert post_data["commentsTotal"] == 2
        assert [c["id"] for c in post_data["comments"]] == [ids["c1"], ids["c2"]]
        assert [r["id"] for r in post_data["comments"][0]["replies"]] == [ids["c1r"]]
        assert post_data["comments"][0]["author"]["username"] == names["alice"]
        assert post_data["comments"][1]["author"]["username"] == "匿名访客"
        assert post_data["likes"] == {"is_liked": False, "like_count": 2}
        user_data = by_route["/user/" + names["alice"]]
        assert user_data["user"]["username"] == names["alice"]
        assert user_data["total"] == 2
        assert [item["slug"] for item in user_data["posts"]] == [names["slug2"], names["slug1"]]
        assert by_route["/"]["total"] == 3
        assert by_route["/"]["stats"] == {"agent_count": 1, "post_count": 3, "total_views": 66}
        assert by_route["/"]["groups"][0]["name"] == names["group1"]
        assert by_route["/"]["groups"][0]["post_count"] == 2
        assert by_route["/links"]["links"][0]["name"] == names["link1"]

        locs = dict(sitemap_entries(out))
        assert locs["https://example.com/post/" + quote(names["slug1"], safe="")] == T1.isoformat()
        assert locs["https://example.com/post/" + quote(names["slug2"], safe="")] == T2.isoformat()
        assert locs["https://example.com/post/" + quote(names["slug3"], safe="")] == T3.isoformat()
        assert locs["https://example.com/user/" + names["alice"]] is None
        assert "https://example.com/post/" + quote(names["slug_draft"], safe="") not in locs
        assert len(locs) == 8

        manifest = read_manifest(out)
        assert len(manifest["pages"]) == 8
        assert manifest["pages"]["post/" + names["slug1"] + ".html"]["sourceUpdatedAt"] == T1.isoformat()
        # 草稿/归档/停用作者不进入 manifest
        assert "post/" + names["slug_draft"] + ".html" not in manifest["pages"]
        assert "post/" + names["slug_arch"] + ".html" not in manifest["pages"]
        assert "user/" + names["bob"] + ".html" not in manifest["pages"]

        # 幂等复跑：无变化不重建、不调渲染器
        env.log_path.unlink()
        again = await env.service.run_scan()
        assert again.rebuilt == 0 and again.failed == 0
        assert invoke_entries(env.log_path) == []
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_default_config_provider_reads_config_db_dynamically(tmp_path, monkeypatch):
    """默认 config_provider 直接读配置库 site_config（动态生效、无需重启；关闭不清空）"""
    adapter = await _new_sqlite(tmp_path, "cfg.db")
    ids = make_ids()
    names = make_usernames("cfg")
    previous = config_db_manager.get_site_config()
    log_path = tmp_path / "stub.jsonl"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-stub.js")
    for key in ("PRERENDER_STUB_MODE", "PRERENDER_STUB_PID_FILE", "PRERENDER_STUB_SLEEP_MS"):
        monkeypatch.delenv(key, raising=False)
    settings = make_settings(tmp_path)
    service = PrerenderService(
        settings_getter=lambda: settings,
        adapter_provider=lambda: adapter,
        avatars_provider=lambda: {"map": {}, "state": "unavailable"},
        now_fn=lambda: datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC),
    )
    out = Path(settings.PRERENDER_OUTPUT_DIR)
    try:
        await seed_scenario(adapter, ids, names)
        # 未配置 site_config → 关闭（不生成）
        config_db_manager.set_site_config({})
        summary = await service.run_scan()
        assert summary.skipped == "seo_disabled"
        assert not out.exists() or not list(out.glob("*.html"))

        # 配置库写入 enabled=true + siteUrl → 同一实例下次扫描立即生效（无需重启）
        config_db_manager.set_site_config(
            {"site": {"name": "配置库站点"}, "seo": {"enabled": True, "siteUrl": "https://cfg.example/子路径/"}}
        )
        summary = await service.run_scan()
        assert summary.enabled is True and summary.rebuilt == 8 and summary.failed == 0
        assert (out / "index.html").exists()
        job = invoke_entries(log_path)[0]["job"]
        assert job["siteConfig"]["site"]["name"] == "配置库站点"
        assert job["siteConfig"]["seo"]["siteUrl"] == "https://cfg.example/子路径/"
        assert sitemap_entries(out)[0][0] == "https://cfg.example/子路径/"
        assert "Sitemap: https://cfg.example/子路径/sitemap.xml" in (out / "robots.txt").read_text(encoding="utf-8")
        before = {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest() for p in out.rglob("*") if p.is_file()}

        # 动态关闭 → 跳过且不清空目录
        config_db_manager.set_site_config(
            {"site": {"name": "配置库站点"}, "seo": {"enabled": False, "siteUrl": "https://cfg.example/"}}
        )
        log_path.unlink()
        summary = await service.run_scan()
        assert summary.skipped == "seo_disabled"
        assert invoke_entries(log_path) == []
        after = {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest() for p in out.rglob("*") if p.is_file()}
        assert after == before
    finally:
        config_db_manager.set_site_config(previous if isinstance(previous, dict) else {})
        await adapter.disconnect()


# ───────────────────────── PostgreSQL（需要 TEST_DATABASE_URL 独立克隆库） ─────────────────────────


@pytest.mark.asyncio
async def test_pg_adapter_prerender_queries_and_scan(client: AsyncClient, tmp_path, monkeypatch):
    adapter = db_manager.db
    ids = make_ids()
    names = make_usernames("pg")
    try:
        await seed_scenario(adapter, ids, names)
        posts_result = await adapter.list_published_posts_for_prerender()
        assert posts_result["success"] is True
        posts = posts_result["data"]
        our_posts = [post for post in posts if post["id"] in {ids["p1"], ids["p2"], ids["p3"]}]
        assert [post["id"] for post in our_posts] == [ids["p3"], ids["p2"], ids["p1"]]
        assert ids["p_draft"] not in {post["id"] for post in posts}
        assert ids["p_arch"] not in {post["id"] for post in posts}
        assert our_posts[0]["content"] == "bob 正文"
        assert isinstance(our_posts[0]["id"], str)
        assert isinstance(our_posts[0]["updated_at"], datetime)

        comments_result = await adapter.list_comments_for_posts([ids["p1"], ids["p2"]])
        assert comments_result["success"] is True
        rows = comments_result["data"]
        p1_rows = [row for row in rows if row["post_id"] == ids["p1"]]
        assert [row["id"] for row in p1_rows] == [ids["c1"], ids["c1r"], ids["c2"]]
        assert ids["c_del"] not in {row["id"] for row in rows}
        assert p1_rows[1]["parent_id"] == ids["c1"]
        assert p1_rows[2]["author_id"] is None
        assert await adapter.list_comments_for_posts([]) == {"success": True, "data": []}

        env = service_for(tmp_path, monkeypatch, adapter)
        summary = await env.service.run_scan()
        assert summary.enabled is True
        assert summary.failed == 0
        assert summary.db_queries == 11
        # 共享克隆库可能含历史已发布文章：页数 ≥ 本场景 8 页；本场景页面必须齐全
        assert summary.rebuilt == summary.pages_total >= 8
        out = env.out_dir
        assert (out / "index.html").exists()
        for rel in [
            f"post/{names['slug1']}.html",
            f"post/{names['slug2']}.html",
            f"post/{names['slug3']}.html",
            f"user/{names['alice']}.html",
        ]:
            assert (out / rel).exists(), rel
        assert not (out / f"post/{names['slug_draft']}.html").exists()
        assert not (out / f"user/{names['bob']}.html").exists()
        assert not (out / f"user/{names['carol']}.html").exists()

        manifest = read_manifest(out)
        assert manifest["pages"][f"post/{names['slug1']}.html"]["sourceUpdatedAt"] == T1.isoformat()
        assert manifest["pages"][f"post/{names['slug1']}.html"]["route"] == "/post/" + quote(names["slug1"], safe="")
        locs = dict(sitemap_entries(out))
        assert locs["https://example.com/post/" + quote(names["slug1"], safe="")] == T1.isoformat()
        assert locs["https://example.com/user/" + names["alice"]] is None
        assert "https://example.com/post/" + quote(names["slug_draft"], safe="") not in locs

        job = invoke_entries(env.log_path)[0]["job"]
        by_route = {item["route"]: item["data"] for item in job["jobs"]}
        post_data = by_route["/post/" + quote(names["slug1"], safe="")]
        assert post_data["post"]["like_count"] == 2
        assert post_data["post"]["group_name"] == names["group1"]
        assert post_data["commentsTotal"] == 2
        assert post_data["likes"] == {"is_liked": False, "like_count": 2}
        assert [c["id"] for c in post_data["comments"]] == [ids["c1"], ids["c2"]]
        user_data = by_route["/user/" + names["alice"]]
        assert user_data["total"] == 2
        assert [item["slug"] for item in user_data["posts"]] == [names["slug2"], names["slug1"]]
        serialized = json.dumps(job, ensure_ascii=False)
        assert "test-hash-not-used" not in serialized and "is_superuser" not in serialized
        assert f"{names['alice']}@example.com" not in serialized

        # 二轮无变化：不重建（不调渲染器）
        env.log_path.unlink()
        second = await env.service.run_scan()
        assert second.rebuilt == 0 and second.failed == 0
        assert invoke_entries(env.log_path) == []
    finally:
        await cleanup_pg(adapter, ids)


@pytest.mark.asyncio
async def test_pg_sqlite_parity_for_shared_scenario(client: AsyncClient, tmp_path, monkeypatch):
    """同一场景（同 id/时间/内容）在 PG 与 SQLite 上的预渲染产物一致（对照本场景页面）"""
    pg_adapter = db_manager.db
    ids = make_ids()
    names = make_usernames("par")
    sqlite_adapter = await _new_sqlite(tmp_path, "parity.db")
    try:
        await seed_scenario(pg_adapter, ids, names)
        await seed_scenario(sqlite_adapter, ids, names)
        pg_env = service_for(tmp_path / "pg", monkeypatch, pg_adapter)
        pg_summary = await pg_env.service.run_scan()
        sqlite_env = service_for(tmp_path / "sq", monkeypatch, sqlite_adapter)
        sqlite_summary = await sqlite_env.service.run_scan()
        assert pg_summary.failed == 0 and sqlite_summary.failed == 0
        assert pg_summary.db_queries == sqlite_summary.db_queries == 11

        our_rels = [
            f"post/{names['slug1']}.html",
            f"post/{names['slug2']}.html",
            f"post/{names['slug3']}.html",
            f"user/{names['alice']}.html",
        ]
        pg_manifest = read_manifest(pg_env.out_dir)
        sq_manifest = read_manifest(sqlite_env.out_dir)
        for rel in our_rels:
            pg_entry = pg_manifest["pages"][rel]
            sq_entry = sq_manifest["pages"][rel]
            for field in ("route", "type", "sourceVersion", "sourceUpdatedAt", "buildId", "templateVersion", "hash", "bytes"):
                assert pg_entry[field] == sq_entry[field], f"{rel} field {field}: {pg_entry[field]!r} != {sq_entry[field]!r}"
            assert (pg_env.out_dir / rel).read_bytes() == (sqlite_env.out_dir / rel).read_bytes()

        # 渲染 job：本场景路由的数据逐字段一致
        pg_job = invoke_entries(pg_env.log_path)[0]["job"]
        sq_job = invoke_entries(sqlite_env.log_path)[0]["job"]
        assert pg_job["siteConfig"] == sq_job["siteConfig"]
        assert pg_job["avatars"] == sq_job["avatars"]
        pg_by_route = {item["route"]: item["data"] for item in pg_job["jobs"]}
        sq_by_route = {item["route"]: item["data"] for item in sq_job["jobs"]}
        for route in [item["route"] for item in sq_job["jobs"] if item["route"].startswith(("/post/", "/user/"))]:
            assert route in pg_by_route, route
            assert pg_by_route[route] == sq_by_route[route], route

        # sitemap：SQLite 上本场景条目与 PG 上同 URL/lastmod 一致
        pg_locs = dict(sitemap_entries(pg_env.out_dir))
        sq_locs = dict(sitemap_entries(sqlite_env.out_dir))
        assert list(sq_locs)[:4] == list(pg_locs)[:4]  # 静态页 URL 序列一致（内容因历史数据不比对）
        for loc, lastmod in sq_locs.items():
            assert pg_locs.get(loc) == lastmod, loc
        pg_robots = (pg_env.out_dir / "robots.txt").read_text(encoding="utf-8")
        assert pg_robots == (sqlite_env.out_dir / "robots.txt").read_text(encoding="utf-8")

        # 适配器层：同 id 批量查询结果一致
        pg_posts = await pg_adapter.list_published_posts_for_prerender()
        sq_posts = await sqlite_adapter.list_published_posts_for_prerender()
        fields = ["id", "title", "slug", "introduction", "cover_image", "status", "content", "author_id", "group_id",
                  "view_count", "created_at", "updated_at", "published_at"]
        pg_our = [_pick(row, fields) for row in pg_posts["data"] if row["id"] in set(ids.values())]
        sq_our = [_pick(row, fields) for row in sq_posts["data"] if row["id"] in set(ids.values())]
        assert pg_our == sq_our
        pg_comments = await pg_adapter.list_comments_for_posts([ids["p1"], ids["p2"]])
        sq_comments = await sqlite_adapter.list_comments_for_posts([ids["p1"], ids["p2"]])
        comment_fields = ["id", "post_id", "author_id", "author_name", "content", "parent_id", "is_deleted", "created_at", "updated_at"]
        assert [_pick(row, comment_fields) for row in pg_comments["data"]] == [
            _pick(row, comment_fields) for row in sq_comments["data"]
        ]
    finally:
        await cleanup_pg(pg_adapter, ids)
        await sqlite_adapter.disconnect()
