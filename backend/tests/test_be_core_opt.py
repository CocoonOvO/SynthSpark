"""
后端核心正确性与查询优化回归测试（task-15）

覆盖：
- P0-01 匿名评论参与搜索不再 500（author_id 可空）
- P0-02 标签筛选下推 SQL：分页/total/count 一致
- P0-03 DB 时间写入统一 aware UTC（含适配器 update 与点赞限流滚动窗口）
- P0-04 未发布文章评论不可公开读/搜，作者本人/超管可读，重发后恢复
- P1-01 文章列表/搜索/点赞列表批量补全（查询数不随条数线性增长）
- P1-02 评论列表超过 100 条不被截断、total 正确、回复树与批量作者
- P1-03 slug 唯一性改用点查，不再全表拉取；重复仍返回 400
- P1-07 分页边界 422 与文章 status 枚举校验
- P1-13 幂等索引与 find 的键校验/列投影/稳定排序
"""
import uuid

import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient

from app.db_manager import db_manager
from app.main import app
from app.utils.security import get_password_hash

PASSWORD = "be_core_pass_1234"


def _name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _unique_ip() -> str:
    """每次调用生成唯一 IPv6 地址，避免既有匿名限流（按 IP/24h）跨运行累积干扰"""
    h = uuid.uuid4().hex
    return f"2001:db8:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}"


def _client_with_ip(ip: str) -> AsyncClient:
    """按直连对端 IP 构造客户端（默认不信任 XFF，匿名限流按直连 IP 计）"""
    return AsyncClient(transport=ASGITransport(app=app, client=(ip, 4321)), base_url="http://test")


async def _create_account(client: AsyncClient, *, is_superuser: bool = False, prefix: str = "be_core"):
    username = _name(prefix)
    created = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(PASSWORD),
            "is_active": True,
            "is_superuser": is_superuser,
            "user_type": "user",
        },
    )
    assert created.get("success"), created
    user_id = created["data"]["id"]
    login = await client.post("/api/auth/token", data={"username": username, "password": PASSWORD})
    assert login.status_code == status.HTTP_200_OK, login.text
    return {
        "id": user_id,
        "username": username,
        "headers": {"Authorization": f"Bearer {login.json()['access_token']}"},
    }


async def _age_seconds(table: str, row_id: str, column: str) -> float:
    """数据库内计算列值与 NOW() 的秒差（避免 Python 侧时区换算）"""
    row = await db_manager.db._fetchrow(
        f"SELECT EXTRACT(EPOCH FROM (NOW() - {column})) AS age FROM public.{table} WHERE id = $1",
        row_id,
    )
    assert row is not None, (table, row_id)
    return abs(float(row["age"]))


class _QueryCounter:
    """统计适配器 SELECT 调用次数（_fetch/_fetchrow），用于断言无 N+1"""

    def __init__(self):
        self.count = 0
        self.calls = []

    async def __aenter__(self):
        db = db_manager.db
        self._orig_fetch = db._fetch
        self._orig_fetchrow = db._fetchrow
        counter = self

        async def counted_fetch(query, *args, **kwargs):
            counter.count += 1
            counter.calls.append((query, args))
            return await counter._orig_fetch(query, *args, **kwargs)

        async def counted_fetchrow(query, *args, **kwargs):
            counter.count += 1
            counter.calls.append((query, args))
            return await counter._orig_fetchrow(query, *args, **kwargs)

        db._fetch = counted_fetch
        db._fetchrow = counted_fetchrow
        return self

    async def __aexit__(self, exc_type, exc, tb):
        db = db_manager.db
        db._fetch = self._orig_fetch
        db._fetchrow = self._orig_fetchrow


