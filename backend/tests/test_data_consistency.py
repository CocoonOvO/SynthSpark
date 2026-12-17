"""
数据一致性 / 事务 / 唯一约束 / 计数口径测试（task-50）

覆盖（PG 为主，SQLite 在关键路径同样验证）：
- 点赞唯一性：部分唯一索引 + 历史重复数据清理（幂等迁移）+ 缓存点赞数对账
- 并发点赞/取消、匿名点赞与匿名评论限流并发（原子，不双计/不超发）
- 文章创建/更新/删除事务回滚（注入失败点不留半成品）；分组置空/换组缓存重算；删用户级联清理
- 点赞数全链路以 likes 真实聚合为准（列表/详情/搜索/点赞状态/我的点赞一致）
- 我的点赞只含存在且已发布文章；删除用户/文章后计数不残留
- 公开统计只算已发布文章与活跃用户
- SQLite 对应事务/唯一约束/缓存维护验证
"""
import asyncio
import uuid

import asyncpg
import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient

from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.db_manager import db_manager
from app.main import app
from app.utils.security import get_password_hash

PASSWORD = "data_cons_pass_1234"


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _unique_ip() -> str:
    h = uuid.uuid4().hex
    return f"2001:db8:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}"


def _client_with_ip(ip: str) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, client=(ip, 4321)), base_url="http://test")


async def _create_user_direct(prefix: str, *, is_superuser: bool = False, password: str = PASSWORD):
    username = f"{prefix}_{_uid()}"
    inserted = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(password),
            "is_active": True,
            "is_superuser": is_superuser,
            "user_type": "user",
        },
    )
    assert inserted.get("success"), inserted
    return inserted["data"]["id"], username


async def _make_account(client: AsyncClient, prefix: str):
    user_id, username = await _create_user_direct(prefix)
    login = await client.post("/api/auth/token", data={"username": username, "password": PASSWORD})
    assert login.status_code == status.HTTP_200_OK, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return user_id, headers


async def _create_post(post_id_owner: str, title: str, **overrides) -> dict:
    slug = f"post-{_uid()}"
    data = {
        "title": title,
        "slug": slug,
        "content": "content",
        "status": "published",
        "author_id": post_id_owner,
    }
    data.update(overrides)
    created = await db_manager.db.insert("posts", data)
    assert created.get("success"), created
    return created["data"]


# ═══════════════ PG：点赞唯一性 + 幂等迁移 + 并发不双计 ═══════════════

