"""
独立 SEO 预渲染服务 · 行为测试（内存适配器 + 真实子进程桩渲染器；不依赖业务库）

覆盖：
- 6 类公开页生成、job 数据口径（含评论预览/点赞/作者页全部文章/不外泄敏感字段）
- manifest 字段/构建版本/模板版本/源版本；sitemap / robots 内容与空 siteUrl 行为
- 增量重建（未变页不重建、改 1 篇只重建受影响页、易变计数不触发重建）
- 删除/下架/归档/用户停用清理 + 孤儿 html 清理 + sitemap 同步
- 开关动态语义（关=不生成不刷新不清空；重开=补齐/收敛）与 siteUrl 变化全量刷新
- 渲染器失败/坏输出/超时/单页隔离/恢复补偿；无半截文件；子进程无残留
- 触发异步不阻塞 + 合并 + 停止取消；单飞不重入；恶意 slug/username 路径安全；批量查询次数恒定
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from app.prerender import service as service_module
from app.prerender.service import PrerenderService, load_public_avatars
from app.prerender.storage import MANIFEST_NAME
from tests.prerender_test_helpers import (
    FakeAdapter,
    build_basic_dataset,
    invoke_entries,
    invoked_routes,
    make_config,
    make_settings,
)

FIXED_NOW = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def setup(
    tmp_path: Path,
    monkeypatch,
    adapter,
    *,
    config=None,
    settings=None,
    avatars=None,
    debounce: float = 0.02,
    timeout: int = 30,
    command: str | None = None,
):
    log_path = tmp_path / "stub.jsonl"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-stub.js")
    for key in ("PRERENDER_STUB_MODE", "PRERENDER_STUB_PID_FILE", "PRERENDER_STUB_SLEEP_MS"):
        monkeypatch.delenv(key, raising=False)
    settings_obj = settings or make_settings(tmp_path, command=command, timeout=timeout)
    config_box = {"value": config if config is not None else make_config(True, "https://example.com")}
    avatars_box = {"value": avatars if avatars is not None else {"map": {}, "state": "unavailable"}}

    async def config_provider():
        return config_box["value"]

    service = PrerenderService(
        settings_getter=lambda: settings_obj,
        config_provider=config_provider,
        adapter_provider=lambda: adapter,
        avatars_provider=lambda: avatars_box["value"],
        now_fn=lambda: FIXED_NOW,
        debounce_seconds=debounce,
    )
    return SimpleNamespace(
        service=service,
        settings=settings_obj,
        log_path=log_path,
        config_box=config_box,
        avatars_box=avatars_box,
        out_dir=Path(settings_obj.PRERENDER_OUTPUT_DIR),
    )


def read_manifest(out_dir: Path) -> dict:
    return json.loads((out_dir / MANIFEST_NAME).read_text(encoding="utf-8"))


def sitemap_locs(out_dir: Path) -> list[tuple[str, str | None]]:
    root = ET.fromstring((out_dir / "sitemap.xml").read_text(encoding="utf-8"))
    result = []
    for url in root.findall("s:url", NS):
        loc = url.find("s:loc", NS).text
        lastmod_node = url.find("s:lastmod", NS)
        result.append((loc, lastmod_node.text if lastmod_node is not None else None))
    return result


def snapshot(out_dir: Path) -> dict[str, tuple[str, int]]:
    result = {}
    for path in sorted(out_dir.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            result[str(path.relative_to(out_dir))] = (
                hashlib.sha256(data).hexdigest(),
                path.stat().st_mtime_ns,
            )
    return result


def clear_log(log_path: Path) -> None:
    if log_path.exists():
        log_path.unlink()


# ───────────────────────── 全量生成 / job 数据 ─────────────────────────


@pytest.mark.asyncio
async def test_scan_generates_all_public_pages_and_contract_job(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    avatars = {
        "map": {"alice": {"rows": ["0" * 16] * 16, "userId": "u-alice", "updatedAt": "2027-01-01T00:00:00Z"}},
        "state": "ready",
    }
    config = make_config(True, "https://example.com", site={"name": "合成火花"})
    env = setup(tmp_path, monkeypatch, adapter, config=config, avatars=avatars)
    summary = await env.service.run_scan(triggered_by=["test"])

    assert summary.skipped == ""
    assert summary.enabled is True
    assert summary.pages_total == 8
    assert summary.rebuilt == 8
    assert summary.failed == 0
    assert summary.removed == 0
    assert summary.sitemap_written is True
    assert summary.robots_written is True
    assert summary.db_queries == len(adapter.calls) == 11
    assert summary.triggered_by == ["test"]

    out = env.out_dir
    expected_files = {
        "index.html",
        "posts.html",
        "about.html",
        "links.html",
        "post/bob-post.html",
        "post/sample-post-2.html",
        "post/把站点画成星座一次失败的信息图尝试.html",
        "user/alice.html",
    }
    html_files = {str(p.relative_to(out)) for p in out.rglob("*.html")}
    assert html_files == expected_files
    assert not (out / "user" / "bob.html").exists()
    assert not (out / "user" / "carol.html").exists()
    assert not (out / "post" / "draft-post.html").exists()

    # manifest 字段与文件一致
    manifest = read_manifest(out)
    assert manifest["version"] == 1
    assert manifest["templateVersion"] == 1
    assert manifest["buildId"] == "/assets/index-stub.js"
    assert manifest["siteUrl"] == "https://example.com"
    assert manifest["generatedAt"] == FIXED_NOW.isoformat()
    assert set(manifest["pages"]) == expected_files
    for rel, entry in manifest["pages"].items():
        assert entry["path"] == rel
        assert entry["type"] in ("home", "posts", "post", "user", "about", "links")
        assert entry["route"].startswith("/")
        assert entry["sourceVersion"].startswith("sha256:")
        assert entry["templateVersion"] == 1
        assert entry["buildId"] == "/assets/index-stub.js"
        assert entry["generatedAt"] == FIXED_NOW.isoformat()
        data = (out / rel).read_bytes()
        assert entry["bytes"] == len(data)
        assert entry["hash"] == "sha256:" + hashlib.sha256(data).hexdigest()
    assert manifest["pages"]["index.html"]["type"] == "home"
    assert manifest["pages"]["index.html"]["route"] == "/"
    assert manifest["pages"]["posts.html"]["route"] == "/posts"
    assert manifest["pages"]["about.html"]["type"] == "about"
    assert manifest["pages"]["links.html"]["type"] == "links"
    post_one = manifest["pages"]["post/把站点画成星座一次失败的信息图尝试.html"]
    assert post_one["type"] == "post"
    assert post_one["route"] == "/post/" + quote("把站点画成星座一次失败的信息图尝试", safe="")
    assert post_one["sourceUpdatedAt"] == "2026-12-01T10:00:00+00:00"
    assert manifest["pages"]["user/alice.html"]["type"] == "user"
    assert manifest["pages"]["user/alice.html"]["route"] == "/user/alice"

    # sitemap：静态页 + 全部已发布文章（含 lastmod）+ 有已发布文章的作者页；无草稿/停用作者页/查询页
    locs = sitemap_locs(out)
    assert [loc for loc, _ in locs] == [
        "https://example.com/",
        "https://example.com/posts",
        "https://example.com/about",
        "https://example.com/links",
        "https://example.com/post/bob-post",
        "https://example.com/post/sample-post-2",
        "https://example.com/post/" + quote("把站点画成星座一次失败的信息图尝试", safe=""),
        "https://example.com/user/alice",
    ]
    assert [lastmod for _, lastmod in locs] == [
        None,
        None,
        None,
        None,
        "2026-12-03T10:00:00+00:00",
        "2026-12-02T10:00:00+00:00",
        "2026-12-01T10:00:00+00:00",
        None,
    ]
    for loc, _ in locs:
        assert "?" not in loc and "draft" not in loc and "/profile" not in loc and "/search" not in loc
    robots = (out / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://example.com/sitemap.xml" in robots
    assert "Disallow: /api/" in robots and "Disallow: /search" in robots

    # 渲染 CLI 调用：一次批量；job 契约与数据口径
    invokes = invoke_entries(env.log_path)
    assert len(invokes) == 1
    job = invokes[0]["job"]
    assert job["version"] == 1
    assert job["siteConfig"] == config
    assert job["avatars"] == avatars
    jobs = job["jobs"]
    assert [item["route"] for item in jobs] == [
        "/",
        "/posts",
        "/about",
        "/links",
        "/post/bob-post",
        "/post/sample-post-2",
        "/post/" + quote("把站点画成星座一次失败的信息图尝试", safe=""),
        "/user/alice",
    ]
    by_route = {item["route"]: item["data"] for item in jobs}

    home = by_route["/"]
    assert [item["slug"] for item in home["posts"]] == ["bob-post", "sample-post-2", "把站点画成星座一次失败的信息图尝试"]
    assert home["total"] == 3
    assert home["stats"] == {"agent_count": 1, "post_count": 3, "total_views": 66}
    assert [g["name"] for g in home["groups"]] == ["技术笔记", "观念"]
    assert [g["post_count"] for g in home["groups"]] == [2, 1]
    assert [t["name"] for t in home["tags"]] == ["像素", "开源仓库调研", "未使用"]
    assert [t["post_count"] for t in home["tags"]] == [2, 1, 0]
    home_post = home["posts"][2]
    assert home_post["id"] == "p-1"
    assert home_post["title"] == "把站点画成星座：一次失败的信息图尝试"
    assert home_post["introduction"] == "第一篇摘要"
    assert home_post["cover_image"] == "/api/download/u-alice/images/c1.png"
    assert home_post["author_name"] == "Alice" and home_post["author_username"] == "alice"
    assert home_post["author_type"] == "user" and home_post["author_avatar"] == "/api/download/u-alice/avatars/a.png"
    assert home_post["tags"] == ["像素", "开源仓库调研"]
    assert home_post["group_id"] == "g-1" and home_post["group_name"] == "技术笔记"
    assert home_post["view_count"] == 11 and home_post["like_count"] == 2
    assert home_post["created_at"] == "2026-12-01T10:00:00+00:00"
    assert home_post["status"] == "published"
    assert by_route["/posts"]["total"] == 3
    assert len(by_route["/posts"]["posts"]) == 3
    assert by_route["/about"] == {}
    links = by_route["/links"]["links"]
    assert [item["name"] for item in links] == ["站内文章", "外部站点"]
    assert links[1]["url"] == "https://example.org/docs"
    assert links[1]["cover_image"] == "/api/download/u-alice/images/link.png"

    post_one_data = by_route["/post/" + quote("把站点画成星座一次失败的信息图尝试", safe="")]
    post = post_one_data["post"]
    assert post["content"] == "# 正文\n\n第一篇文章"
    assert post["slug"] == "把站点画成星座一次失败的信息图尝试"
    assert post["like_count"] == 2
    assert post_one_data["likes"] == {"is_liked": False, "like_count": 2}
    assert post_one_data["commentsTotal"] == 2
    comments = post_one_data["comments"]
    assert [c["id"] for c in comments] == ["c-1", "c-2"]
    assert comments[0]["author"] == {
        "id": "u-alice",
        "username": "alice",
        "display_name": "Alice",
        "avatar_url": "/api/download/u-alice/avatars/a.png",
    }
    assert comments[0]["content"] == "第一条评论"
    assert comments[0]["reply_count"] == 1 and comments[0]["total_reply_count"] == 1
    assert [r["id"] for r in comments[0]["replies"]] == ["c-1-1"]
    assert comments[0]["replies"][0]["author"]["username"] == "carol"
    assert comments[1]["author"] == {
        "id": "anonymous",
        "username": "匿名访客",
        "display_name": None,
        "avatar_url": None,
    }
    assert all(c["id"] != "c-deleted" for c in comments + comments[0]["replies"])
    post_bob = by_route["/post/bob-post"]["post"]
    assert post_bob["author_name"] == "Bob" and post_bob["author_username"] == "bob"
    assert by_route["/post/bob-post"]["comments"] == []
    assert by_route["/post/bob-post"]["commentsTotal"] == 0
    user_data = by_route["/user/alice"]
    assert user_data["user"]["username"] == "alice"
    assert user_data["user"]["display_name"] == "Alice"
    assert user_data["user"]["bio"] == "Alice 的简介"
    assert user_data["user"]["user_type"] == "user"
    assert user_data["total"] == 2
    assert [item["slug"] for item in user_data["posts"]] == ["sample-post-2", "把站点画成星座一次失败的信息图尝试"]
    # 敏感字段不外泄
    serialized = json.dumps(job, ensure_ascii=False)
    for forbidden in ("hashed_password", "secret-hash", "is_superuser", "token_version", "@example.com", "email"):
        assert forbidden not in serialized
    for key in ("email", "is_superuser", "is_active", "hashed_password", "token_version"):
        assert key not in user_data["user"]


# ───────────────────────── 增量重建 ─────────────────────────


def make_many_posts(count: int = 10, users: int = 1) -> FakeAdapter:
    adapter = FakeAdapter()
    for index in range(users):
        adapter.add_user(f"u-{index}", f"author{index}", display_name=f"Author {index}")
    for index in range(1, count + 1):
        user_index = (index - 1) % users
        day = 1 + (index % 27)
        adapter.add_post(
            f"p-{index:03d}",
            author_id=f"u-{user_index}",
            title=f"文章 {index}",
            slug=f"post-{index}",
            content=f"正文 {index}",
            group_id="g-1",
            updated_at=f"2026-12-{day:02d}T10:00:{index:02d}+00:00",
            tags=("像素",),
        )
    adapter.add_group("g-1", "技术")
    adapter.add_tag("t-1", "像素")
    return adapter


@pytest.mark.asyncio
async def test_incremental_unchanged_pages_not_rebuilt_and_precise_dependencies(tmp_path, monkeypatch):
    adapter = make_many_posts(10)
    env = setup(tmp_path, monkeypatch, adapter)
    first = await env.service.run_scan()
    assert first.rebuilt == 4 + 10 + 1
    assert first.db_queries == 11
    assert len(invoke_entries(env.log_path)) == 1
    out = env.out_dir
    before = snapshot(out)

    # 未变化：不调渲染器、不改任何文件（含 manifest/sitemap/robots）
    clear_log(env.log_path)
    second = await env.service.run_scan()
    assert second.rebuilt == 0 and second.failed == 0 and second.removed == 0
    assert second.sitemap_written is False and second.robots_written is False
    assert invoke_entries(env.log_path) == []
    assert snapshot(out) == before
    assert second.db_queries == 11

    # 只改最旧一篇（不在最新 3/6 列表里）：只重建文章页 + 作者页；sitemap 更新 lastmod；
    # 首页/列表/其它文章/其它作者页保持不变
    oldest = adapter.posts[0]
    oldest["title"] = "文章 1（改）"
    oldest["updated_at"] = "2026-11-01T00:00:00+00:00"
    clear_log(env.log_path)
    third = await env.service.run_scan()
    assert third.rebuilt == 2
    assert third.failed == 0
    assert invoked_routes(env.log_path) == [["/post/post-1", "/user/author0"]]
    assert third.sitemap_written is True
    after = snapshot(out)
    assert after["post/post-1.html"] != before["post/post-1.html"]
    assert after["user/author0.html"] != before["user/author0.html"]
    assert after["index.html"] == before["index.html"]
    assert after["posts.html"] == before["posts.html"]
    assert after["post/post-2.html"] == before["post/post-2.html"]
    assert after["post/post-10.html"] == before["post/post-10.html"]
    # sitemap lastmod 跟着 updated_at 变
    locs = dict(sitemap_locs(out))
    assert locs["https://example.com/post/post-1"] == "2026-11-01T00:00:00+00:00"

    # 改最新一篇标题（不动 updated_at）：首页/列表/文章页/作者页重建；sitemap 内容不变不重写；其它文章页不动
    before2 = snapshot(out)
    newest = adapter.posts[-1]
    assert newest["id"] == "p-010"
    newest["title"] = "文章 10（改）"
    clear_log(env.log_path)
    fourth = await env.service.run_scan()
    assert fourth.rebuilt == 4
    assert invoked_routes(env.log_path) == [["/", "/posts", "/post/post-10", "/user/author0"]]
    assert fourth.sitemap_written is False
    after2 = snapshot(out)
    assert after2["post/post-5.html"] == before2["post/post-5.html"]
    assert after2["sitemap.xml"] == before2["sitemap.xml"]


@pytest.mark.asyncio
async def test_volatile_counters_and_comments_do_not_trigger_rebuild_but_refresh_on_next_render(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    await env.service.run_scan()
    out = env.out_dir
    before = snapshot(out)
    clear_log(env.log_path)

    # 易变计数/评论/点赞变化：不触发重建（未变化页不重建）
    adapter.posts[0]["view_count"] = 999
    adapter.add_like("p-1", "u-bob")
    adapter.add_comment("c-new", post_id="p-1", content="新评论", author_id="u-alice", created_at="2027-01-01T00:00:00+00:00")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 0 and summary.failed == 0
    assert invoke_entries(env.log_path) == []
    assert summary.sitemap_written is False
    assert snapshot(out) == before

    # 下一次因内容变化重建时，快照取到最新评论/点赞/阅读数
    target_post = next(post for post in adapter.posts if post["id"] == "p-1")
    target_post["title"] = target_post["title"] + "（更新）"
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt >= 1
    jobs = invoke_entries(env.log_path)[0]["job"]["jobs"]
    post_job = next(item for item in jobs if item["route"].startswith("/post/") and item["data"]["post"]["id"] == "p-1")
    assert post_job["data"]["post"]["view_count"] == 999
    assert post_job["data"]["likes"]["like_count"] == 3
    assert post_job["data"]["commentsTotal"] == 3
    assert any(comment["id"] == "c-new" for comment in post_job["data"]["comments"])


# ───────────────────────── 删除 / 下架 / 归档 / 用户停用清理 ─────────────────────────


@pytest.mark.asyncio
async def test_delete_unpublish_archive_and_user_deactivation_cleanup(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    await env.service.run_scan()
    out = env.out_dir

    # 孤儿 html 清理（不在 manifest 也不在期望集合）
    (out / "post" / "rogue.html").write_text("<html>rogue</html>", encoding="utf-8")
    (out / "user" / "rogue.html").write_text("<html>rogue</html>", encoding="utf-8")
    cleanup_summary = await env.service.run_scan()
    assert cleanup_summary.rebuilt == 0
    assert cleanup_summary.removed == 2
    assert not (out / "post" / "rogue.html").exists()
    assert not (out / "user" / "rogue.html").exists()

    # 删除已发布文章（停用作者的 bob-post）
    adapter.posts[:] = [post for post in adapter.posts if post["id"] != "p-3"]
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.removed == 1
    assert not (out / "post" / "bob-post.html").exists()
    manifest = read_manifest(out)
    assert "post/bob-post.html" not in manifest["pages"]
    assert "https://example.com/post/bob-post" not in dict(sitemap_locs(out))
    routes = [route for jobs in invoked_routes(env.log_path) for route in jobs]
    assert "/post/bob-post" not in routes
    assert "/" in routes and "/posts" in routes

    # 下架（published → draft）：文章页与 sitemap 条目移除，首页/列表/作者页重建
    adapter.posts[1]["status"] = "draft"  # p-2
    adapter.posts[1]["updated_at"] = "2027-01-01T00:00:00+00:00"
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.removed == 1
    assert not (out / "post" / "sample-post-2.html").exists()
    assert "https://example.com/post/sample-post-2" not in dict(sitemap_locs(out))
    assert "/post/sample-post-2" not in {route for jobs in invoked_routes(env.log_path) for route in jobs}
    assert "user/alice.html" in {rel for rel in read_manifest(out)["pages"]}

    # 归档（published → archived）：最后只剩 0 篇 alice 已发布文章 → 文章页 + 用户页 + sitemap 作者页清理
    adapter.posts[0]["status"] = "archived"  # p-1
    adapter.posts[0]["updated_at"] = "2027-01-01T00:00:00+00:00"
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.removed == 2
    assert not (out / "post" / "把站点画成星座一次失败的信息图尝试.html").exists()
    assert not (out / "user" / "alice.html").exists()
    manifest = read_manifest(out)
    assert "user/alice.html" not in manifest["pages"]
    assert [loc for loc, _ in sitemap_locs(out)] == [
        "https://example.com/",
        "https://example.com/posts",
        "https://example.com/about",
        "https://example.com/links",
    ]

    # 重新发布草稿：文章页 + 作者页 + sitemap 补齐
    draft = next(post for post in adapter.posts if post["id"] == "p-draft")
    draft["status"] = "published"
    draft["published_at"] = draft["updated_at"] = "2027-01-02T00:00:00+00:00"
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 4  # home, posts, post/draft-post, user/alice
    routes = {route for jobs in invoked_routes(env.log_path) for route in jobs}
    assert routes == {"/", "/posts", "/post/draft-post", "/user/alice"}
    assert (out / "post" / "draft-post.html").exists()
    assert (out / "user" / "alice.html").exists()
    assert "https://example.com/post/draft-post" in dict(sitemap_locs(out))
    assert "https://example.com/user/alice" in dict(sitemap_locs(out))

    # 用户停用：用户页与 sitemap 作者页移除（文章页仍保留，作者信息按公开列表口径）
    alice = next(user for user in adapter.users if user["id"] == "u-alice")
    alice["is_active"] = False
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.removed == 1
    assert not (out / "user" / "alice.html").exists()
    assert (out / "post" / "draft-post.html").exists()
    assert "https://example.com/user/alice" not in dict(sitemap_locs(out))
    assert "user/alice.html" not in read_manifest(out)["pages"]


# ───────────────────────── 开关动态语义 / siteUrl ─────────────────────────


@pytest.mark.asyncio
async def test_seo_disabled_is_noop_does_not_clear_and_reenable_converges(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    config = env.config_box["value"]
    config["site"] = {"name": "旧名字"}
    await env.service.run_scan()
    out = env.out_dir
    before = snapshot(out)
    assert (out / "index.html").exists()
    clear_log(env.log_path)

    # 关闭开关：改数据/改配置/触发都不生成、不刷新、不清理、不调渲染器
    env.config_box["value"] = {"site": {"name": "新名字"}, "seo": {"enabled": False, "siteUrl": "https://example.com"}}
    adapter.add_post(
        "p-new",
        author_id="u-alice",
        title="关闭期间新增",
        slug="added-while-off",
        content="正文",
        updated_at="2027-01-01T00:00:00+00:00",
    )
    adapter.posts[:] = [post for post in adapter.posts if post["id"] != "p-2"]
    summary = await env.service.run_scan()
    assert summary.enabled is False and summary.skipped == "seo_disabled"
    assert summary.rebuilt == 0 and summary.removed == 0
    assert invoke_entries(env.log_path) == []
    assert snapshot(out) == before  # 已有目录完全保留（含 sitemap/robots/manifest）

    env.service.mark_dirty("posts")
    flush_summary = await env.service.flush_now()
    assert flush_summary.skipped == "seo_disabled"
    assert invoke_entries(env.log_path) == []
    assert snapshot(out) == before

    # 重开（同一进程、无需重启）：周期扫描/触发补齐新增、清理删除、更新配置
    env.config_box["value"] = {"site": {"name": "新名字"}, "seo": {"enabled": True, "siteUrl": "https://example.com"}}
    clear_log(env.log_path)
    summary = await env.service.run_scan(triggered_by=["periodic"])
    assert summary.enabled is True and summary.failed == 0
    assert summary.rebuilt == 8  # 全部页因站点配置改动重建
    assert summary.removed == 1  # p-2 移除
    assert (out / "post" / "added-while-off.html").exists()
    assert not (out / "post" / "sample-post-2.html").exists()
    assert "https://example.com/post/added-while-off" in dict(sitemap_locs(out))
    assert "https://example.com/post/sample-post-2" not in dict(sitemap_locs(out))


@pytest.mark.asyncio
async def test_site_url_empty_skips_sitemap_and_omits_robots_sitemap_line(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter, config=make_config(True, ""))
    out = env.out_dir
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8
    assert summary.sitemap_written is False
    assert not (out / "sitemap.xml").exists()
    assert (out / "robots.txt").exists()
    assert "Sitemap:" not in (out / "robots.txt").read_text(encoding="utf-8")
    manifest = read_manifest(out)
    assert manifest["siteUrl"] is None
    job = invoke_entries(env.log_path)[0]["job"]
    assert job["siteConfig"]["seo"]["siteUrl"] == ""
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "canonical" not in html

    # 配置 siteUrl（带尾斜杠/子路径）→ 全量重建 + sitemap/robots 出现；canonical 由渲染器按 siteConfig 产出
    clear_log(env.log_path)
    env.config_box["value"] = make_config(True, "https://example.com/blog/")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8
    assert summary.sitemap_written is True
    assert summary.robots_written is True
    locs = sitemap_locs(out)
    assert locs[0][0] == "https://example.com/blog/"
    assert "https://example.com/blog/post/bob-post" in [loc for loc, _ in locs]
    robots = (out / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://example.com/blog/sitemap.xml" in robots
    assert read_manifest(out)["siteUrl"] == "https://example.com/blog"
    html = (out / "about.html").read_text(encoding="utf-8")
    assert 'rel="canonical" href="https://example.com/blog/about"' in html

    # siteUrl 清空 → 页面重建（无假 URL），sitemap 跳过写入（旧文件保留、hash/mtime 不变），robots 去掉 Sitemap 行
    sitemap_before = snapshot(out)["sitemap.xml"]
    clear_log(env.log_path)
    env.config_box["value"] = make_config(True, "")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8
    assert summary.sitemap_written is False
    assert snapshot(out)["sitemap.xml"] == sitemap_before
    assert "Sitemap:" not in (out / "robots.txt").read_text(encoding="utf-8")
    assert "canonical" not in (out / "about.html").read_text(encoding="utf-8")
    assert read_manifest(out)["siteUrl"] is None

    # 非法 siteUrl（javascript:）→ 同空处理，不产生危险输出
    clear_log(env.log_path)
    env.config_box["value"] = make_config(True, "javascript:alert(1)")
    summary = await env.service.run_scan()
    assert summary.sitemap_written is False
    assert "Sitemap:" not in (out / "robots.txt").read_text(encoding="utf-8")
    for path in out.rglob("*"):
        if path.is_file():
            assert "javascript:" not in path.read_text(encoding="utf-8", errors="ignore")


@pytest.mark.asyncio
async def test_invalid_site_url_fresh_output_dir_creates_no_sitemap(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter, config=make_config(True, "javascript:alert(1)"))
    summary = await env.service.run_scan()
    out = env.out_dir
    assert summary.rebuilt == 8
    assert not (out / "sitemap.xml").exists()
    assert "Sitemap:" not in (out / "robots.txt").read_text(encoding="utf-8")
    assert read_manifest(out)["siteUrl"] is None
    for path in out.rglob("*"):
        if path.is_file():
            assert "javascript:" not in path.read_text(encoding="utf-8", errors="ignore")


# ───────────────────────── 渲染器失败 / 容错 / 恢复 ─────────────────────────


@pytest.mark.asyncio
async def test_global_renderer_failure_skips_without_partial_files_then_recovers(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    out = env.out_dir

    monkeypatch.setenv("PRERENDER_STUB_MODE", "global-fail")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 0
    assert summary.failed == 8
    assert list(out.rglob("*.html")) == []
    assert list(out.rglob(".prerender-tmp-*")) == []
    assert len(invoke_entries(env.log_path)) == 1  # 全局错误不做逐页重试风暴

    for mode in ("no-output", "bad-json", "ok-false"):
        clear_log(env.log_path)
        monkeypatch.setenv("PRERENDER_STUB_MODE", mode)
        summary = await env.service.run_scan()
        assert summary.rebuilt == 0
        assert summary.failed == 8
        assert list(out.rglob("*.html")) == []
        assert len(invoke_entries(env.log_path)) == 1
        assert read_manifest(out)["pages"] == {}

    # 渲染器恢复：下一次扫描补齐全部页面
    monkeypatch.delenv("PRERENDER_STUB_MODE", raising=False)
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8 and summary.failed == 0
    assert len(invoke_entries(env.log_path)) == 1
    assert len(read_manifest(out)["pages"]) == 8
    assert (out / "index.html").exists()


@pytest.mark.asyncio
async def test_single_page_failures_isolated_and_recovered(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    out = env.out_dir

    # 单页错误（带 jobIndex/route）：剔除该页后重试其余页
    monkeypatch.setenv("PRERENDER_STUB_MODE", "fail-route:/post/bob-post")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 7
    assert summary.failed == 1
    assert not (out / "post" / "bob-post.html").exists()
    assert "post/bob-post.html" not in read_manifest(out)["pages"]
    assert len(invoke_entries(env.log_path)) == 2
    assert len(invoked_routes(env.log_path)[0]) == 8
    assert len(invoked_routes(env.log_path)[1]) == 7

    # 恢复后只补失败的那一页
    monkeypatch.delenv("PRERENDER_STUB_MODE", raising=False)
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1 and summary.failed == 0
    assert invoked_routes(env.log_path) == [["/post/bob-post"]]
    assert (out / "post" / "bob-post.html").exists()
    assert "post/bob-post.html" in read_manifest(out)["pages"]


@pytest.mark.asyncio
async def test_bad_html_and_missing_result_isolated_and_extra_result_ignored(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    out = env.out_dir

    monkeypatch.setenv("PRERENDER_STUB_MODE", "bad-html:/about")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 7 and summary.failed == 1
    assert not (out / "about.html").exists()
    assert "about.html" not in read_manifest(out)["pages"]

    monkeypatch.delenv("PRERENDER_STUB_MODE", raising=False)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1 and summary.failed == 0
    assert (out / "about.html").exists()

    # 渲染器少返回一页
    monkeypatch.setenv("PRERENDER_STUB_MODE", "omit:/links")
    (out / "links.html").unlink()
    summary = await env.service.run_scan()
    assert summary.rebuilt == 0 and summary.failed == 1
    assert not (out / "links.html").exists()
    monkeypatch.delenv("PRERENDER_STUB_MODE", raising=False)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1 and summary.failed == 0
    assert (out / "links.html").exists()

    # 渲染器塞入未请求路由 / 恶意 file 路径：一律忽略，不写出目录
    monkeypatch.setenv("PRERENDER_STUB_MODE", "extra-route")
    before_outside = set(tmp_path.rglob("evil.html"))
    summary = await env.service.run_scan(force_full=True)
    assert summary.rebuilt == 8 and summary.failed == 0
    assert not (out / "admin").exists()
    assert set(tmp_path.rglob("evil.html")) == before_outside
    assert "index.html" in read_manifest(out)["pages"]


@pytest.mark.asyncio
async def test_single_page_timeout_isolated_and_subprocess_killed(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    pid_file = tmp_path / "pids.txt"
    env = setup(tmp_path, monkeypatch, adapter, timeout=1)
    out = env.out_dir
    monkeypatch.setenv("PRERENDER_STUB_PID_FILE", str(pid_file))
    monkeypatch.setenv("PRERENDER_STUB_SLEEP_MS", "4000")
    monkeypatch.setenv("PRERENDER_STUB_MODE", "hang-route:/about")

    started = time.monotonic()
    summary = await env.service.run_scan()
    elapsed = time.monotonic() - started
    assert summary.rebuilt == 7 and summary.failed == 1
    assert not (out / "about.html").exists()
    assert (out / "index.html").exists()
    assert elapsed < 8.0
    pids = [int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(pids) >= 2  # 批量 + 逐页隔离各至少一次
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        alive = []
        for pid in pids:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except ProcessLookupError:
                pass
            except PermissionError:
                alive.append(pid)
        if not alive:
            break
        await asyncio.sleep(0.05)
    assert not alive, f"超时子进程仍存活: {alive}"

    # 恢复后只补 about
    monkeypatch.delenv("PRERENDER_STUB_MODE", raising=False)
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1 and summary.failed == 0
    assert invoked_routes(env.log_path) == [["/about"]]
    assert (out / "about.html").exists()


@pytest.mark.asyncio
async def test_all_pages_timeout_aborts_isolated_retries(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    pid_file = tmp_path / "pids.txt"
    env = setup(tmp_path, monkeypatch, adapter, timeout=1)
    out = env.out_dir
    monkeypatch.setenv("PRERENDER_STUB_PID_FILE", str(pid_file))
    monkeypatch.setenv("PRERENDER_STUB_SLEEP_MS", "4000")
    monkeypatch.setenv("PRERENDER_STUB_MODE", "sleep:4000")

    started = time.monotonic()
    summary = await env.service.run_scan()
    elapsed = time.monotonic() - started
    assert summary.rebuilt == 0 and summary.failed == 8
    assert list(out.rglob("*.html")) == []
    assert elapsed < 8.0
    # 批量 1 次 + 逐页隔离连续 3 页失败后中止 = 4 次调用
    assert len(invoke_entries(env.log_path)) == 4
    pids = [int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    await asyncio.sleep(0.2)
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.asyncio
async def test_write_failure_isolated_and_recovered(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    out = env.out_dir
    real_atomic = service_module.atomic_write_bytes
    fail_name = {"post/sample-post-2.html"}

    def flaky_atomic(path: Path, data: bytes) -> None:
        if path.name == "sample-post-2.html" and fail_name:
            raise OSError("disk full (simulated)")
        real_atomic(path, data)

    monkeypatch.setattr(service_module, "atomic_write_bytes", flaky_atomic)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 7 and summary.failed == 1
    assert not (out / "post" / "sample-post-2.html").exists()
    assert "post/sample-post-2.html" not in read_manifest(out)["pages"]
    assert list(out.rglob(".prerender-tmp-*")) == []

    fail_name.clear()
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1 and summary.failed == 0
    assert (out / "post" / "sample-post-2.html").exists()


# ───────────────────────── 构建版本 / 清单损坏 / 篡改恢复 ─────────────────────────


@pytest.mark.asyncio
async def test_build_id_change_rebuilds_all_pages(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    icespark = tmp_path / "icespark"
    (icespark / "ssr").mkdir(parents=True)
    (icespark / "dist").mkdir()
    cli = icespark / "ssr" / "cli.mjs"
    cli.write_text("// fake cli marker\n", encoding="utf-8")
    (icespark / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/index-a.css">'
        '<script type="module" src="/assets/index-a.js"></script>',
        encoding="utf-8",
    )
    # 命令里带 cli.mjs（供 detect_build_id 定位 dist），实际执行仍走桩渲染器
    command = f"{json.dumps(os.sys.executable)} {json.dumps(str(Path(__file__).parent / 'prerender_stub.py'))} {json.dumps(str(cli))}"
    settings = make_settings(tmp_path, command=command)
    env = setup(tmp_path, monkeypatch, adapter, settings=settings)
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-a.js")
    out = env.out_dir

    summary = await env.service.run_scan()
    assert summary.rebuilt == 8
    assert read_manifest(out)["buildId"] == "/assets/index-a.js"
    assert all(entry["buildId"] == "/assets/index-a.js" for entry in read_manifest(out)["pages"].values())

    # 前端重新构建（dist/index.html 入口 hash 变化 + 渲染器返回新 buildId）→ 全部页面重建
    clear_log(env.log_path)
    (icespark / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/index-b.css">'
        '<script type="module" src="/assets/index-b.js"></script>',
        encoding="utf-8",
    )
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-b.js")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8
    assert len(invoke_entries(env.log_path)) == 1
    manifest = read_manifest(out)
    assert manifest["buildId"] == "/assets/index-b.js"
    assert all(entry["buildId"] == "/assets/index-b.js" for entry in manifest["pages"].values())

    # 未变化再扫描：不再重建
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 0
    assert invoke_entries(env.log_path) == []

    # 构建号可从 dist 读到且页面与当前构建一致：manifest 顶层 buildId 被改也只会被纠正，不无谓重建
    clear_log(env.log_path)
    manifest = read_manifest(out)
    manifest["buildId"] = "/assets/index-c.js"
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 0
    assert read_manifest(out)["buildId"] == "/assets/index-b.js"  # CLI 返回值收敛

    # 无法从 dist 读到构建号时（仅 CLI 返回值）：改 manifest 顶层 buildId → 判定全部过期并重建
    env_nodetect = setup(tmp_path / "nodetect", monkeypatch, build_basic_dataset())
    nodetect_out = env_nodetect.out_dir
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-x.js")
    first = await env_nodetect.service.run_scan()
    assert first.rebuilt == 8
    assert read_manifest(nodetect_out)["buildId"] == "/assets/index-x.js"
    clear_log(env_nodetect.log_path)
    manifest = read_manifest(nodetect_out)
    manifest["buildId"] = "/assets/index-old.js"
    (nodetect_out / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-y.js")
    rebuilt = await env_nodetect.service.run_scan()
    assert rebuilt.rebuilt == 8
    assert read_manifest(nodetect_out)["buildId"] == "/assets/index-y.js"
    assert all(entry["buildId"] == "/assets/index-y.js" for entry in read_manifest(nodetect_out)["pages"].values())


@pytest.mark.asyncio
async def test_corrupt_manifest_tampered_file_and_missing_file_recovery(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    out = env.out_dir
    await env.service.run_scan()
    good = snapshot(out)

    # 清单损坏 → 按空清单全量重建 + 清理残留
    (out / "post" / "stale-orphan.html").write_text("old", encoding="utf-8")
    (out / MANIFEST_NAME).write_text("{broken json", encoding="utf-8")
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8 and summary.failed == 0
    assert not (out / "post" / "stale-orphan.html").exists()
    assert len(read_manifest(out)["pages"]) == 8

    # 页面被篡改 → 仅该页重建
    tampered = out / "post" / "sample-post-2.html"
    tampered.write_text("tampered", encoding="utf-8")
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1
    assert invoked_routes(env.log_path) == [["/post/sample-post-2"]]
    assert tampered.read_bytes() == (out / "post" / "sample-post-2.html").read_bytes()
    assert "BROKEN" not in tampered.read_text(encoding="utf-8")

    # 页面文件被删 → 仅该页重建
    (out / "user" / "alice.html").unlink()
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1
    assert invoked_routes(env.log_path) == [["/user/alice"]]
    assert (out / "user" / "alice.html").exists()

    # 清单条目模板版本过期 → 仅该页重建
    manifest = read_manifest(out)
    manifest["pages"]["links.html"]["templateVersion"] = 0
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    clear_log(env.log_path)
    summary = await env.service.run_scan()
    assert summary.rebuilt == 1
    assert invoked_routes(env.log_path) == [["/links"]]

    # 残留临时文件清理
    (out / ".prerender-tmp-leftover").write_text("x", encoding="utf-8")
    (out / "post" / ".prerender-tmp-leftover").write_text("x", encoding="utf-8")
    await env.service.run_scan()
    assert list(out.rglob(".prerender-tmp-*")) == []
    assert snapshot(out).keys() == good.keys()


# ───────────────────────── 触发异步 / 合并 / 停用取消 ─────────────────────────


@pytest.mark.asyncio
async def test_trigger_async_nonblocking_coalesced_and_cancelled(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter, debounce=0.05)
    out = env.out_dir
    service = env.service
    service.start()

    started = time.monotonic()
    service.mark_dirty("posts")
    service.mark_dirty("users")
    service.mark_dirty("posts")
    elapsed = time.monotonic() - started
    assert elapsed < 0.05  # 只登记 + 排后台任务，不阻塞

    await service.wait_idle(timeout=10)
    assert service.dirty_scopes() == []
    invokes = invoke_entries(env.log_path)
    assert len(invokes) == 1  # 多次登记合并为一次扫描
    assert len(invokes[0]["job"]["jobs"]) == 8
    assert (out / "index.html").exists()
    await service.stop()

    # 关闭时触发 no-op
    env.config_box["value"] = make_config(False, "https://example.com")
    clear_log(env.log_path)
    before = snapshot(out)
    service.start()
    service.mark_dirty("posts")
    await service.wait_idle(timeout=5)
    assert invoke_entries(env.log_path) == []
    assert snapshot(out) == before
    await service.stop()


@pytest.mark.asyncio
async def test_trigger_stop_cancels_inflight_scan_and_kills_renderer(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    pid_file = tmp_path / "pids.txt"
    env = setup(tmp_path, monkeypatch, adapter, debounce=0.02, timeout=10)
    out = env.out_dir
    service = env.service
    monkeypatch.setenv("PRERENDER_STUB_PID_FILE", str(pid_file))
    monkeypatch.setenv("PRERENDER_STUB_SLEEP_MS", "4000")
    monkeypatch.setenv("PRERENDER_STUB_MODE", "sleep:4000")
    service.start()
    service.mark_dirty("posts")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not invoke_entries(env.log_path):
        await asyncio.sleep(0.02)
    assert invoke_entries(env.log_path)  # 扫描已进入渲染阶段
    started = time.monotonic()
    await service.stop()
    assert time.monotonic() - started < 2.0
    assert service._flush_task is None
    assert list(out.rglob("*.html")) == []  # 未写出半截产物
    pids = [int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    await asyncio.sleep(0.2)
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.asyncio
async def test_concurrent_scan_single_flight_and_busy_skip(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter, timeout=20)
    monkeypatch.setenv("PRERENDER_STUB_MODE", "sleep:400")
    service = env.service
    service.start()
    first = asyncio.create_task(service.run_scan(triggered_by=["one"]))
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not invoke_entries(env.log_path):
        await asyncio.sleep(0.02)
    busy = await service.run_scan(triggered_by=["periodic"], wait_for_lock=False)
    assert busy.skipped == "busy"
    # 触发在扫描进行中登记 → 等当前扫描后再合并跑一轮（不会丢）
    adapter.add_post(
        "p-added",
        author_id="u-alice",
        title="扫描期间新增",
        slug="added-after",
        content="正文",
        updated_at="2027-01-01T00:00:00+00:00",
    )
    service.mark_dirty("posts")
    summary = await first
    assert summary.rebuilt == 8 and summary.failed == 0
    await service.wait_idle(timeout=10)
    invokes = invoke_entries(env.log_path)
    assert len(invokes) == 2  # 首次扫描 + 合并触发的一轮
    assert [job["route"] for job in invokes[1]["job"]["jobs"]] == ["/", "/posts", "/post/added-after", "/user/alice"]
    assert (env.out_dir / "post" / "added-after.html").exists()
    assert len(read_manifest(env.out_dir)["pages"]) == 9
    await service.stop()

    # 两个 wait_for_lock=True 并发调用：串行执行、无重复重建
    monkeypatch.delenv("PRERENDER_STUB_MODE", raising=False)
    service2 = setup(tmp_path / "second", monkeypatch, build_basic_dataset(), timeout=20).service
    results = await asyncio.gather(service2.run_scan(), service2.run_scan())
    assert sum(item.rebuilt for item in results) == 8
    assert sum(item.failed for item in results) == 0
    assert len(read_manifest(Path(service2._settings_getter().PRERENDER_OUTPUT_DIR))["pages"]) == 8


# ───────────────────────── 路径安全 / 批量性能 / 头像 ─────────────────────────


@pytest.mark.asyncio
async def test_malicious_slugs_and_usernames_do_not_escape_output_dir(tmp_path, monkeypatch):
    adapter = FakeAdapter()
    adapter.add_group("g-1", "技术")
    adapter.add_user("u-ok", 'good;user$(x)|"q"', display_name="好用 户")
    adapter.add_user("u-bad", "../evil", display_name="坏用户")
    adapter.add_user("u-dot", ".hidden", display_name="点用户")
    adapter.add_user("u-long", "u" * 80 + "中" * 80, display_name="超长用户")
    adapter.add_user("u-space", "user name", display_name="带空格用户")
    safe_slug = 'a;b$()|"q\''
    adapter.add_post("p-safe", author_id="u-ok", title="特殊字符", slug=safe_slug, content="正文", updated_at="2026-12-05T00:00:00+00:00")
    adapter.add_post("p-noslug", author_id="u-ok", title="无 slug", slug=None, content="正文", updated_at="2026-12-04T00:00:00+00:00")
    adapter.add_post("p-bad-slug", author_id="u-ok", title="穿越", slug="../evil", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-slash", author_id="u-ok", title="斜杠", slug="a/b", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-backslash", author_id="u-ok", title="反斜杠", slug="a\\b", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-dot", author_id="u-ok", title="隐藏", slug=".hidden", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-pct", author_id="u-ok", title="百分号", slug="a%2fb", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-dotdot", author_id="u-ok", title="点点", slug="..", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-nul", author_id="u-ok", title="NUL", slug="bad\x00slug", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-space", author_id="u-ok", title="空格", slug="has space", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-ideographic", author_id="u-ok", title="全角空格", slug="has\u3000space", content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-bad-long", author_id="u-ok", title="超长", slug="x" * 300, content="x", updated_at="2026-12-03T00:00:00+00:00")
    adapter.add_post("p-author-bad", author_id="u-bad", title="危险用户名作者", slug="safe-author-bad", content="x", updated_at="2026-12-02T00:00:00+00:00")
    adapter.add_post("p-author-dot", author_id="u-dot", title="点用户名作者", slug="safe-author-dot", content="x", updated_at="2026-12-02T00:00:00+00:00")
    adapter.add_post("p-author-long", author_id="u-long", title="超长用户名作者", slug="safe-author-long", content="x", updated_at="2026-12-02T00:00:00+00:00")
    adapter.add_post("p-author-space", author_id="u-space", title="空格用户名作者", slug="safe-author-space", content="x", updated_at="2026-12-02T00:00:00+00:00")
    adapter.add_comment("c-xss", post_id="p-safe", content="<img src=x onerror=alert(1)>", author_name="<script>alert(1)</script>")
    env = setup(tmp_path, monkeypatch, adapter)
    before_entries = set(tmp_path.iterdir())

    summary = await env.service.run_scan()
    out = env.out_dir
    assert summary.failed == 0
    # 只多出输出目录，没有目录外文件
    after_entries = {entry for entry in tmp_path.iterdir() if entry.name != "stub.jsonl"}
    assert after_entries == before_entries | {out}
    assert not (tmp_path / "evil.html").exists()
    assert not (tmp_path / "evil").exists()

    post_files = sorted(p.name for p in (out / "post").iterdir())
    assert post_files == [
        'a;b$()|"q\'.html',
        "p-noslug.html",
        "safe-author-bad.html",
        "safe-author-dot.html",
        "safe-author-long.html",
        "safe-author-space.html",
    ]
    user_files = sorted(p.name for p in (out / "user").iterdir())
    assert user_files == ['good;user$(x)|"q".html']
    # 恶意 slug 不覆盖静态页 / manifest / sitemap / robots
    assert 'data-page="home"' in (out / "index.html").read_text(encoding="utf-8")
    assert "data-page" in (out / "posts.html").read_text(encoding="utf-8")
    assert json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))["version"] == 1
    robots = (out / "robots.txt").read_text(encoding="utf-8")
    assert "User-agent: *" in robots and "Sitemap: https://example.com/sitemap.xml" in robots
    locs = [loc for loc, _ in sitemap_locs(out)]
    assert "https://example.com/post/" + quote(safe_slug, safe="") in locs
    assert "https://example.com/post/p-noslug" in locs
    assert "https://example.com/user/" + quote('good;user$(x)|"q"', safe="") in locs
    assert "https://example.com/post/safe-author-bad" in locs
    assert not any(
        "evil" in loc or "hidden" in loc or "%20" in loc or "%E3%80%80" in loc for loc in locs
    )
    manifest_routes = {entry["route"] for entry in read_manifest(out)["pages"].values()}
    assert "/post/" + quote(safe_slug, safe="") in manifest_routes
    assert all(".." not in route and "evil" not in route for route in manifest_routes)

    # 渲染器收到的 route 是 percent-encoded（无空格/引号/查询串等注入面）
    jobs = invoke_entries(env.log_path)[0]["job"]["jobs"]
    routes = [item["route"] for item in jobs]
    assert "/post/" + quote(safe_slug, safe="") in routes
    special_route = next(route for route in routes if quote(safe_slug, safe="") in route)
    assert " " not in special_route and '"' not in special_route and ";" not in special_route
    assert all(" " not in route and "\u3000" not in route for route in routes)
    # 特殊字符评论内容由渲染器转义（桩内 _esc），HTML 中不出现原始 <script>
    html = (out / "post" / (safe_slug + ".html")).read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html


@pytest.mark.asyncio
async def test_batch_query_count_constant_and_incremental_scale(tmp_path, monkeypatch):
    small = build_basic_dataset()
    env_small = setup(tmp_path / "small", monkeypatch, small)
    small_summary = await env_small.service.run_scan()
    small_queries = small_summary.db_queries
    assert small_queries == 11

    big = FakeAdapter()
    big.add_group("g-1", "技术")
    big.add_tag("t-1", "像素")
    for user_index in range(6):
        big.add_user(f"u-{user_index}", f"author{user_index}", display_name=f"Author {user_index}")
    for index in range(1, 121):
        day = 1 + (index % 27)
        big.add_post(
            f"p-{index:03d}",
            author_id=f"u-{(index - 1) % 6}",
            title=f"文章 {index}",
            slug=f"post-{index}",
            content=f"正文 {index}",
            group_id="g-1",
            updated_at=f"2026-12-{day:02d}T10:00:{index % 60:02d}+00:00",
            tags=("像素",),
        )
    for index in range(300):
        post_id = f"p-{1 + index % 120:03d}"
        big.add_comment(
            f"c-{index}",
            post_id=post_id,
            content=f"评论 {index}",
            author_id=f"u-{index % 6}" if index % 5 else None,
            author_name=None if index % 5 else f"访客{index}",
            created_at=f"2026-12-{1 + index % 27:02d}T12:00:{index % 60:02d}+00:00",
        )
    big.add_link("l-1", "站外", "https://example.org", 1)

    env_big = setup(tmp_path / "big", monkeypatch, big, timeout=60)
    started = time.monotonic()
    summary = await env_big.service.run_scan()
    elapsed = time.monotonic() - started
    assert summary.pages_total == 4 + 120 + 6
    assert summary.rebuilt == 130
    assert summary.failed == 0
    assert summary.db_queries == small_queries == len(big.calls) == 11
    # 每个批量方法只调用一次（不随页数线性增长）
    assert sorted(big.calls) == sorted(
        [
            "list_published_posts_for_prerender",
            "list_comments_for_posts",
            "get_many_by_ids:users",
            "get_many_by_ids:groups",
            "get_post_tags_map",
            "count_likes_by_post_ids",
            "list_tags_with_counts",
            "find:groups",
            "count_posts_by_group",
            "find:external_links",
            "get_stats_summary",
        ]
    )
    # 一次批量渲染 130 页（不逐页起 CLI）
    invokes = invoke_entries(env_big.log_path)
    assert len(invokes) == 1
    assert len(invokes[0]["job"]["jobs"]) == 130
    out = env_big.out_dir
    manifest = read_manifest(out)
    assert len(manifest["pages"]) == 130
    locs = sitemap_locs(out)
    assert len(locs) == 4 + 120 + 6
    assert elapsed < 15.0
    assert summary.duration_ms < 15000

    # 改 1 篇最旧文章标题（updated_at 不变，且不在最新 6/3 列表里）：只重建该文章页 + 作者页
    clear_log(env_big.log_path)
    target = next(post for post in big.posts if post["id"] == "p-001")
    target["title"] = "文章 1（改）"
    big.calls.clear()
    started = time.monotonic()
    inc = await env_big.service.run_scan()
    inc_elapsed = time.monotonic() - started
    assert inc.rebuilt == 2
    assert inc.failed == 0
    assert inc.sitemap_written is False
    assert inc.db_queries == 11 == len(big.calls)
    invokes = invoke_entries(env_big.log_path)
    assert len(invokes) == 1
    assert len(invokes[0]["job"]["jobs"]) == 2
    assert inc_elapsed < 10.0


@pytest.mark.asyncio
async def test_avatar_provider_and_avatar_change_rebuilds_all(tmp_path, monkeypatch):
    monkeypatch.delenv("ICESPARK_AVATAR_ENABLED", raising=False)
    assert load_public_avatars() == {"map": {}, "state": "unavailable"}

    store_file = tmp_path / "avatars.local.json"
    rows = [f"{'0' * 16}"] * 16
    store_file.write_text(
        json.dumps(
            {
                "version": 1,
                "avatars": {
                    "alice": {"rows": rows, "userId": "u-alice", "updatedAt": "2027-01-01T00:00:00Z"},
                    "bad": {"rows": ["short"]},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ICESPARK_AVATAR_ENABLED", "true")
    monkeypatch.setenv("AVATAR_STORE_FILE", str(store_file))
    loaded = load_public_avatars()
    assert loaded["state"] == "ready"
    assert set(loaded["map"]) == {"alice"}
    assert loaded["map"]["alice"]["rows"] == rows
    assert loaded["map"]["alice"]["userId"] == "u-alice"

    store_file.write_text("{corrupt", encoding="utf-8")
    assert load_public_avatars() == {"map": {}, "state": "unavailable"}
    monkeypatch.delenv("ICESPARK_AVATAR_ENABLED", raising=False)
    monkeypatch.delenv("AVATAR_STORE_FILE", raising=False)

    # 头像映射变化 → 全部页面重建（avatars 属于渲染 payload / 源版本）
    adapter = build_basic_dataset()
    env = setup(
        tmp_path,
        monkeypatch,
        adapter,
        avatars={"map": {}, "state": "ready"},
    )
    await env.service.run_scan()
    clear_log(env.log_path)
    env.avatars_box["value"] = {"map": {"alice": {"rows": rows}}, "state": "ready"}
    summary = await env.service.run_scan()
    assert summary.rebuilt == 8
    assert invoke_entries(env.log_path)[0]["job"]["avatars"] == env.avatars_box["value"]


@pytest.mark.asyncio
async def test_adapter_data_failure_leaves_existing_output_untouched(tmp_path, monkeypatch):
    adapter = build_basic_dataset()
    env = setup(tmp_path, monkeypatch, adapter)
    await env.service.run_scan()
    before = snapshot(env.out_dir)
    clear_log(env.log_path)

    adapter.fail_methods.add("list_comments_for_posts")
    summary = await env.service.run_scan()
    assert summary.skipped == "error"
    assert summary.error and "simulated failure" in summary.error
    assert summary.rebuilt == 0
    assert invoke_entries(env.log_path) == []
    assert snapshot(env.out_dir) == before

    adapter.fail_methods.clear()
    summary = await env.service.run_scan()
    assert summary.failed == 0 and summary.rebuilt == 0
    assert snapshot(env.out_dir) == before