@pytest.mark.asyncio
async def test_search_anonymous_comment_returns_200(client: AsyncClient):
    user = await _create_account(client, prefix="be_anon_search")
    try:
        post = await client.post(
            "/api/posts/",
            json={"title": _name("anon_search_post"), "content": "x", "status": "published"},
            headers=user["headers"],
        )
        assert post.status_code == status.HTTP_201_CREATED, post.text
        post_id = post.json()["id"]
        word = f"zqy{uuid.uuid4().hex[:10]}"
        async with _client_with_ip(_unique_ip()) as anon_client:
            created = await anon_client.post(
                "/api/comments",
                json={"post_id": post_id, "content": f"匿名评论 {word}", "author_name": "匿名访客"},
            )
        assert created.status_code == status.HTTP_201_CREATED, created.text

        r = await client.get("/api/search/", params={"q": word, "type": "comments"})
        assert r.status_code == status.HTTP_200_OK, r.text
        comments = r.json()["comments"]
        assert any(word in c["content"] for c in comments)
        item = next(c for c in comments if word in c["content"])
        assert item["author_id"] is None
        assert item["author_name"] == "匿名访客"

        r_all = await client.get("/api/search/", params={"q": word, "type": "all"})
        assert r_all.status_code == status.HTTP_200_OK, r_all.text
        assert any(word in c["content"] for c in r_all.json()["comments"])
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_tag_filter_pagination_total_and_count(client: AsyncClient):
    author = await _create_account(client, prefix="be_tag")
    admin = await _create_account(client, is_superuser=True, prefix="be_tag_admin")
    tag = _name("be_tag")
    created_tag = await client.post("/api/tags/", json={"name": tag}, headers=author["headers"])
    assert created_tag.status_code == status.HTTP_201_CREATED, created_tag.text
    tag_id = created_tag.json()["id"]
    try:
        for i in range(3):
            r = await client.post(
                "/api/posts/",
                json={"title": _name(f"tagged_{i}"), "content": "x", "status": "published", "tags": [tag]},
                headers=author["headers"],
            )
            assert r.status_code == status.HTTP_201_CREATED, r.text
        for i in range(2):
            r = await client.post(
                "/api/posts/",
                json={"title": _name(f"untagged_{i}"), "content": "x", "status": "published"},
                headers=author["headers"],
            )
            assert r.status_code == status.HTTP_201_CREATED, r.text
        draft = await client.post(
            "/api/posts/",
            json={"title": _name("tagged_draft"), "content": "x", "status": "draft", "tags": [tag]},
            headers=author["headers"],
        )
        assert draft.status_code == status.HTTP_201_CREATED, draft.text

        pages = []
        for skip in (0, 2, 4):
            r = await client.get("/api/posts/", params={"tag": tag, "limit": 2, "skip": skip})
            assert r.status_code == status.HTTP_200_OK, r.text
            body = r.json()
            pages.append((len(body["items"]), body["total"]))
            assert all(tag in item["tags"] for item in body["items"])
        assert pages == [(2, 3), (1, 3), (0, 3)]

        cnt = await client.get("/api/posts/count", params={"tag": tag})
        assert cnt.status_code == status.HTTP_200_OK, cnt.text
        assert cnt.json()["count"] == 3

        # 与其他筛选/排序组合：author_id 命中 3，他人 0；不存在的标签 0；标签路径同样支持排序
        by_author = await client.get("/api/posts/", params={"tag": tag, "author_id": author["id"], "limit": 10})
        assert by_author.status_code == status.HTTP_200_OK and by_author.json()["total"] == 3
        other_author = await client.get("/api/posts/", params={"tag": tag, "author_id": admin["id"], "limit": 10})
        assert other_author.status_code == status.HTTP_200_OK and other_author.json()["total"] == 0
        missing_tag = await client.get("/api/posts/", params={"tag": _name("no_such_tag"), "limit": 10})
        assert missing_tag.status_code == status.HTTP_200_OK and missing_tag.json()["total"] == 0
        missing_count = await client.get("/api/posts/count", params={"tag": _name("no_such_tag")})
        assert missing_count.status_code == status.HTTP_200_OK and missing_count.json()["count"] == 0
        sorted_tag = await client.get(
            "/api/posts/", params={"tag": tag, "sort_by": "created_at", "sort_desc": False, "limit": 10}
        )
        assert sorted_tag.status_code == status.HTTP_200_OK and len(sorted_tag.json()["items"]) == 3

        # 超管按状态筛选 + 标签：草稿 1 篇
        admin_drafts = await client.get(
            "/api/posts/",
            params={"tag": tag, "status": "draft", "limit": 10},
            headers=admin["headers"],
        )
        assert admin_drafts.status_code == status.HTTP_200_OK, admin_drafts.text
        assert admin_drafts.json()["total"] == 1
        admin_count = await client.get(
            "/api/posts/count",
            params={"tag": tag, "status": "draft"},
            headers=admin["headers"],
        )
        assert admin_count.status_code == status.HTTP_200_OK, admin_count.text
        assert admin_count.json()["count"] == 1
    finally:
        await db_manager.db.delete("users", author["id"])
        await db_manager.db.delete("users", admin["id"])
        await db_manager.db.delete("tags", tag_id)