@pytest.mark.asyncio
async def test_likes_unique_migration_and_concurrency_pg(client: AsyncClient):
    db = db_manager.db
    uid = _uid()
    user_id, headers = await _make_account(client, "like_u")
    post = await _create_post(user_id, f"like post {uid}")
    post_id = post["id"]
    try:
        # 重复点赞幂等（不双计）
        r1 = await client.post(f"/api/likes/{post_id}", headers=headers)
        assert r1.status_code == status.HTTP_201_CREATED, r1.text
        assert r1.json()["like_count"] == 1
        r2 = await client.post(f"/api/likes/{post_id}", headers=headers)
        assert r2.status_code == status.HTTP_201_CREATED, r2.text
        assert r2.json()["like_count"] == 1
        assert (await db.count("likes", filters={"post_id": post_id}))["count"] == 1
        assert (await db.get("posts", post_id))["data"]["like_count"] == 1

        # 并发重复点赞（20 个并发请求同一用户）→ 只有 1 条点赞记录、计数 1
        unlike = await client.delete(f"/api/likes/{post_id}", headers=headers)
        assert unlike.status_code == status.HTTP_200_OK and unlike.json()["like_count"] == 0
        responses = await asyncio.gather(
            *[client.post(f"/api/likes/{post_id}", headers=headers) for _ in range(20)]
        )
        assert all(r.status_code == status.HTTP_201_CREATED for r in responses), [
            (r.status_code, r.text) for r in responses
        ]
        assert all(r.json()["like_count"] == 1 for r in responses)
        assert (await db.count("likes", filters={"post_id": post_id}))["count"] == 1

        # 匿名同一 token 并发点赞 → 幂等 1 条，计数 2（用户 1 + 匿名 1）
        anon_token = f"anon-{uid}"
        ip = _unique_ip()
        async with _client_with_ip(ip) as anon_client:
            anon_responses = await asyncio.gather(
                *[
                    anon_client.post(
                        f"/api/likes/{post_id}", headers={"X-Anonymous-Token": anon_token}
                    )
                    for _ in range(8)
                ]
            )
        assert all(r.status_code == status.HTTP_201_CREATED for r in anon_responses), [
            (r.status_code, r.text) for r in anon_responses
        ]
        assert all(r.json()["like_count"] == 2 for r in anon_responses)
        assert (await db.count("likes", filters={"post_id": post_id}))["count"] == 2
        assert (await db.get("posts", post_id))["data"]["like_count"] == 2

        # 历史重复点赞 → 幂等迁移清理 + 建部分唯一索引 + 缓存对账（可重入）
        await db._execute("DROP INDEX IF EXISTS public.uq_likes_post_user")
        await db._execute("DROP INDEX IF EXISTS public.uq_likes_post_anonymous_token")
        await db._execute(
            """
            INSERT INTO public.likes (post_id, user_id, like_type, ip_address, created_at)
            VALUES ($1, $2, 'user', '2001:db8::1', NOW())
            """,
            post_id, user_id,
        )
        await db._execute(
            """
            INSERT INTO public.likes (post_id, anonymous_token, like_type, ip_address, created_at)
            VALUES ($1, $2, 'anonymous', '2001:db8::2', NOW())
            """,
            post_id, anon_token,
        )
        await db.update("posts", post_id, {"like_count": 99})

        await db.ensure_likes_unique_constraints()
        await db.ensure_likes_unique_constraints()  # 幂等重复执行
        await db.reconcile_like_counts()

        assert (await db.count("likes", filters={"post_id": post_id}))["count"] == 2
        assert (await db.get("posts", post_id))["data"]["like_count"] == 2
        index_rows = await db._fetch(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
        )
        index_names = {r["indexname"] for r in index_rows}
        assert {"uq_likes_post_user", "uq_likes_post_anonymous_token"} <= index_names

        # 唯一索引生效：绕过业务直插重复行会触发唯一冲突
        with pytest.raises(asyncpg.UniqueViolationError):
            await db._execute(
                """
                INSERT INTO public.likes (post_id, user_id, like_type, ip_address, created_at)
                VALUES ($1, $2, 'user', '2001:db8::3', NOW())
                """,
                post_id, user_id,
            )
    finally:
        await db.delete("users", user_id)


# ═══════════════ PG：匿名点赞/评论限流并发（原子不超发） ═══════════════

@pytest.mark.asyncio
async def test_anonymous_like_and_comment_limit_concurrency_pg(client: AsyncClient, monkeypatch):
    db = db_manager.db
    uid = _uid()
    user_id, _ = await _create_user_direct("limit_owner")
    post = await _create_post(user_id, f"limit post {uid}")
    post_id = post["id"]
    try:
        # 匿名点赞限流：限额 3，并发 10 请求同一 IP → 只成功 3 个（其余 429），落库 3 条
        monkeypatch.setattr("app.routers.likes.IP_DAILY_LIMIT", 3)
        ip_like = _unique_ip()
        async with _client_with_ip(ip_like) as anon_client:
            like_responses = await asyncio.gather(
                *[anon_client.post(f"/api/likes/{post_id}") for _ in range(10)]
            )
        like_codes = [r.status_code for r in like_responses]
        assert like_codes.count(status.HTTP_201_CREATED) == 3, [
            (r.status_code, r.text) for r in like_responses
        ]
        assert like_codes.count(status.HTTP_429_TOO_MANY_REQUESTS) == 7
        assert (await db.count("likes", filters={"post_id": post_id}))["count"] == 3
        assert (await db.get("posts", post_id))["data"]["like_count"] == 3

        # 匿名评论限流：限额 4（间隔 0），并发 10 请求同一 IP → 只成功 4 条，其余 429
        monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_DAILY_LIMIT", 4)
        monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_MIN_INTERVAL", 0)
        ip_comment = _unique_ip()
        async with _client_with_ip(ip_comment) as anon_client:
            comment_responses = await asyncio.gather(
                *[
                    anon_client.post(
                        "/api/comments",
                        json={
                            "post_id": post_id,
                            "content": f"并发评论 {i} {uid}",
                            "author_name": "并发访客",
                        },
                    )
                    for i in range(10)
                ]
            )
        comment_codes = [r.status_code for r in comment_responses]
        assert comment_codes.count(status.HTTP_201_CREATED) == 4, [
            (r.status_code, r.text) for r in comment_responses
        ]
        assert comment_codes.count(status.HTTP_429_TOO_MANY_REQUESTS) == 6
        assert (await db.count("comments", filters={"post_id": post_id}))["count"] == 4
    finally:
        await db.delete("users", user_id)


