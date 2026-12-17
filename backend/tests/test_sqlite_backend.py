"""
SQLite 业务库补齐专项测试（task-44）

覆盖：
- SQLiteBizAdapter 已可实例化（BaseAdapter 抽象方法齐全），schema/表/索引/外键/幂等迁移
- 核心 CRUD、投影/过滤/稳定排序、唯一冲突异常类型、token_version 与改密方法
- 标签/分组计数与事务、文章标签筛选与批量补全方法
- 评论分页/回复树/可见性/匿名与 IP 限流、点赞计数与 IP 限流、搜索/建议/统计/原始 SQL
- 旧版 SQLite 结构（缺 token_version、posts.summary 等）幂等迁移
- 后台数据库管理对 SQLite 的支持（创建配置/init-status/init/connect/switch/wizard）与 /database/test 的 PG-only 边界
- 通过 FastAPI 路由使用 SQLite 适配器的端到端冒烟（登录/发文/评论/点赞/搜索/登出）
"""
import asyncio
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
import pytest_asyncio
from fastapi import status
from httpx import ASGITransport, AsyncClient

from app.adapter.base import BaseAdapter
from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.config_db import config_db_manager
from app.config_db.models import DEFAULT_ADMIN
from app.db_manager import db_manager
from app.main import app
from app.routers.auth import limiter as auth_limiter
from app.utils.security import hash_password

PASSWORD = "sqlite_pass_1234"

EXPECTED_TABLES = {
    "users", "posts", "tags", "groups", "post_tags",
    "comments", "likes", "external_links", "user_api_tokens",
}

EXPECTED_INDEXES = {
    "idx_posts_status", "idx_posts_group_id", "idx_posts_author_id",
    "idx_posts_created_at", "idx_posts_updated_at", "idx_posts_published_at",
    "idx_post_tags_tag_id", "idx_comments_post_id", "idx_comments_parent_id",
    "idx_comments_author_id", "idx_comments_ip_created",
    "idx_likes_post_id", "idx_likes_user_id", "idx_likes_post_user",
    "idx_likes_post_token", "idx_likes_ip_created", "idx_external_links_sort_order",
}


def _dsn(path) -> str:
    return f"sqlite+aiosqlite:///{path}"


async def _new_adapter(tmp_path, name: str = "biz.db") -> SQLiteBizAdapter:
    adapter = SQLiteBizAdapter(_dsn(tmp_path / name))
    await adapter.connect()
    await adapter.init_schema()
    return adapter


async def _insert_user(adapter: SQLiteBizAdapter, username: str, **overrides) -> str:
    data = {
        "username": username,
        "email": f"{username}@example.com",
        "hashed_password": "hash",
        "is_active": True,
        "is_superuser": False,
        "user_type": "user",
    }
    data.update(overrides)
    created = await adapter.insert("users", data)
    assert created.get("success"), created
    return created["id"]