@pytest.mark.asyncio
async def test_db_writes_use_aware_utc(client: AsyncClient):
    user = await _create_account(client, prefix="be_tz")
    admin = await _create_account(client, is_superuser=True, prefix="be_tz_admin")
    tag_id = group_id = link_id = None
    try:
        # users.updated_at（适配器 update 自动写入）
        upd = await client.put("/api/users/me", json={"display_name": "时区测试"}, headers=user["headers"])
        assert upd.status_code == status.HTTP_200_OK, upd.text
        assert await _age_seconds("users", user["id"], "updated_at") < 120

        # tags.created_at
        tag = await client.post("/api/tags/", json={"name": _name("tz_tag")}, headers=user["headers"])
        assert tag.status_code == status.HTTP_201_CREATED, tag.text
        tag_id = tag.json()["id"]
        assert await _age_seconds("tags", tag_id, "created_at") < 120

        # groups.created_at / updated_at
        grp = await client.post("/api/groups/", json={"name": _name("tz_group")}, headers=user["headers"])
        assert grp.status_code == status.HTTP_201_CREATED, grp.text
        group_id = grp.json()["id"]
        assert await _age_seconds("groups", group_id, "created_at") < 120
        assert await _age_seconds("groups", group_id, "updated_at") < 120
        gupd = await client.put(
            f"/api/groups/{group_id}", json={"name": _name("tz_group2")}, headers=user["headers"]
        )
        assert gupd.status_code == status.HTTP_200_OK, gupd.text
        assert await _age_seconds("groups", group_id, "updated_at") < 120

        # external_links.created_at / updated_at（超管）
        link = await client.post(
            "/api/links/", json={"name": _name("tz_link"), "url": "/x"}, headers=admin["headers"]
        )
        assert link.status_code == status.HTTP_201_CREATED, link.text
        link_id = link.json()["id"]
        assert await _age_seconds("external_links", link_id, "created_at") < 120
        assert await _age_seconds("external_links", link_id, "updated_at") < 120
        lupd = await client.put(
            f"/api/links/{link_id}",
            json={"name": _name("tz_link2"), "url": "/y"},
            headers=admin["headers"],
        )
        assert lupd.status_code == status.HTTP_200_OK, lupd.text
        assert await _age_seconds("external_links", link_id, "updated_at") < 120

        # posts.created_at / updated_at / published_at
        post = await client.post(
            "/api/posts/",
            json={"title": _name("tz_post"), "content": "x", "status": "draft"},
            headers=user["headers"],
        )
        assert post.status_code == status.HTTP_201_CREATED, post.text
        post_id = post.json()["id"]
        assert await _age_seconds("posts", post_id, "created_at") < 120
        assert await _age_seconds("posts", post_id, "updated_at") < 120
        pupd = await client.put(f"/api/posts/{post_id}", json={"content": "updated"}, headers=user["headers"])
        assert pupd.status_code == status.HTTP_200_OK, pupd.text
        assert await _age_seconds("posts", post_id, "updated_at") < 120
        pub = await client.post(f"/api/posts/{post_id}/publish", headers=user["headers"])
        assert pub.status_code == status.HTTP_200_OK, pub.text
        assert await _age_seconds("posts", post_id, "published_at") < 120
        assert await _age_seconds("posts", post_id, "updated_at") < 120

        # likes.created_at + 点赞限流滚动 24h 窗口
        ip_recent = _unique_ip()
        async with _client_with_ip(ip_recent) as anon_client:
            liked = await anon_client.post(f"/api/likes/{post_id}")
        assert liked.status_code == status.HTTP_201_CREATED, liked.text
        like_row = await db_manager.db._fetchrow(
            "SELECT id FROM public.likes WHERE post_id = $1 ORDER BY created_at DESC LIMIT 1", post_id
        )
        assert await _age_seconds("likes", str(like_row["id"]), "created_at") < 120
        ip_old = _unique_ip()
        await db_manager.db._execute(
            """
            INSERT INTO public.likes (post_id, anonymous_token, like_type, ip_address, created_at)
            VALUES ($1, $2, 'anonymous', $3::inet, NOW() - INTERVAL '25 hours')
            """,
            post_id,
            f"token-{uuid.uuid4().hex}",
            ip_old,
        )
        assert (await db_manager.db.check_ip_like_limit(ip_old, 1)).get("allowed") is True
        assert (await db_manager.db.check_ip_like_limit(ip_recent, 1)).get("allowed") is False

        # comments.created_at / updated_at（创建、修改、软删）
        logged = await client.post(
            "/api/comments", headers=user["headers"], json={"post_id": post_id, "content": "tz logged"}
        )
        assert logged.status_code == status.HTTP_201_CREATED, logged.text
        comment_id = logged.json()["id"]
        assert await _age_seconds("comments", comment_id, "created_at") < 120
        cup = await client.put(
            f"/api/comments/{comment_id}", json={"content": "tz logged updated"}, headers=user["headers"]
        )
        assert cup.status_code == status.HTTP_200_OK, cup.text
        assert await _age_seconds("comments", comment_id, "updated_at") < 120
        cdel = await client.delete(f"/api/comments/{comment_id}", headers=user["headers"])
        assert cdel.status_code == status.HTTP_200_OK, cdel.text
        assert await _age_seconds("comments", comment_id, "updated_at") < 120
    finally:
        await db_manager.db.delete("users", user["id"])
        await db_manager.db.delete("users", admin["id"])
        if tag_id:
            await db_manager.db.delete("tags", tag_id)
        if group_id:
            await db_manager.db.delete("groups", group_id)
        if link_id:
            await db_manager.db.delete("external_links", link_id)