# ═══════════════ PG：文章写事务回滚 + 分组缓存（置空/换组/删除） ═══════════════

@pytest.mark.asyncio
async def test_post_transactions_and_group_cache_pg(client: AsyncClient, monkeypatch):
    db = db_manager.db
    uid = _uid()
    user_id, headers = await _make_account(client, "uow_author")
    tag_a = f"uow_a_{uid}"
    tag_b = f"uow_b_{uid}"
    group_names = {"a": f"uow_group_a_{uid}", "b": f"uow_group_b_{uid}"}
    group_ids = {}
    post_id = None
    try:
        # 1) 创建文章：标签关联失败 → 整体回滚（文章、标签都不留）
        title = f"uow post {uid}"
        with monkeypatch.context() as m:
            async def failing_add_tag(*args, **kwargs):
                raise ConnectionError("inject add_post_tag failure")

            m.setattr(db, "add_post_tag", failing_add_tag)
            r = await client.post(
                "/api/posts/",
                json={"title": title, "content": "x", "status": "draft", "tags": [tag_a]},
                headers=headers,
            )
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
        assert (await db.find("posts", filters={"title": title}))["data"] == []
        assert (await db.find("tags", filters={"name": tag_a}))["data"] == []

        # 2) 正常创建分组/标签文章
        for key, name in group_names.items():
            g = await client.post("/api/groups/", json={"name": name}, headers=headers)
            assert g.status_code == status.HTTP_201_CREATED, g.text
            group_ids[key] = g.json()["id"]

        created = await client.post(
            "/api/posts/",
            json={
                "title": f"uow post {uid}",
                "content": "orig content",
                "status": "published",
                "tags": [tag_a],
                "group_id": group_ids["a"],
            },
            headers=headers,
        )
        assert created.status_code == status.HTTP_201_CREATED, created.text
        body = created.json()
        post_id = body["id"]
        assert body["tags"] == [tag_a] and body["group_id"] == group_ids["a"]
        assert (await db.get("groups", group_ids["a"]))["data"]["post_count"] == 1
        tag_a_row = (await db.find("tags", filters={"name": tag_a}))["data"][0]
        assert tag_a_row["post_count"] == 1

        # 3) 更新文章：标签替换失败 → 回滚（标题/内容/标签/分组计数都保持原样）
        with monkeypatch.context() as m:
            async def failing_add_tag(*args, **kwargs):
                raise ConnectionError("inject add_post_tag failure")

            m.setattr(db, "add_post_tag", failing_add_tag)
            r = await client.put(
                f"/api/posts/{post_id}",
                json={
                    "title": "CHANGED TITLE",
                    "content": "changed content",
                    "tags": [tag_b],
                    "group_id": group_ids["b"],
                },
                headers=headers,
            )
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
        stored = (await db.get("posts", post_id))["data"]
        assert stored["title"] == f"uow post {uid}"
        assert stored["content"] == "orig content"
        assert stored["group_id"] == group_ids["a"]
        assert (await db.get_post_tags(post_id))["data"][0]["name"] == tag_a
        assert (await db.find("tags", filters={"name": tag_b}))["data"] == []
        assert (await db.get("groups", group_ids["a"]))["data"]["post_count"] == 1
        assert (await db.get("groups", group_ids["b"]))["data"]["post_count"] == 0

        # 4) 清空 group_id（PUT group_id=null）→ 旧组缓存重算为 0（修复旧条件跳过）
        cleared = await client.put(
            f"/api/posts/{post_id}", json={"group_id": None}, headers=headers
        )
        assert cleared.status_code == status.HTTP_200_OK, cleared.text
        assert cleared.json()["group_id"] is None
        assert (await db.get("groups", group_ids["a"]))["data"]["post_count"] == 0
        group_a_api = await client.get(f"/api/groups/{group_ids['a']}")
        assert group_a_api.status_code == 200 and group_a_api.json()["post_count"] == 0

        # 5) 换组 + 标签替换（含重复标签去重）→ 旧组/新组、旧标签/新标签计数正确
        updated = await client.put(
            f"/api/posts/{post_id}",
            json={"group_id": group_ids["b"], "tags": [tag_b, tag_b]},
            headers=headers,
        )
        assert updated.status_code == status.HTTP_200_OK, updated.text
        assert updated.json()["group_id"] == group_ids["b"]
        assert updated.json()["tags"] == [tag_b]
        assert (await db.get("groups", group_ids["a"]))["data"]["post_count"] == 0
        assert (await db.get("groups", group_ids["b"]))["data"]["post_count"] == 1
        tag_a_row = (await db.find("tags", filters={"name": tag_a}))["data"][0]
        tag_b_row = (await db.find("tags", filters={"name": tag_b}))["data"][0]
        assert tag_a_row["post_count"] == 0 and tag_b_row["post_count"] == 1

        # 6) 删除文章：标签递减/分组重算过程中注入失败 → 回滚（文章与关联仍在）
        original_execute = db._execute

        async def failing_delete_cleanup(query, *args):
            if "UPDATE" in query and "post_count" in query and "GREATEST" in query:
                raise ConnectionError("inject delete tag cleanup failure")
            return await original_execute(query, *args)

        with monkeypatch.context() as m:
            m.setattr(db, "_execute", failing_delete_cleanup)
            r = await client.delete(f"/api/posts/{post_id}", headers=headers)
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
        assert (await db.get("posts", post_id))["success"] is True
        assert (await db.get_post_tags(post_id))["data"][0]["name"] == tag_b
        tag_b_row = (await db.find("tags", filters={"name": tag_b}))["data"][0]
        assert tag_b_row["post_count"] == 1
        assert (await db.get("groups", group_ids["b"]))["data"]["post_count"] == 1

        # 7) 正常删除：标签计数回 0、分组缓存回 0、文章不存在
        deleted = await client.delete(f"/api/posts/{post_id}", headers=headers)
        assert deleted.status_code == status.HTTP_200_OK, deleted.text
        assert (await db.get("posts", post_id))["success"] is False
        tag_b_row = (await db.find("tags", filters={"name": tag_b}))["data"][0]
        assert tag_b_row["post_count"] == 0
        assert (await db.get("groups", group_ids["b"]))["data"]["post_count"] == 0
        post_id = None
    finally:
        if post_id:
            await db.delete("posts", post_id)
        for name in (tag_a, tag_b):
            rows = await db.find("tags", filters={"name": name})
            for row in rows.get("data", []):
                await db.delete("tags", row["id"])
        for gid in group_ids.values():
            await db.delete("groups", gid)
        await db.delete("users", user_id)