@pytest.mark.asyncio
async def test_sqlite_adapter_is_concrete_and_crud_parity(tmp_path):
    adapter = SQLiteBizAdapter(_dsn(tmp_path / "crud.db"))
    assert isinstance(adapter, BaseAdapter)
    assert adapter.schema == "main"
    await adapter.connect()
    try:
        await adapter.init_schema()
        await adapter.init_schema()  # 幂等

        tables = await adapter._fetch(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
        assert EXPECTED_TABLES <= {row["name"] for row in tables}
        indexes = await adapter._fetch(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
        )
        assert EXPECTED_INDEXES <= {row["name"] for row in indexes}
        fk = await adapter._fetchrow("PRAGMA foreign_keys")
        assert list(fk.values())[0] == 1

        # insert 返回 {success,id,data}；data 时间字段为 ISO 字符串（与 PG insert 对齐）
        known = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        created = await adapter.insert(
            "users",
            {
                "username": "sqlite_alice",
                "email": "alice@example.com",
                "hashed_password": "hash",
                "agent_config": {"k": "v"},
                "created_at": known,
            },
        )
        assert created.get("success") is True
        uid = created["id"]
        assert created["data"]["id"] == uid
        assert created["data"]["created_at"].startswith("2026-01-02T03:04:05")
        assert created["data"]["token_version"] == 0

        # get：时间转为 aware UTC datetime（与 PG 对齐）；agent_config 解析为 dict
        got = await adapter.get("users", uid)
        assert got["success"] is True
        assert got["data"]["agent_config"] == {"k": "v"}
        assert got["data"]["created_at"] == known
        assert got["data"]["created_at"].tzinfo is not None
        assert (await adapter.get("users", "missing-id"))["success"] is False

        # 唯一冲突抛出与 PG 同类型异常
        with pytest.raises(asyncpg.UniqueViolationError):
            await adapter.insert(
                "users",
                {"username": "sqlite_alice", "hashed_password": "x"},
            )

        # find：默认 id 升序、列投影、过滤/投影/排序校验
        user2 = await adapter.insert(
            "users", {"username": "sqlite_bob", "hashed_password": "x"}
        )
        listed = await adapter.find("users", limit=10)
        ids = [row["id"] for row in listed["data"]]
        assert ids == sorted(ids) and uid in ids and user2["id"] in ids
        projected = await adapter.find(
            "users", filters={"id": uid}, columns=["id", "username"]
        )
        assert set(projected["data"][0].keys()) == {"id", "username"}
        with pytest.raises(ValueError):
            await adapter.find("users", filters={"not_a_column": 1})
        with pytest.raises(ValueError):
            await adapter.find("users", filters={"username; drop": "x"})
        with pytest.raises(ValueError):
            await adapter.find("users", columns=["id", "bad col"])
        with pytest.raises(ValueError):
            await adapter.find("users", sort_by="bad_col")

        # count
        assert (await adapter.count("users", filters={"username": "sqlite_bob"}))["count"] == 1

        # update：自动 updated_at（posts 等）；tags 无 updated_at 列不报错
        tag = await adapter.insert("tags", {"name": "sqlite-tag"})
        upd_tag = await adapter.update("tags", tag["id"], {"description": "desc"})
        assert upd_tag["success"] is True
        post = await adapter.insert(
            "posts",
            {
                "title": "SQLite Post",
                "slug": "sqlite-post",
                "content": "hello",
                "introduction": "intro",
                "status": "published",
                "author_id": uid,
            },
        )
        assert post["success"] is True
        updated = await adapter.update("posts", post["id"], {"title": "SQLite Post 2"})
        assert updated["success"] is True
        stored_post = (await adapter.get("posts", post["id"]))["data"]
        assert stored_post["title"] == "SQLite Post 2"
        assert stored_post["introduction"] == "intro"
        assert isinstance(stored_post["updated_at"], datetime)
        # 唯一冲突（slug）在 update 同样抛 asyncpg.UniqueViolationError
        other_post = await adapter.insert(
            "posts",
            {
                "title": "Other",
                "slug": "other-post",
                "content": "x",
                "status": "draft",
                "author_id": uid,
            },
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await adapter.update("posts", other_post["id"], {"slug": "sqlite-post"})

        # delete
        assert (await adapter.delete("posts", other_post["id"]))["success"] is True
        assert (await adapter.delete("posts", other_post["id"]))["success"] is False
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_sqlite_token_version_and_password_methods(tmp_path):
    adapter = await _new_adapter(tmp_path, "token.db")
    try:
        uid = await _insert_user(adapter, "sqlite_tok")
        r1 = await adapter.increment_token_version(uid)
        assert r1 == {"success": True, "token_version": 1}
        r2 = await adapter.increment_token_version(uid)
        assert r2["token_version"] == 2
        assert (await adapter.get("users", uid))["data"]["token_version"] == 2

        assert (await adapter.update_password_hash(uid, "new-hash"))["success"] is True
        assert (await adapter.get("users", uid))["data"]["hashed_password"] == "new-hash"
        assert (await adapter.get("users", uid))["data"]["token_version"] == 2

        bumped = await adapter.update_password_and_bump_token_version(uid, "hash2")
        assert bumped["success"] is True and bumped["token_version"] == 3
        data = (await adapter.get("users", uid))["data"]
        assert data["hashed_password"] == "hash2" and data["token_version"] == 3

        missing = await adapter.increment_token_version("no-such-user")
        assert missing["success"] is False
        assert (await adapter.update_password_hash("no-such-user", "x"))["success"] is False
        assert (
            await adapter.update_password_and_bump_token_version("no-such-user", "x")
        )["success"] is False
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_sqlite_tags_groups_counts_and_batch_methods(tmp_path):
    adapter = await _new_adapter(tmp_path, "tags.db")
    try:
        uid = await _insert_user(adapter, "sqlite_author")
        group = await adapter.insert("groups", {"name": "G1", "sort_order": 1})
        gid = group["id"]
        tag = await adapter.insert("tags", {"name": "T1"})
        tid = tag["id"]

        p1 = await adapter.insert(
            "posts",
            {
                "title": "P1", "slug": "p1", "content": "c", "status": "published",
                "author_id": uid, "group_id": gid,
            },
        )
        p2 = await adapter.insert(
            "posts",
            {
                "title": "P2", "slug": "p2", "content": "c", "status": "draft",
                "author_id": uid, "group_id": gid,
            },
        )

        # 标签关联事务 + 计数
        assert (await adapter.add_post_tag(p1["id"], tid))["success"] is True
        assert (await adapter.get_post_tags(p1["id"]))["data"][0]["name"] == "T1"
        assert (await adapter.add_post_tag(p1["id"], tid))["success"] is False
        # 外键缺失不是“重复标签”：与 PG 一样抛出异常并回滚，不留下半成品计数
        with pytest.raises(sqlite3.IntegrityError):
            await adapter.add_post_tag("missing-post-id", tid)
        assert (await adapter.get("tags", tid))["data"]["post_count"] == 1
        assert (await adapter.count("post_tags"))["count"] == 1
        assert (await adapter.add_post_tag(p2["id"], tid))["success"] is True
        assert (await adapter.get("tags", tid))["data"]["post_count"] == 2

        # 实时计数只算 published
        by_group = await adapter.count_posts_by_group("published")
        assert by_group["counts"][gid] == 1
        by_tag = await adapter.count_posts_by_tag("published")
        assert by_tag["counts"][tid] == 1
        all_groups = await adapter.count_posts_by_group(None)
        assert all_groups["counts"][gid] == 2

        tag_list = await adapter.list_tags_with_counts(status="published")
        item = next(t for t in tag_list["data"] if t["id"] == tid)
        assert item["post_count"] == 1
        assert isinstance(item["created_at"], datetime)

        # 标签筛选 + 投影 + 分页
        found = await adapter.find_posts_with_tag(
            "T1", filters={"status": "published"}, columns=["id", "title"]
        )
        assert found["count"] == 1 and found["data"][0] == {"id": p1["id"], "title": "P1"}
        assert (await adapter.count_posts_with_tag("T1", filters={"status": "published"}))["count"] == 1
        assert (await adapter.count_posts_with_tag("T1"))["count"] == 2
        # 草稿按状态筛选可见
        drafts = await adapter.find_posts_with_tag("T1", filters={"status": "draft"})
        assert drafts["count"] == 1 and drafts["data"][0]["id"] == p2["id"]

        tags_map = await adapter.get_post_tags_map([p1["id"], p2["id"]])
        assert tags_map[p1["id"]][0]["name"] == "T1"
        many = await adapter.get_many_by_ids("posts", [p1["id"], p2["id"]], columns=["id", "title"])
        assert set(many.keys()) == {p1["id"], p2["id"]}

        # remove_post_tag 下限 0
        assert (await adapter.remove_post_tag(p1["id"], tid))["success"] is True
        assert (await adapter.get("tags", tid))["data"]["post_count"] == 1
        await adapter.update("tags", tid, {"post_count": 0})
        assert (await adapter.remove_post_tag(p2["id"], tid))["success"] is True
        assert (await adapter.get("tags", tid))["data"]["post_count"] == 0

        # view_count / 点赞计数
        assert (await adapter.increment_view_count(p1["id"]))["success"] is True
        assert (await adapter.get("posts", p1["id"]))["data"]["view_count"] == 1
        assert (await adapter.increment_like_count(p1["id"]))["row_count"] == 1
        assert (await adapter.increment_like_count(p1["id"]))["row_count"] == 1
        assert (await adapter.decrement_like_count(p1["id"]))["row_count"] == 1
        assert (await adapter.decrement_like_count(p1["id"]))["row_count"] == 1
        assert (await adapter.decrement_like_count(p1["id"]))["row_count"] == 0
        assert (await adapter.get("posts", p1["id"]))["data"]["like_count"] == 0

        # get_posts_by_author/group 返回 find 形状
        by_author = await adapter.get_posts_by_author(uid, status="published")
        assert by_author["success"] is True and by_author["count"] == 1
        by_group_posts = await adapter.get_posts_by_group(gid)
        assert by_group_posts["count"] == 2
        assert len(await adapter.get_posts_by_tag(tid)) == 0
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_sqlite_comments_likes_search_stats_and_raw(tmp_path):
    adapter = await _new_adapter(tmp_path, "comments.db")
    try:
        author_id = await _insert_user(adapter, "sqlite_c_author")
        other_id = await _insert_user(adapter, "sqlite_c_other", display_name="Other Name")
        await _insert_user(adapter, "sqlite_agent", user_type="agent", is_active=True)
        await _insert_user(adapter, "sqlite_inactive", is_active=False)
        group = await adapter.insert("groups", {"name": "SearchGroup", "description": "gd"})
        tag = await adapter.insert("tags", {"name": "searchtag", "description": "td"})

        post = await adapter.insert(
            "posts",
            {
                "title": "Searchable Post", "slug": "searchable-post",
                "content": "unique-search-content", "introduction": "intro",
                "status": "published", "author_id": author_id, "group_id": group["id"],
            },
        )
        draft = await adapter.insert(
            "posts",
            {
                "title": "Draft Searchable Post", "slug": "draft-post",
                "content": "unique-search-content", "status": "draft",
                "author_id": author_id,
            },
        )
        pid = post["id"]

        # 评论：根 + 3 层回复 + 另一根匿名 + 已删除 + 草稿文章评论
        root = await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": author_id, "content": "root", "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        )
        reply1 = await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": other_id, "content": "r1", "parent_id": root["id"],
             "created_at": datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)},
        )
        reply2 = await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": author_id, "content": "r2", "parent_id": reply1["id"],
             "created_at": datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc)},
        )
        anon = await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": None, "author_name": "匿名甲", "ip_address": "10.9.9.1",
             "content": "anon-unique-comment", "created_at": datetime(2026, 1, 1, 0, 3, tzinfo=timezone.utc)},
        )
        deleted = await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": author_id, "content": "gone", "is_deleted": True},
        )
        draft_comment = await adapter.insert(
            "comments",
            {"post_id": draft["id"], "author_id": author_id, "content": "draft comment"},
        )

        page = await adapter.list_comment_tree_page(pid, limit=10, offset=0)
        assert page["success"] is True and page["total"] == 2
        rows = page["data"]
        assert all(row["id"] != deleted["id"] for row in rows)
        assert len(rows) == 4  # root + 2 层回复 + 匿名根
        descendants = await adapter.get_comment_descendants(root["id"])
        assert {r["id"] for r in descendants["data"]} == {reply1["id"], reply2["id"]}
        reply_counts = await adapter.count_replies_by_parent_ids([root["id"], reply1["id"]])
        assert reply_counts == {root["id"]: 1, reply1["id"]: 1}

        # 用户评论列表可见性
        pub_only = await adapter.list_user_comments(author_id, limit=50, offset=0, include_unpublished=False)
        visible_ids = {row["id"] for row in pub_only["data"]}
        assert draft_comment["id"] not in visible_ids
        all_comments = await adapter.list_user_comments(author_id, limit=50, offset=0, include_unpublished=True)
        assert draft_comment["id"] in {row["id"] for row in all_comments["data"]}

        # IP 评论限流：每日上限 + 最小间隔
        ip = "10.9.9.50"
        await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": None, "author_name": "限流", "ip_address": ip,
             "content": "recent", "created_at": datetime.now(timezone.utc)},
        )
        blocked_daily = await adapter.check_ip_comment_limit(ip, daily_limit=1, min_interval=0)
        assert blocked_daily["allowed"] is False and blocked_daily["retry_after"] == 0
        blocked_interval = await adapter.check_ip_comment_limit(ip, daily_limit=10, min_interval=3600)
        assert blocked_interval["allowed"] is False and blocked_interval["retry_after"] == 3600
        old_ip = "10.9.9.51"
        await adapter.insert(
            "comments",
            {"post_id": pid, "author_id": None, "author_name": "旧", "ip_address": old_ip,
             "content": "old",
             "created_at": datetime.now(timezone.utc) - timedelta(hours=25)},
        )
        assert (await adapter.check_ip_comment_limit(old_ip, daily_limit=1, min_interval=3600))["allowed"] is True

        # 点赞：用户点赞 + 匿名点赞（当前）/ 25 小时前匿名点赞（不计入 24h 窗口）
        await adapter.insert(
            "likes",
            {"post_id": pid, "user_id": author_id, "like_type": "user", "ip_address": "10.9.9.60"},
        )
        await adapter.insert(
            "likes",
            {"post_id": pid, "anonymous_token": "tok-recent", "like_type": "anonymous",
             "ip_address": "10.9.9.61"},
        )
        await adapter.insert(
            "likes",
            {"post_id": pid, "anonymous_token": "tok-old", "like_type": "anonymous",
             "ip_address": "10.9.9.62",
             "created_at": datetime.now(timezone.utc) - timedelta(hours=25)},
        )
        assert (await adapter.count_likes_by_post_ids([pid]))[pid] == 3
        assert (await adapter.check_ip_like_limit("10.9.9.61", 1))["allowed"] is False
        assert (await adapter.check_ip_like_limit("10.9.9.62", 1))["allowed"] is True
        # 登录用户点赞不占用匿名限流
        assert (await adapter.check_ip_like_limit("10.9.9.60", 1))["allowed"] is True

        # 搜索：文章仅 published；评论仅已发布文章（含匿名评论）；用户仅 active
        res_posts = await adapter.search("unique-search-content", search_type="posts")
        assert res_posts["success"] is True
        assert [p["id"] for p in res_posts["data"]["posts"]] == [pid]
        assert res_posts["data"]["total"] == 1
        res_comments = await adapter.search("anon-unique-comment", search_type="comments")
        comments = res_comments["data"]["comments"]
        assert len(comments) == 1 and comments[0]["id"] == anon["id"]
        assert comments[0]["author_id"] is None and comments[0]["author_name"] == "匿名甲"
        assert comments[0]["post_id"] == pid
        res_draft = await adapter.search("draft comment", search_type="comments")
        assert res_draft["data"]["comments"] == []
        res_users = await adapter.search("sqlite", search_type="users")
        usernames = {u["username"] for u in res_users["data"]["users"]}
        assert "sqlite_inactive" not in usernames
        res_tags = await adapter.search("searchtag", search_type="tags")
        assert res_tags["data"]["tags"][0]["id"] == tag["id"]
        res_groups = await adapter.search("SearchGroup", search_type="groups")
        assert res_groups["data"]["groups"][0]["id"] == group["id"]
        res_all = await adapter.search("unique-search-content", search_type="all", limit=1)
        assert res_all["success"] is True and len(res_all["data"]["posts"]) == 1
        empty = await adapter.search("  ", search_type="all")
        assert empty["data"]["total"] == 0 and empty["data"]["posts"] == []

        sugg = await adapter.search_suggest("search")
        texts = [s["text"] for s in sugg["data"]["suggestions"]]
        assert "Searchable Post" in texts and "searchtag" in texts
        raw_sugg = await adapter.get_search_suggestions("%search%", limit=10)
        assert raw_sugg["success"] is True and isinstance(raw_sugg["data"], list)

        # 统计口径：只统计活跃 agent 用户 + 已发布文章（草稿不计入）
        stats = await adapter.get_stats_summary()
        assert stats["success"] is True
        assert stats["data"]["agent_count"] == 1
        assert stats["data"]["post_count"] == 1
        assert stats["data"]["total_views"] == 0

        # 原始 SQL：$1 占位符与 ? 均可用
        raw = await adapter.execute_raw("SELECT username FROM users WHERE username = $1", "sqlite_c_author")
        assert raw["success"] is True and raw["data"][0]["username"] == "sqlite_c_author"
        raw_q = await adapter.execute_raw("SELECT username FROM users WHERE username = ?", "sqlite_c_other")
        assert raw_q["success"] is True
        cmd = await adapter.execute_raw_command(
            "UPDATE posts SET view_count = $1 WHERE id = $2", 7, pid
        )
        assert cmd["success"] is True and cmd["row_count"] == 1
        assert (await adapter.get("posts", pid))["data"]["view_count"] == 7
        bad = await adapter.execute_raw("SELECT $2", "only-one")
        assert bad["success"] is False

        # 外键级联：删除用户级联其文章/评论/点赞
        await adapter.delete("users", author_id)
        assert (await adapter.get("posts", pid))["success"] is False
        assert (await adapter.count("comments", filters={"post_id": pid}))["count"] == 0
        assert (await adapter.count("likes", filters={"post_id": pid}))["count"] == 0
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_sqlite_comment_pagination_over_100(tmp_path):
    adapter = await _new_adapter(tmp_path, "many_comments.db")
    try:
        uid = await _insert_user(adapter, "sqlite_many")
        post = await adapter.insert(
            "posts",
            {"title": "Many", "slug": "many", "content": "x", "status": "published", "author_id": uid},
        )
        pid = post["id"]
        for i in range(105):
            await adapter._execute(
                """
                INSERT INTO comments (id, post_id, author_id, content, is_deleted, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                str(uuid.uuid4()),
                pid,
                uid,
                f"bulk-{i}",
                f"2026-02-01 00:{i // 60:02d}:{i % 60:02d}.000000",
                f"2026-02-01 00:{i // 60:02d}:{i % 60:02d}.000000",
            )
        page6 = await adapter.list_comment_tree_page(pid, limit=20, offset=100)
        assert page6["total"] == 105
        assert len(page6["data"]) == 5
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_sqlite_legacy_migration_idempotent(tmp_path):
    """旧版 SQLite 结构（无 token_version、posts 用 summary）启动迁移并保留数据"""
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript("""
            CREATE TABLE users (
                id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, email TEXT UNIQUE,
                hashed_password TEXT NOT NULL, display_name TEXT, avatar_url TEXT, bio TEXT,
                user_type TEXT DEFAULT 'user', agent_model TEXT, agent_provider TEXT,
                agent_config TEXT, is_active INTEGER DEFAULT 1, is_superuser INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE posts (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, slug TEXT UNIQUE, content TEXT,
                summary TEXT, status TEXT DEFAULT 'draft', author_id TEXT NOT NULL,
                group_id TEXT, cover_image TEXT, view_count INTEGER DEFAULT 0,
                like_count INTEGER DEFAULT 0, is_top INTEGER DEFAULT 0,
                published_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.execute(
            "INSERT INTO users (id, username, hashed_password) VALUES (?, ?, ?)",
            ("u-legacy", "legacy_user", "legacy-hash"),
        )
        conn.execute(
            "INSERT INTO posts (id, title, slug, content, summary, status, author_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("p-legacy", "Legacy", "legacy", "body", "old-summary", "published", "u-legacy"),
        )
        conn.commit()
    finally:
        conn.close()

    adapter = SQLiteBizAdapter(_dsn(db_file))
    await adapter.connect()
    try:
        await adapter.init_schema()
        await adapter.init_schema()  # 幂等：重复执行不报错

        users_cols = {row["name"] for row in await adapter._fetch("PRAGMA table_info(users)")}
        posts_cols = {row["name"] for row in await adapter._fetch("PRAGMA table_info(posts)")}
        assert "token_version" in users_cols
        assert "introduction" in posts_cols

        legacy_user = (await adapter.get("users", "u-legacy"))["data"]
        assert legacy_user["token_version"] == 0
        legacy_post = (await adapter.get("posts", "p-legacy"))["data"]
        assert legacy_post["introduction"] == "old-summary"
        assert (await adapter.get("posts", "p-legacy"))["data"]["title"] == "Legacy"

        tables = {row["name"] for row in await adapter._fetch(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert EXPECTED_TABLES <= tables
        indexes = {row["name"] for row in await adapter._fetch(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
        )}
        assert EXPECTED_INDEXES <= indexes
    finally:
        await adapter.disconnect()


@pytest_asyncio.fixture
async def admin_api(tmp_path, monkeypatch):
    """临时配置库 + ASGI 客户端（全局 config_db_manager 指向临时文件）"""
    monkeypatch.setattr(config_db_manager, "db_path", tmp_path / "config.db")
    monkeypatch.setattr(config_db_manager, "_initialized", False)
    await config_db_manager.initialize()
    auth_limiter.reset()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    config_db_manager.close()
    auth_limiter.reset()


@pytest.mark.asyncio
async def test_admin_manages_sqlite_database(admin_api: AsyncClient, tmp_path, monkeypatch):
    monkeypatch.setattr(db_manager, "_biz_adapter", None)
    login = await admin_api.post(
        "/api/admin/login",
        json={"username": DEFAULT_ADMIN["username"], "password": DEFAULT_ADMIN["password"]},
    )
    assert login.status_code == status.HTTP_200_OK, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    sqlite_path = tmp_path / "admin_biz.db"
    payload = {
        "name": "sqlite_cfg",
        "db_type": "sqlite",
        "database": str(sqlite_path),
    }
    try:
        # 保存 SQLite 配置
        created = await admin_api.post("/api/admin/database", json=payload, headers=headers)
        assert created.status_code == status.HTTP_200_OK, created.text
        assert created.json()["db_type"] == "sqlite"
        fetched = await admin_api.get("/api/admin/database", headers=headers)
        assert fetched.status_code == status.HTTP_200_OK
        assert fetched.json()["db_type"] == "sqlite"

        # 校验接口边界：/database/test 仅支持 PostgreSQL（SQLite 明确 422）
        test_resp = await admin_api.post("/api/admin/database/test", json=payload, headers=headers)
        assert test_resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, test_resp.text

        # 初始化前状态：未就绪
        init_status = await admin_api.get("/api/admin/database/init-status", headers=headers)
        assert init_status.status_code == status.HTTP_200_OK, init_status.text
        assert init_status.json()["ready"] is False

        # 初始化：创建 SQLite 文件与表
        init_resp = await admin_api.post("/api/admin/database/init", headers=headers)
        assert init_resp.status_code == status.HTTP_200_OK, init_resp.text
        assert init_resp.json()["ready"] is True
        assert sqlite_path.exists()
        conn = sqlite3.connect(sqlite_path)
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert EXPECTED_TABLES <= tables
        finally:
            conn.close()

        init_status2 = await admin_api.get("/api/admin/database/init-status", headers=headers)
        assert init_status2.json()["ready"] is True
        assert init_status2.json()["all_tables_exist"] is True

        # 连接：通过 db_manager 建立 SQLite 适配器
        connect = await admin_api.post("/api/admin/database/connect", headers=headers)
        assert connect.status_code == status.HTTP_200_OK, connect.text
        assert connect.json()["success"] is True
        assert db_manager.is_biz_db_ready is True
        assert isinstance(db_manager.db, SQLiteBizAdapter)

        # 切换数据库（SQLite 按 database 文件路径切换并初始化）
        switched_path = tmp_path / "switched.db"
        switch = await admin_api.post(
            "/api/admin/database/switch",
            json={"database": str(switched_path), "db_schema": "main"},
            headers=headers,
        )
        assert switch.status_code == status.HTTP_200_OK, switch.text
        body = switch.json()
        assert body["success"] is True and body["initialized"] is True
        assert switched_path.exists()
        stored = config_db_manager.get_active_database_config()
        assert stored.db_type.value == "sqlite" and stored.database == str(switched_path)

        # 初始化向导：保存配置 + 建库建表
        wizard_path = tmp_path / "wizard.db"
        wizard = await admin_api.post(
            "/api/admin/init-wizard/complete",
            json={"name": "wizard_sqlite", "db_type": "sqlite", "database": str(wizard_path)},
            headers=headers,
        )
        assert wizard.status_code == status.HTTP_200_OK, wizard.text
        assert wizard.json()["success"] is True
        assert wizard_path.exists()
    finally:
        await db_manager.close()


@pytest.mark.asyncio
async def test_sqlite_adapter_backs_router_endpoints(client: AsyncClient, tmp_path):
    """临时把全局业务库适配器换成 SQLite，验证路由层端到端契约"""
    sqlite_adapter = SQLiteBizAdapter(_dsn(tmp_path / "api.db"))
    await sqlite_adapter.connect()
    await sqlite_adapter.init_schema()
    original_adapter = db_manager._biz_adapter
    db_manager._biz_adapter = sqlite_adapter
    try:
        username = f"sqlite_api_{uuid.uuid4().hex[:8]}"
        password = PASSWORD
        hashed = await asyncio.to_thread(hash_password, password)
        created = await sqlite_adapter.insert(
            "users",
            {
                "username": username,
                "email": f"{username}@example.com",
                "hashed_password": hashed,
                "is_active": True,
                "is_superuser": False,
                "user_type": "user",
            },
        )
        user_id = created["id"]

        login = await client.post("/api/auth/token", data={"username": username, "password": password})
        assert login.status_code == status.HTTP_200_OK, login.text
        tokens = login.json()
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        tag_name = f"sqlite-tag-{uuid.uuid4().hex[:6]}"
        grp_name = f"sqlite-group-{uuid.uuid4().hex[:6]}"
        tag = await client.post("/api/tags/", json={"name": tag_name}, headers=headers)
        assert tag.status_code == status.HTTP_201_CREATED, tag.text
        group = await client.post("/api/groups/", json={"name": grp_name}, headers=headers)
        assert group.status_code == status.HTTP_201_CREATED, group.text
        group_id = group.json()["id"]

        token_word = f"sqlitepost{uuid.uuid4().hex[:6]}"
        post = await client.post(
            "/api/posts/",
            json={
                "title": f"{token_word} 标题",
                "content": "sqlite 正文 unique-content",
                "introduction": "sqlite 摘要",
                "status": "published",
                "tags": [tag_name],
                "group_id": group_id,
            },
            headers=headers,
        )
        assert post.status_code == status.HTTP_201_CREATED, post.text
        post_body = post.json()
        post_id = post_body["id"]
        assert post_body["author_name"] == username
        assert post_body["tags"] == [tag_name]
        assert post_body["group_name"] == grp_name

        # 列表 / 标签筛选 / 计数 / 搜索
        listed = await client.get("/api/posts/", params={"limit": 10})
        assert listed.status_code == status.HTTP_200_OK, listed.text
        assert any(it["id"] == post_id for it in listed.json()["items"])
        tagged = await client.get("/api/posts/", params={"tag": tag_name, "limit": 10})
        assert tagged.status_code == status.HTTP_200_OK, tagged.text
        assert tagged.json()["total"] == 1
        count = await client.get("/api/posts/count", params={"tag": tag_name})
        assert count.status_code == status.HTTP_200_OK and count.json()["count"] == 1
        search = await client.get("/api/search/", params={"q": token_word, "type": "posts"})
        assert search.status_code == status.HTTP_200_OK, search.text
        assert search.json()["posts"][0]["id"] == post_id
        suggest = await client.get("/api/search/suggest", params={"q": "sqlite-tag"})
        assert suggest.status_code == status.HTTP_200_OK, suggest.text

        # 评论（匿名 + 登录）与评论列表
        anon_comment = await client.post(
            "/api/comments",
            json={"post_id": post_id, "content": "SQLite 匿名评论", "author_name": "匿名" + "甲"},
            headers={"X-Forwarded-For": "2001:db8:ffff::1"},
        )
        # 默认不信任 XFF：匿名评论落库直连地址（唯一性由独立库保证）
        assert anon_comment.status_code == status.HTTP_201_CREATED, anon_comment.text
        root_id = anon_comment.json()["id"]
        reply = await client.post(
            "/api/comments",
            json={"post_id": post_id, "content": "SQLite 登录回复", "parent_id": root_id},
            headers=headers,
        )
        assert reply.status_code == status.HTTP_201_CREATED, reply.text
        comments = await client.get("/api/comments/", params={"post_id": post_id})
        assert comments.status_code == status.HTTP_200_OK, comments.text
        assert comments.json()["total"] == 1
        assert comments.json()["comments"][0]["reply_count"] == 1
        detail = await client.get(f"/api/comments/{root_id}")
        assert detail.status_code == status.HTTP_200_OK, detail.text

        # 点赞 + 我的点赞 + 点赞者
        liked = await client.post(f"/api/likes/{post_id}", headers=headers)
        assert liked.status_code == status.HTTP_201_CREATED, liked.text
        assert liked.json()["like_count"] == 1
        status_resp = await client.get(f"/api/likes/{post_id}/status", headers=headers)
        assert status_resp.status_code == status.HTTP_200_OK and status_resp.json()["is_liked"] is True
        my_likes = await client.get("/api/likes/user/me", headers=headers)
        assert my_likes.status_code == status.HTTP_200_OK
        assert my_likes.json()[0]["post_id"] == post_id
        likers = await client.get(f"/api/likes/post/{post_id}/users")
        assert likers.status_code == status.HTTP_200_OK and likers.json()[0]["username"] == username

        # 统计 / 首页数据
        stats_resp = await client.get("/api/stats/summary")
        assert stats_resp.status_code == status.HTTP_200_OK, stats_resp.text
        assert stats_resp.json()["post_count"] == 1

        # 登出：旧 token 失效（token_version 已递增）
        logout = await client.post("/api/auth/logout", headers=headers)
        assert logout.status_code == status.HTTP_200_OK, logout.text
        me = await client.get("/api/users/me", headers=headers)
        assert me.status_code == status.HTTP_401_UNAUTHORIZED
        assert (await sqlite_adapter.get("users", user_id))["data"]["token_version"] == 1
    finally:
        db_manager._biz_adapter = original_adapter
        await sqlite_adapter.disconnect()