@pytest.mark.asyncio
async def test_unpublished_post_comments_hidden_and_restored(client: AsyncClient):
    author = await _create_account(client, prefix="be_vis_author")
    other = await _create_account(client, prefix="be_vis_other")
    admin = await _create_account(client, is_superuser=True, prefix="be_vis_admin")
    try:
        post = await client.post(
            "/api/posts/",
            json={"title": _name("vis_post"), "content": "x", "status": "published"},
            headers=author["headers"],
        )
        assert post.status_code == status.HTTP_201_CREATED, post.text
        post_id = post.json()["id"]
        word = f"zqvis{uuid.uuid4().hex[:8]}"
        async with _client_with_ip(_unique_ip()) as anon_client:
            anon = await anon_client.post(
                "/api/comments",
                json={"post_id": post_id, "content": f"匿名 {word}", "author_name": "匿名访客"},
            )
        assert anon.status_code == status.HTTP_201_CREATED, anon.text
        anon_id = anon.json()["id"]
        logged = await client.post(
            "/api/comments", headers=other["headers"], json={"post_id": post_id, "content": "登录评论"}
        )
        assert logged.status_code == status.HTTP_201_CREATED, logged.text
        logged_id = logged.json()["id"]

        # 已发布：公开可读、可搜
        assert (await client.get("/api/comments/", params={"post_id": post_id})).status_code == 200
        search_before = await client.get("/api/search/", params={"q": word, "type": "comments"})
        assert search_before.status_code == 200 and search_before.json()["comments"]

        # 下架：匿名/他人列表、详情、搜索都不可见
        unpub = await client.post(f"/api/posts/{post_id}/unpublish", headers=author["headers"])
        assert unpub.status_code == status.HTTP_200_OK, unpub.text
        for headers in (None, other["headers"]):
            assert (await client.get("/api/comments/", params={"post_id": post_id}, headers=headers)).status_code == 404
            assert (await client.get(f"/api/comments/post/{post_id}", headers=headers)).status_code == 404
            assert (await client.get(f"/api/comments/{anon_id}", headers=headers)).status_code == 404
            assert (await client.get(f"/api/comments/{logged_id}", headers=headers)).status_code == 404
            sr = await client.get("/api/search/", params={"q": word, "type": "comments"}, headers=headers)
            assert sr.status_code == 200 and sr.json()["comments"] == []

        # 作者本人与业务库超管可读
        for ok_headers in (author["headers"], admin["headers"]):
            assert (await client.get("/api/comments/", params={"post_id": post_id}, headers=ok_headers)).status_code == 200
            detail = await client.get(f"/api/comments/{anon_id}", headers=ok_headers)
            assert detail.status_code == 200, detail.text
            assert detail.json()["id"] == anon_id

        # 用户评论列表：匿名/他人只见已发布文章下的评论；本人/超管可见未发布下的评论
        anon_list = await client.get(f"/api/comments/user/{other['id']}")
        assert anon_list.status_code == 200 and anon_list.json() == []
        own_list = await client.get(f"/api/comments/user/{other['id']}", headers=other["headers"])
        assert own_list.status_code == 200 and len(own_list.json()) == 1
        admin_list = await client.get(f"/api/comments/user/{other['id']}", headers=admin["headers"])
        assert admin_list.status_code == 200 and len(admin_list.json()) == 1
        author_view = await client.get(f"/api/comments/user/{other['id']}", headers=author["headers"])
        assert author_view.status_code == 200 and author_view.json() == []

        # 重新发布：恢复公开可读可搜
        repub = await client.post(f"/api/posts/{post_id}/publish", headers=author["headers"])
        assert repub.status_code == status.HTTP_200_OK, repub.text
        assert (await client.get("/api/comments/", params={"post_id": post_id})).status_code == 200
        assert (await client.get(f"/api/comments/{anon_id}")).status_code == 200
        search_after = await client.get("/api/search/", params={"q": word, "type": "comments"})
        assert search_after.status_code == 200 and len(search_after.json()["comments"]) == 1

        # 归档状态同样隐藏；非法状态写入 422
        arch = await client.put(f"/api/posts/{post_id}", json={"status": "archived"}, headers=author["headers"])
        assert arch.status_code == status.HTTP_200_OK, arch.text
        assert (await client.get("/api/comments/", params={"post_id": post_id})).status_code == 404
        assert (await client.get("/api/search/", params={"q": word, "type": "comments"})).json()["comments"] == []
        bad_status = await client.put(f"/api/posts/{post_id}", json={"status": "probe"}, headers=author["headers"])
        assert bad_status.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, bad_status.text
    finally:
        await db_manager.db.delete("users", author["id"])
        await db_manager.db.delete("users", other["id"])
        await db_manager.db.delete("users", admin["id"])