# ═══════════════ PG：点赞数全链路口径一致 + 我的点赞过滤 ═══════════════

async def _assert_like_count(
    client: AsyncClient, post_id: str, title: str, headers: dict, expected: int, check_cache: bool = True
):
    db = db_manager.db
    # 列表
    listed = await client.get("/api/posts/", params={"limit": 100})
    assert listed.status_code == 200, listed.text
    item = next((i for i in listed.json()["items"] if i["id"] == post_id), None)
    assert item is not None and item["like_count"] == expected
    # 详情
    detail = await client.get(f"/api/posts/{post_id}")
    assert detail.status_code == 200 and detail.json()["like_count"] == expected
    # 搜索
    searched = await client.get("/api/search/", params={"q": title, "type": "posts", "limit": 100})
    assert searched.status_code == 200, searched.text
    sp = next((p for p in searched.json()["posts"] if p["id"] == post_id), None)
    assert sp is not None and sp["like_count"] == expected
    # 点赞状态
    like_status = await client.get(f"/api/likes/{post_id}/status", headers=headers)
    assert like_status.status_code == 200, like_status.text
    assert like_status.json()["like_count"] == expected
    assert like_status.json()["is_liked"] is (expected > 0)
    # 我的点赞
    mine = await client.get("/api/likes/user/me", params={"page_size": 100}, headers=headers)
    assert mine.status_code == 200, mine.text
    mine_item = next((x for x in mine.json() if x["post_id"] == post_id), None)
    if expected > 0:
        assert mine_item is not None and mine_item["like_count"] == expected
    else:
        assert mine_item is None
    # 缓存列（真实聚合读接口不受脏缓存影响；可选校验缓存同步值）
    if check_cache:
        cached = (await db.get("posts", post_id))["data"]["like_count"]
        assert cached == expected