@pytest.mark.asyncio
async def test_posts_search_likes_batch_queries_and_shape(client: AsyncClient):
    author = await _create_account(client, prefix="be_n1")
    tag_name = _name("n1tag")
    group_name = _name("n1group")
    tag = await client.post("/api/tags/", json={"name": tag_name}, headers=author["headers"])
    assert tag.status_code == status.HTTP_201_CREATED, tag.text
    tag_id = tag.json()["id"]
    grp = await client.post("/api/groups/", json={"name": group_name}, headers=author["headers"])
    assert grp.status_code == status.HTTP_201_CREATED, grp.text
    group_id = grp.json()["id"]
    try:
        token = f"n1qz{uuid.uuid4().hex[:8]}"
        post_ids = []
        for i in range(5):
            r = await client.post(
                "/api/posts/",
                json={
                    "title": f"{token} 文章 {i}",
                    "content": "正文" * 10,
                    "status": "published",
                    "tags": [tag_name],
                    "group_id": group_id,
                },
                headers=author["headers"],
            )
            assert r.status_code == status.HTTP_201_CREATED, r.text
            post_ids.append(r.json()["id"])
            if i == 0:
                lk = await client.post(f"/api/likes/{post_ids[-1]}", headers=author["headers"])
                assert lk.status_code == status.HTTP_201_CREATED, lk.text

        # 预热 information_schema 列缓存后统计查询数
        await client.get("/api/posts/", params={"limit": 1})
        async with _QueryCounter() as qc:
            r = await client.get("/api/posts/", params={"limit": 5})
        assert r.status_code == status.HTTP_200_OK, r.text
        assert qc.count <= 7, qc.count
        items = r.json()["items"]
        # 模板库自带已发布文章；按 updated_at 倒序，最新创建的 5 篇应在首页
        assert len(items) == 5 and r.json()["total"] >= 5
        assert all(it["title"].startswith(token) for it in items)
        first = next(it for it in items if it["id"] == post_ids[0])
        assert first["author_name"] == author["username"]
        assert first["author_username"] == author["username"]
        assert first["tags"] == [tag_name]
        assert first["group_name"] == group_name
        assert first["like_count"] == 1
        assert first["status"] == "published"

        # 搜索文章批量补全
        await client.get("/api/search/", params={"q": token, "type": "posts"})
        async with _QueryCounter() as qc:
            r = await client.get("/api/search/", params={"q": token, "type": "posts"})
        assert r.status_code == status.HTTP_200_OK, r.text
        assert qc.count <= 7, qc.count
        posts = r.json()["posts"]
        assert len(posts) == 5
        sfirst = next(p for p in posts if p["id"] == post_ids[0])
        assert sfirst["author_name"] == author["username"]
        assert sfirst["tags"] == [tag_name]
        assert sfirst["group_name"] == group_name
        assert sfirst["like_count"] == 1

        # 我的点赞列表批量取文章缓存点赞数
        await client.get("/api/likes/user/me", headers=author["headers"])
        async with _QueryCounter() as qc:
            r = await client.get("/api/likes/user/me", headers=author["headers"])
        assert r.status_code == status.HTTP_200_OK, r.text
        assert qc.count <= 4, qc.count
        mine = [x for x in r.json() if x["post_id"] == post_ids[0]]
        assert mine and mine[0]["like_count"] == 1 and mine[0]["is_liked"] is True

        # 点赞者列表批量取用户
        await client.get(f"/api/likes/post/{post_ids[0]}/users")
        async with _QueryCounter() as qc:
            r = await client.get(f"/api/likes/post/{post_ids[0]}/users")
        assert r.status_code == status.HTTP_200_OK, r.text
        assert qc.count <= 4, qc.count
        assert any(u["id"] == author["id"] and u["username"] == author["username"] for u in r.json())
    finally:
        await db_manager.db.delete("users", author["id"])
        await db_manager.db.delete("groups", group_id)
        await db_manager.db.delete("tags", tag_id)