@pytest.mark.asyncio
async def test_like_count_consistency_and_my_likes_pg(client: AsyncClient):
    db = db_manager.db
    uid = _uid()
    author_id, author_headers = await _make_account(client, "like_author")
    viewer_id, viewer_headers = await _make_account(client, "like_viewer")
    title = f"likecount {uid}"
    post = await _create_post(author_id, title)
    post_id = post["id"]
    draft_title = f"likedraft {uid}"
    draft = await _create_post(author_id, draft_title, status="draft")
    draft_id = draft["id"]
    try:
        # 点赞 → 各接口一致为 1
        r = await client.post(f"/api/likes/{post_id}", headers=viewer_headers)
        assert r.status_code == status.HTTP_201_CREATED and r.json()["like_count"] == 1
        await _assert_like_count(client, post_id, title, viewer_headers, 1)

        # 重复点赞幂等，仍为 1
        r = await client.post(f"/api/likes/{post_id}", headers=viewer_headers)
        assert r.status_code == status.HTTP_201_CREATED and r.json()["like_count"] == 1
        await _assert_like_count(client, post_id, title, viewer_headers, 1)

        # 缓存列被改脏：读接口仍以 likes 真实聚合为准；对账后缓存列归位
        await db.update("posts", post_id, {"like_count": 99})
        await _assert_like_count(client, post_id, title, viewer_headers, 1, check_cache=False)
        await db.reconcile_like_counts()
        assert (await db.get("posts", post_id))["data"]["like_count"] == 1

        # 取消点赞 → 各接口一致为 0
        r = await client.delete(f"/api/likes/{post_id}", headers=viewer_headers)
        assert r.status_code == status.HTTP_200_OK and r.json()["like_count"] == 0
        await _assert_like_count(client, post_id, title, viewer_headers, 0)

        # 我的点赞不包含草稿文章（仅存在且已发布）
        like_draft = await client.post(f"/api/likes/{draft_id}", headers=viewer_headers)
        assert like_draft.status_code == status.HTTP_201_CREATED, like_draft.text
        await client.post(f"/api/likes/{post_id}", headers=viewer_headers)
        mine = await client.get("/api/likes/user/me", params={"page_size": 100}, headers=viewer_headers)
        assert mine.status_code == 200, mine.text
        mine_ids = [x["post_id"] for x in mine.json()]
        assert post_id in mine_ids and draft_id not in mine_ids

        # 已删文章从我的点赞消失
        deleted = await client.delete(f"/api/posts/{post_id}", headers=author_headers)
        assert deleted.status_code == status.HTTP_200_OK, deleted.text
        mine2 = await client.get("/api/likes/user/me", params={"page_size": 100}, headers=viewer_headers)
        assert mine2.status_code == 200
        assert post_id not in [x["post_id"] for x in mine2.json()]
    finally:
        await db.delete("users", viewer_id)
        await db.delete("users", author_id)


# ═══════════════ PG：删用户级联后分组/标签/点赞缓存清理 ═══════════════

@pytest.mark.asyncio
async def test_user_delete_cleanup_caches_pg(client: AsyncClient):
    db = db_manager.db
    uid = _uid()
    a_id, _ = await _create_user_direct("del_a")
    b_id, _ = await _create_user_direct("del_b")
    group = await db.insert("groups", {"name": f"del_group_{uid}", "post_count": 9})
    tag = await db.insert("tags", {"name": f"del_tag_{uid}", "post_count": 9})
    try:
        post_a = await _create_post(
            a_id, f"del postA {uid}", group_id=group["id"]
        )
        post_b = await _create_post(b_id, f"del postB {uid}")
        assert (await db.add_post_tag(post_a["id"], tag["id"]))["success"]
        await db.create_like_atomic(post_a["id"], user_id=b_id)
        await db.create_like_atomic(post_b["id"], user_id=a_id)

        # 人为把缓存列改脏，验证删用户路径按真实关系重算
        await db.update("groups", group["id"], {"post_count": 9})
        await db.update("tags", tag["id"], {"post_count": 9})
        await db.update("posts", post_b["id"], {"like_count": 9})

        deleted = await db.delete("users", a_id)
        assert deleted.get("success") is True

        # A 的文章/评论/点赞级联清理；受影响缓存按真实关系重算
        assert (await db.get("posts", post_a["id"]))["success"] is False
        assert (await db.get("groups", group["id"]))["data"]["post_count"] == 0
        assert (await db.get("tags", tag["id"]))["data"]["post_count"] == 0
        assert (await db.get("posts", post_b["id"]))["success"] is True
        assert (await db.get("posts", post_b["id"]))["data"]["like_count"] == 0
        assert (await db.count("likes", filters={"post_id": post_b["id"]}))["count"] == 0
    finally:
        await db.delete("users", b_id)
        await db.delete("groups", group["id"])
        await db.delete("tags", tag["id"])


# ═══════════════ PG：公开统计只算已发布文章与活跃用户 ═══════════════

@pytest.mark.asyncio
async def test_stats_summary_scope_pg(client: AsyncClient):
    db = db_manager.db
    uid = _uid()
    before_resp = await client.get("/api/stats/summary")
    assert before_resp.status_code == 200
    before = before_resp.json()

    agent_active = await db.insert(
        "users",
        {
            "username": f"st_agent_on_{uid}",
            "hashed_password": "x",
            "is_active": True,
            "user_type": "agent",
        },
    )
    agent_inactive = await db.insert(
        "users",
        {
            "username": f"st_agent_off_{uid}",
            "hashed_password": "x",
            "is_active": False,
            "user_type": "agent",
        },
    )
    author = await db.insert(
        "users",
        {"username": f"st_author_{uid}", "hashed_password": "x", "is_active": True},
    )
    try:
        await _create_post(author["id"], f"stats pub {uid}", status="published", view_count=5)
        await _create_post(author["id"], f"stats draft {uid}", status="draft", view_count=100)
        await _create_post(author["id"], f"stats arch {uid}", status="archived", view_count=50)

        after_resp = await client.get("/api/stats/summary")
        assert after_resp.status_code == 200
        after = after_resp.json()
        assert after["agent_count"] == before["agent_count"] + 1  # 仅活跃 agent
        assert after["post_count"] == before["post_count"] + 1  # 仅已发布
        assert after["total_views"] == before["total_views"] + 5  # 仅已发布文章浏览量
    finally:
        await db.delete("users", author["id"])
        await db.delete("users", agent_active["id"])
        await db.delete("users", agent_inactive["id"])


# ═══════════════ SQLite：点赞唯一/原子/迁移与缓存对账 ═══════════════