@pytest.mark.asyncio
async def test_comments_over_100_pagination_and_tree(client: AsyncClient):
    author = await _create_account(client, prefix="be_cmt")
    try:
        post = await client.post(
            "/api/posts/",
            json={"title": _name("cmt_post"), "content": "x", "status": "published"},
            headers=author["headers"],
        )
        assert post.status_code == status.HTTP_201_CREATED, post.text
        post_id = post.json()["id"]

        # 先建 3 层嵌套回复（根 -> 回复 -> 回复的回复）
        root = await client.post(
            "/api/comments", headers=author["headers"], json={"post_id": post_id, "content": "root"}
        )
        assert root.status_code == status.HTTP_201_CREATED, root.text
        root_id = root.json()["id"]
        r1 = await client.post(
            "/api/comments",
            headers=author["headers"],
            json={"post_id": post_id, "content": "r1", "parent_id": root_id},
        )
        assert r1.status_code == status.HTTP_201_CREATED, r1.text
        r1_id = r1.json()["id"]
        r2 = await client.post(
            "/api/comments",
            headers=author["headers"],
            json={"post_id": post_id, "content": "r2", "parent_id": r1_id},
        )
        assert r2.status_code == status.HTTP_201_CREATED, r2.text
        r2_id = r2.json()["id"]

        # 直接写入 105 条顶层评论（created_at 晚于 root，便于分页断言）
        await db_manager.db._execute(
            """
            INSERT INTO public.comments (id, post_id, author_id, content, is_deleted, created_at, updated_at)
            SELECT gen_random_uuid(), $1, $2, 'bulk-' || g, false,
                   NOW() + (g || ' seconds')::interval, NOW() + (g || ' seconds')::interval
            FROM generate_series(1, 105) g
            """,
            post_id,
            author["id"],
        )

        # 顶层总数 106；第 6 页仍有 5 条（不再被 find 默认 limit=100 截断）
        await client.get("/api/comments/", params={"post_id": post_id, "page": 1, "page_size": 5})
        async with _QueryCounter() as qc:
            page6 = await client.get("/api/comments/", params={"post_id": post_id, "page": 6, "page_size": 20})
        assert page6.status_code == status.HTTP_200_OK, page6.text
        body6 = page6.json()
        assert body6["total"] == 106
        # 106 条顶层：第 6 页（offset=100, limit=20）应为 6 条，而不是被截断为 0/5
        assert len(body6["comments"]) == 6
        assert all(c["content"].startswith("bulk-") for c in body6["comments"])
        assert qc.count <= 5, qc.count

        # 第 1 页包含 root 与完整 3 层回复树、计数正确
        page1 = await client.get("/api/comments/", params={"post_id": post_id, "page": 1, "page_size": 20})
        assert page1.status_code == status.HTTP_200_OK, page1.text
        b1 = page1.json()
        assert b1["total"] == 106
        root_c = next(c for c in b1["comments"] if c["id"] == root_id)
        assert root_c["reply_count"] == 1 and root_c["total_reply_count"] == 2
        assert len(root_c["replies"]) == 1 and root_c["replies"][0]["id"] == r1_id
        assert root_c["replies"][0]["reply_count"] == 1
        assert len(root_c["replies"][0]["replies"]) == 1
        assert root_c["replies"][0]["replies"][0]["id"] == r2_id

        # 详情：回复树与计数正确，且查询数不随全文章评论数增长
        await client.get(f"/api/comments/{root_id}")
        async with _QueryCounter() as qc:
            detail = await client.get(f"/api/comments/{root_id}")
        assert detail.status_code == status.HTTP_200_OK, detail.text
        d = detail.json()
        assert d["reply_count"] == 1 and d["total_reply_count"] == 2
        assert len(d["replies"]) == 1 and d["replies"][0]["id"] == r1_id
        assert len(d["replies"][0]["replies"]) == 1
        assert d["replies"][0]["replies"][0]["id"] == r2_id
        assert qc.count <= 5, qc.count

        # 用户评论列表：批量作者 + 批量回复数
        await client.get(f"/api/comments/user/{author['id']}")
        async with _QueryCounter() as qc:
            uc = await client.get(f"/api/comments/user/{author['id']}", params={"page_size": 100})
        assert uc.status_code == status.HTTP_200_OK, uc.text
        assert len(uc.json()) == 100
        assert qc.count <= 4, qc.count
    finally:
        await db_manager.db.delete("users", author["id"])