@pytest.mark.asyncio
async def test_sqlite_likes_atomic_unique_and_migration(tmp_path):
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'likes.db'}")
    await adapter.connect()
    try:
        await adapter.init_schema()
        user = await adapter.insert("users", {"username": "sq_like_user", "hashed_password": "x"})
        post = await adapter.insert(
            "posts",
            {
                "title": "sq like post",
                "slug": "sq-like-post",
                "content": "x",
                "status": "published",
                "author_id": user["id"],
            },
        )
        post_id = post["id"]

        # 并发重复点赞（同用户）→ 仅 1 条、计数 1
        results = await asyncio.gather(
            *[adapter.create_like_atomic(post_id, user_id=user["id"]) for _ in range(20)]
        )
        assert all(r.get("success") for r in results)
        assert all(r.get("like_count") == 1 for r in results)
        assert (await adapter.count("likes", filters={"post_id": post_id}))["count"] == 1
        assert (await adapter.get("posts", post_id))["data"]["like_count"] == 1

        # 匿名限流并发（限额 3，10 个不同 token）→ 仅 3 条 allowed
        anon_results = await asyncio.gather(
            *[
                adapter.create_like_atomic(
                    post_id,
                    anonymous_token=f"tok-{i}",
                    like_type="anonymous",
                    ip_address="10.1.1.1",
                    daily_limit=3,
                )
                for i in range(10)
            ]
        )
        assert sum(1 for r in anon_results if r.get("allowed") and r.get("created")) == 3
        assert sum(1 for r in anon_results if not r.get("allowed")) == 7
        assert (await adapter.count("likes", filters={"post_id": post_id}))["count"] == 4
        assert (await adapter.get("posts", post_id))["data"]["like_count"] == 4

        # 取消点赞幂等
        removed = await adapter.remove_like_atomic(post_id, user_id=user["id"])
        assert removed["success"] is True and removed["removed"] is True and removed["like_count"] == 3
        again = await adapter.remove_like_atomic(post_id, user_id=user["id"])
        assert again["success"] is True and again["removed"] is False and again["like_count"] == 3
        assert (await adapter.get("posts", post_id))["data"]["like_count"] == 3
    finally:
        await adapter.disconnect()

    # 历史重复数据迁移：未建唯一索引前插入重复行 → init_schema 清理重复 + 建唯一索引 + 对账
    legacy = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'legacy_likes.db'}")
    await legacy.connect()
    try:
        # 先建出完整结构，再删掉唯一索引模拟“旧库无唯一约束”并灌入历史重复数据
        await legacy.init_schema()
        await legacy._execute("DROP INDEX IF EXISTS uq_likes_post_user")
        await legacy._execute("DROP INDEX IF EXISTS uq_likes_post_anonymous_token")
        u = await legacy.insert("users", {"username": "legacy_u", "hashed_password": "x"})
        p = await legacy.insert(
            "posts",
            {
                "title": "legacy post",
                "slug": "legacy-post",
                "content": "x",
                "status": "published",
                "author_id": u["id"],
            },
        )
        pid = p["id"]
        for _ in range(2):
            await legacy._execute(
                "INSERT INTO likes (id, post_id, user_id, like_type, ip_address) VALUES (?, ?, ?, 'user', ?)",
                str(uuid.uuid4()), pid, u["id"], "10.2.2.2",
            )
        for token in ("dup-tok", "dup-tok"):
            await legacy._execute(
                "INSERT INTO likes (id, post_id, anonymous_token, like_type, ip_address) VALUES (?, ?, ?, 'anonymous', ?)",
                str(uuid.uuid4()), pid, token, "10.2.2.3",
            )
        await legacy.update("posts", pid, {"like_count": 0})

        await legacy.init_schema()
        await legacy.init_schema()  # 幂等

        assert (await legacy.count("likes", filters={"post_id": pid}))["count"] == 2
        assert (await legacy.get("posts", pid))["data"]["like_count"] == 2
        index_rows = await legacy._fetch(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'uq_%'"
        )
        assert {r["name"] for r in index_rows} >= {
            "uq_likes_post_user", "uq_likes_post_anonymous_token"
        }
        with pytest.raises(Exception):
            await legacy._execute(
                "INSERT INTO likes (id, post_id, user_id, like_type, ip_address) VALUES (?, ?, ?, 'user', ?)",
                str(uuid.uuid4()), pid, u["id"], "10.2.2.4",
            )
    finally:
        await legacy.disconnect()


# ═══════════════ SQLite：评论限流原子 + 事务回滚 + 缓存维护 ═══════════════

@pytest.mark.asyncio
async def test_sqlite_comments_limit_uow_and_cache(tmp_path):
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'consistency.db'}")
    await adapter.connect()
    try:
        await adapter.init_schema()
        author = await adapter.insert("users", {"username": "sq_c_author", "hashed_password": "x"})
        post = await adapter.insert(
            "posts",
            {
                "title": "sq comment post",
                "slug": "sq-comment-post",
                "content": "x",
                "status": "published",
                "author_id": author["id"],
            },
        )
        post_id = post["id"]
        base_comment = {
            "id": str(uuid.uuid4()),
            "post_id": post_id,
            "author_id": None,
            "author_name": "匿名",
            "ip_address": "10.9.9.9",
            "content": "x",
            "is_deleted": False,
        }
        results = await asyncio.gather(
            *[
                adapter.create_comment_atomic(
                    {**base_comment, "id": str(uuid.uuid4()), "content": f"c-{i}"},
                    anonymous=True,
                    daily_limit=3,
                    min_interval=0,
                )
                for i in range(10)
            ]
        )
        assert sum(1 for r in results if r.get("created")) == 3
        assert sum(1 for r in results if r.get("created") is False) == 7
        assert (await adapter.count("comments", filters={"post_id": post_id}))["count"] == 3

        # 事务回滚：块内第二步失败，第一步写入也回滚
        with pytest.raises(ConnectionError):
            async with adapter.transaction():
                await adapter.insert(
                    "posts",
                    {
                        "title": "rollback post",
                        "slug": "rollback-post",
                        "content": "x",
                        "status": "draft",
                        "author_id": author["id"],
                    },
                )
                await adapter.insert("tags", {"name": "rollback-tag"})
                raise ConnectionError("inject rollback")
        assert (await adapter.find("posts", filters={"slug": "rollback-post"}))["data"] == []
        assert (await adapter.find("tags", filters={"name": "rollback-tag"}))["data"] == []

        # 分组/标签缓存：清空分组、换组、删文、删用户
        group1 = await adapter.insert("groups", {"name": "sq_g1", "post_count": 7})
        group2 = await adapter.insert("groups", {"name": "sq_g2", "post_count": 7})
        tag = await adapter.insert("tags", {"name": "sq_tag", "post_count": 0})
        p = await adapter.insert(
            "posts",
            {
                "title": "sq cache post",
                "slug": "sq-cache-post",
                "content": "x",
                "status": "published",
                "author_id": author["id"],
                "group_id": group1["id"],
            },
        )
        await adapter.add_post_tag(p["id"], tag["id"])
        assert (await adapter.get("groups", group1["id"]))["data"]["post_count"] == 1
        assert (await adapter.get("tags", tag["id"]))["data"]["post_count"] == 1
        # 清空分组
        await adapter.update("posts", p["id"], {"group_id": None})
        assert (await adapter.get("groups", group1["id"]))["data"]["post_count"] == 0
        # 换组
        await adapter.update("posts", p["id"], {"group_id": group2["id"]})
        assert (await adapter.get("groups", group1["id"]))["data"]["post_count"] == 0
        assert (await adapter.get("groups", group2["id"]))["data"]["post_count"] == 1
        # 删文：标签递减、分组重算
        await adapter.delete("posts", p["id"])
        assert (await adapter.get("tags", tag["id"]))["data"]["post_count"] == 0
        assert (await adapter.get("groups", group2["id"]))["data"]["post_count"] == 0

        # 删用户：级联清理受影响分组/标签/点赞缓存
        user_a = await adapter.insert("users", {"username": "sq_del_a", "hashed_password": "x"})
        user_b = await adapter.insert("users", {"username": "sq_del_b", "hashed_password": "x"})
        post_a = await adapter.insert(
            "posts",
            {
                "title": "sq del A", "slug": "sq-del-a", "content": "x",
                "status": "published", "author_id": user_a["id"], "group_id": group1["id"],
            },
        )
        await adapter.add_post_tag(post_a["id"], tag["id"])
        post_b = await adapter.insert(
            "posts",
            {
                "title": "sq del B", "slug": "sq-del-b", "content": "x",
                "status": "published", "author_id": user_b["id"],
            },
        )
        await adapter.create_like_atomic(post_a["id"], user_id=user_b["id"])
        await adapter.create_like_atomic(post_b["id"], user_id=user_a["id"])
        await adapter.update("groups", group1["id"], {"post_count": 9})
        await adapter.update("tags", tag["id"], {"post_count": 9})
        await adapter.update("posts", post_b["id"], {"like_count": 9})

        await adapter.delete("users", user_a["id"])
        assert (await adapter.get("posts", post_a["id"]))["success"] is False
        assert (await adapter.get("groups", group1["id"]))["data"]["post_count"] == 0
        assert (await adapter.get("tags", tag["id"]))["data"]["post_count"] == 0
        assert (await adapter.get("posts", post_b["id"]))["data"]["like_count"] == 0
    finally:
        await adapter.disconnect()