@pytest.mark.asyncio
async def test_slug_uniqueness_uses_point_lookup(client: AsyncClient):
    user = await _create_account(client, prefix="be_slug")
    try:
        title = _name("slug_title")
        await client.get("/api/posts/", params={"limit": 1})  # 预热列缓存
        async with _QueryCounter() as qc:
            p1 = await client.post(
                "/api/posts/",
                json={"title": title, "content": "x", "status": "draft"},
                headers=user["headers"],
            )
        assert p1.status_code == status.HTTP_201_CREATED, p1.text
        assert qc.count <= 9, qc.count
        for query, args in qc.calls:
            assert 10000 not in args, f"仍出现全量 10000 查询: {query} {args}"
            assert not ("SELECT * FROM public.posts" in query and "LIMIT" in query), query
        slug1 = p1.json()["slug"]

        # 同名标题自动生成唯一后缀
        p2 = await client.post(
            "/api/posts/",
            json={"title": title, "content": "x", "status": "draft"},
            headers=user["headers"],
        )
        assert p2.status_code == status.HTTP_201_CREATED, p2.text
        slug2 = p2.json()["slug"]
        assert slug1 != slug2 and slug2 == f"{slug1}-1"

        # 显式重复 slug 维持 400 语义
        dup = await client.post(
            "/api/posts/",
            json={"title": _name("dup"), "content": "x", "status": "draft", "slug": slug1},
            headers=user["headers"],
        )
        assert dup.status_code == status.HTTP_400_BAD_REQUEST, dup.text
        assert "已存在" in dup.json()["detail"]

        # 更新为他人 slug -> 400
        bad_update = await client.put(
            f"/api/posts/{p2.json()['id']}", json={"slug": slug1}, headers=user["headers"]
        )
        assert bad_update.status_code == status.HTTP_400_BAD_REQUEST, bad_update.text

        # 改标题自动重生成避开他人 slug
        auto_update = await client.put(
            f"/api/posts/{p2.json()['id']}", json={"title": title}, headers=user["headers"]
        )
        assert auto_update.status_code == status.HTTP_200_OK, auto_update.text
        assert auto_update.json()["slug"] != slug1
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_pagination_bounds_and_status_validation(client: AsyncClient):
    user = await _create_account(client, prefix="be_bound")
    admin = await _create_account(client, is_superuser=True, prefix="be_bound_admin")
    try:
        for path in ("/api/tags/", "/api/groups/", "/api/links/"):
            assert (await client.get(path, params={"skip": -1})).status_code == 422, path
            assert (await client.get(path, params={"limit": 0})).status_code == 422, path
            assert (await client.get(path, params={"limit": 1000})).status_code == 422, path
            assert (await client.get(path, params={"limit": 200})).status_code == 200, path

        assert (await client.get("/api/posts/", params={"skip": -1})).status_code == 422
        assert (await client.get("/api/posts/", params={"limit": 0})).status_code == 422
        assert (await client.get("/api/comments/", params={"post_id": "some-post", "page": 0})).status_code == 422
        assert (await client.get("/api/comments/", params={"post_id": "some-post", "page_size": 200})).status_code == 422
        assert (await client.get("/api/likes/user/me", params={"page": 0}, headers=user["headers"])).status_code == 422
        assert (await client.get("/api/likes/user/me", params={"page_size": 200}, headers=user["headers"])).status_code == 422

        # 写入状态枚举校验
        bad_create = await client.post(
            "/api/posts/",
            json={"title": _name("badst"), "content": "x", "status": "weird"},
            headers=user["headers"],
        )
        assert bad_create.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, bad_create.text
        ok_create = await client.post(
            "/api/posts/",
            json={"title": _name("okst"), "content": "x", "status": "archived"},
            headers=user["headers"],
        )
        assert ok_create.status_code == status.HTTP_201_CREATED, ok_create.text
        post_id = ok_create.json()["id"]
        bad_update = await client.put(
            f"/api/posts/{post_id}", json={"status": "weird"}, headers=user["headers"]
        )
        assert bad_update.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, bad_update.text

        # 普通用户 status 筛选被忽略（强制 published，保持既有语义）
        assert (await client.get("/api/posts/", params={"status": "weird", "limit": 1})).status_code == 200
        assert (await client.get("/api/posts/count", params={"status": "weird"})).status_code == 200

        # 超管筛选非法状态拒绝；合法值/空值可用
        assert (await client.get("/api/posts/", params={"status": "weird"}, headers=admin["headers"])).status_code == 422
        assert (await client.get("/api/posts/count", params={"status": "weird"}, headers=admin["headers"])).status_code == 422
        assert (await client.get("/api/posts/", params={"status": "archived", "limit": 10}, headers=admin["headers"])).status_code == 200
        assert (await client.get("/api/posts/", params={"status": "", "limit": 10}, headers=admin["headers"])).status_code == 200
        assert (await client.get("/api/posts/count", params={"status": "archived"}, headers=admin["headers"])).status_code == 200

        # 我的文章状态筛选非法值拒绝
        assert (await client.get("/api/posts/my", params={"status": "weird"}, headers=user["headers"])).status_code == 422
        assert (await client.get("/api/posts/my", params={"status": "archived"}, headers=user["headers"])).status_code == 200
    finally:
        await db_manager.db.delete("users", user["id"])
        await db_manager.db.delete("users", admin["id"])


@pytest.mark.asyncio
async def test_indexes_idempotent_and_find_contract(client: AsyncClient):
    db = db_manager.db
    expected_indexes = {
        "idx_posts_status", "idx_posts_group_id", "idx_posts_author_id",
        "idx_posts_created_at", "idx_posts_updated_at", "idx_posts_published_at",
        "idx_post_tags_tag_id", "idx_comments_post_id", "idx_comments_parent_id",
        "idx_comments_author_id", "idx_comments_ip_created",
        "idx_likes_post_id", "idx_likes_user_id", "idx_likes_post_user",
        "idx_likes_post_token", "idx_likes_ip_created", "idx_external_links_sort_order",
    }
    rows = await db._fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    names = {r["indexname"] for r in rows}
    assert expected_indexes <= names, expected_indexes - names
    # 幂等重复执行
    await db.init_schema()
    rows = await db._fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    assert expected_indexes <= {r["indexname"] for r in rows}
    # 旧库/缺索引场景：启动时 init_schema 会自动补建（先删一个索引再跑）
    await db._execute("DROP INDEX IF EXISTS public.idx_posts_status")
    await db.init_schema()
    rows = await db._fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    assert "idx_posts_status" in {r["indexname"] for r in rows}

    # filters 键校验（DDL/注入形态直接抛 ValueError）
    with pytest.raises(ValueError):
        await db.find("posts", filters={"status; drop table posts": "x"})
    with pytest.raises(ValueError):
        await db.find("posts", filters={"not_a_column": "x"})

    user = await _create_account(client, prefix="be_find")
    try:
        # 列投影
        proj = await db.find("users", filters={"id": user["id"]}, columns=["id", "username"])
        assert proj.get("success")
        assert proj["data"] and set(proj["data"][0].keys()) == {"id", "username"}
        with pytest.raises(ValueError):
            await db.find("users", filters={"id": user["id"]}, columns=["id", "bad col"])

        # 未指定 sort_by 时默认按 id 稳定排序（分页顺序可重复）
        r1 = await db.find("users", limit=5)
        r2 = await db.find("users", limit=5)
        ids1 = [row["id"] for row in r1["data"]]
        ids2 = [row["id"] for row in r2["data"]]
        assert ids1 == ids2 == sorted(ids1)
    finally:
        await db_manager.db.delete("users", user["id"])
