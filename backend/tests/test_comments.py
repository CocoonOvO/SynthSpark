"""
评论系统接口测试（ASGI + 独立业务库，自包含种子数据）

覆盖现行契约：
- 公开读取评论列表/详情/用户评论（不存在/非法资源 404）
- 创建评论/回复：登录用户忽略匿名字段；匿名需 author_name（缺失 422）+ IP 限流（429）
- 回复最多 3 层；更新/删除仅作者或超管（他人 403），删除为软删
- 分页参数边界 422 与真实分页读数
"""
import ipaddress
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from fastapi import status

from app.db_manager import db_manager
from app.main import app


def _unique_ip() -> str:
    h = uuid.uuid4().hex
    return f"2001:db8:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}"


def _client_with_ip(ip: str) -> AsyncClient:
    """按直连对端 IP 构造客户端（默认不信任 XFF，匿名限流按直连 IP 计）"""
    return AsyncClient(transport=ASGITransport(app=app, client=(ip, 4321)), base_url="http://test")


async def _create_comment(client: AsyncClient, post_id: str, headers=None, **overrides) -> dict:
    payload = {"post_id": post_id, "content": "测试评论内容", **overrides}
    response = await client.post("/api/comments", json=payload, headers=headers)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    return response.json()


# ========== 公开接口测试 ==========

@pytest.mark.asyncio
async def test_get_post_comments_public(client: AsyncClient, published_post, auth_headers):
    """公开获取文章评论列表：空列表 → 有评论后返回评论与 total；不存在文章 404"""
    post_id = published_post["id"]
    empty = await client.get(f"/api/comments/post/{post_id}")
    assert empty.status_code == status.HTTP_200_OK, empty.text
    assert empty.json() == {"total": 0, "comments": []}

    created = await _create_comment(client, post_id, auth_headers, content="公开列表评论")
    response = await client.get(f"/api/comments/post/{post_id}")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert data["total"] == 1
    assert [c["id"] for c in data["comments"]] == [created["id"]]

    missing = await client.get("/api/comments/post/some-post-id")
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text


@pytest.mark.asyncio
async def test_get_comment_detail_public(client: AsyncClient, published_post, auth_headers):
    """公开获取评论详情：真实评论 200 与字段完整；不存在/非法 ID 404"""
    created = await _create_comment(client, published_post["id"], auth_headers, content="详情评论")
    response = await client.get(f"/api/comments/{created['id']}")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert data["id"] == created["id"]
    assert data["post_id"] == published_post["id"]
    assert data["content"] == "详情评论"
    assert data["author"]["id"] != "anonymous"
    assert data["author"]["username"]

    missing = await client.get("/api/comments/some-comment-id")
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text


@pytest.mark.asyncio
async def test_get_user_comments_public(client: AsyncClient, published_post, auth_user):
    """公开获取用户评论列表：真实用户返回其评论；非法/不存在用户 404"""
    created = await _create_comment(client, published_post["id"], auth_user["headers"], content="用户评论")
    response = await client.get(f"/api/comments/user/{auth_user['id']}")
    assert response.status_code == status.HTTP_200_OK, response.text
    ids = [item["id"] for item in response.json()]
    assert created["id"] in ids

    assert (await client.get("/api/comments/user/some-user-id")).status_code == 404
    assert (await client.get(f"/api/comments/user/{uuid.uuid4()}")).status_code == 404


# ========== 认证 / 匿名创建 ==========

@pytest.mark.asyncio
async def test_create_comment_no_auth(client: AsyncClient, published_post):
    """匿名评论已放开：带 author_name 成功；缺名称 422；不存在文章 404"""
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        ok = await anon_client.post(
            "/api/comments",
            json={
                "post_id": published_post["id"],
                "content": "匿名评论",
                "author_name": "匿名访客",
            },
        )
        assert ok.status_code == status.HTTP_201_CREATED, ok.text
        body = ok.json()
        assert body["author"]["id"] == "anonymous"
        assert body["author"]["username"] == "匿名访客"

        no_name = await anon_client.post(
            "/api/comments",
            json={"post_id": published_post["id"], "content": "没有名称"},
        )
        assert no_name.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, no_name.text

        missing_post = await anon_client.post(
            "/api/comments",
            json={
                "post_id": str(uuid.uuid4()),
                "content": "不存在文章",
                "author_name": "匿名访客",
            },
        )
        assert missing_post.status_code == status.HTTP_404_NOT_FOUND, missing_post.text


@pytest.mark.asyncio
async def test_update_comment_no_auth(client: AsyncClient):
    """未认证更新评论 → 401"""
    response = await client.put(
        "/api/comments/some-comment-id",
        json={"content": "Updated comment content"},
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text


@pytest.mark.asyncio
async def test_delete_comment_no_auth(client: AsyncClient):
    """未认证删除评论 → 401"""
    response = await client.delete("/api/comments/some-comment-id")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text


# ========== 数据验证测试 ==========

@pytest.mark.asyncio
async def test_create_comment_empty_content(client: AsyncClient, published_post, auth_headers):
    """创建空内容评论 → 422"""
    response = await client.post(
        "/api/comments",
        json={"content": "", "post_id": published_post["id"]},
        headers=auth_headers,
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_create_comment_too_long_content(client: AsyncClient, published_post, auth_headers):
    """创建超长内容评论（>2000）→ 422"""
    response = await client.post(
        "/api/comments",
        json={"content": "a" * 2001, "post_id": published_post["id"]},
        headers=auth_headers,
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_create_comment_missing_post_id(client: AsyncClient, auth_headers):
    """创建评论缺少 post_id → 422"""
    response = await client.post(
        "/api/comments",
        json={"content": "Test comment content"},
        headers=auth_headers,
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_update_comment_empty_content(client: AsyncClient, auth_headers):
    """更新评论为空内容 → 422"""
    response = await client.put(
        "/api/comments/some-comment-id",
        json={"content": ""},
        headers=auth_headers,
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


# ========== 分页参数测试 ==========

@pytest.mark.asyncio
async def test_get_post_comments_pagination(client: AsyncClient, published_post, auth_headers):
    """文章评论分页：真实分页读数 + 非法分页参数 422"""
    post_id = published_post["id"]
    for i in range(3):
        await _create_comment(client, post_id, auth_headers, content=f"分页评论 {i}")

    page1 = await client.get(f"/api/comments/post/{post_id}", params={"page": 1, "page_size": 2})
    assert page1.status_code == status.HTTP_200_OK, page1.text
    assert page1.json()["total"] == 3
    assert len(page1.json()["comments"]) == 2

    page2 = await client.get(f"/api/comments/post/{post_id}", params={"page": 2, "page_size": 2})
    assert page2.status_code == status.HTTP_200_OK, page2.text
    assert page2.json()["total"] == 3
    assert len(page2.json()["comments"]) == 1

    beyond = await client.get(f"/api/comments/post/{post_id}", params={"page": 99999})
    assert beyond.status_code == status.HTTP_200_OK, beyond.text
    assert beyond.json()["total"] == 3
    assert beyond.json()["comments"] == []

    assert (
        await client.get(f"/api/comments/post/{post_id}", params={"page": 0})
    ).status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert (
        await client.get(f"/api/comments/post/{post_id}", params={"page_size": 200})
    ).status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_get_user_comments_pagination(client: AsyncClient, published_post, auth_user):
    """用户评论分页：真实分页读数 + 非法用户 404 + 非法页码 422"""
    for i in range(3):
        await _create_comment(
            client, published_post["id"], auth_user["headers"], content=f"用户分页评论 {i}"
        )
    user_url = f"/api/comments/user/{auth_user['id']}"

    page1 = await client.get(user_url, params={"page": 1, "page_size": 2})
    assert page1.status_code == status.HTTP_200_OK, page1.text
    assert len(page1.json()) == 2

    page2 = await client.get(user_url, params={"page": 2, "page_size": 2})
    assert page2.status_code == status.HTTP_200_OK, page2.text
    assert len(page2.json()) == 1

    assert (await client.get("/api/comments/user/some-user-id")).status_code == 404
    assert (
        await client.get(user_url, params={"page": 0})
    ).status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


# ========== 嵌套回复测试 ==========

@pytest.mark.asyncio
async def test_create_reply_no_auth(client: AsyncClient, published_post):
    """匿名回复：不存在父评论 404；缺 author_name 422"""
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        missing_parent = await anon_client.post(
            "/api/comments",
            json={
                "post_id": published_post["id"],
                "content": "回复不存在父评论",
                "parent_id": str(uuid.uuid4()),
                "author_name": "匿名回复者",
            },
        )
        assert missing_parent.status_code == status.HTTP_404_NOT_FOUND, missing_parent.text
        assert "父评论不存在" in missing_parent.json()["detail"]

        missing_name = await anon_client.post(
            "/api/comments",
            json={"post_id": published_post["id"], "content": "匿名回复缺名称"},
        )
        assert missing_name.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, missing_name.text


@pytest.mark.asyncio
async def test_create_reply_with_parent_id(client: AsyncClient, published_post, auth_headers):
    """回复：最多 3 层嵌套，第 4 层被 400 拒绝；跨文章父评论 400"""
    post_id = published_post["id"]
    root = await _create_comment(client, post_id, auth_headers, content="根评论")
    reply1 = await _create_comment(
        client, post_id, auth_headers, content="二级回复", parent_id=root["id"]
    )
    reply2 = await _create_comment(
        client, post_id, auth_headers, content="三级回复", parent_id=reply1["id"]
    )
    assert reply1["parent_id"] == root["id"]
    assert reply2["parent_id"] == reply1["id"]

    too_deep = await client.post(
        "/api/comments",
        json={
            "post_id": post_id,
            "content": "四级回复",
            "parent_id": reply2["id"],
        },
        headers=auth_headers,
    )
    assert too_deep.status_code == status.HTTP_400_BAD_REQUEST, too_deep.text
    assert "嵌套层数超过限制" in too_deep.json()["detail"]

    other_post = await db_manager.db.insert(
        "posts",
        {
            "title": f"另一篇文章 {uuid.uuid4().hex[:8]}",
            "slug": f"reply-other-{uuid.uuid4().hex[:10]}",
            "content": "x",
            "status": "published",
            "author_id": published_post["author_id"],
        },
    )
    assert other_post.get("success"), other_post
    cross = await client.post(
        "/api/comments",
        json={
            "post_id": other_post["data"]["id"],
            "content": "跨文章回复",
            "parent_id": root["id"],
        },
        headers=auth_headers,
    )
    assert cross.status_code == status.HTTP_400_BAD_REQUEST, cross.text
    assert "同一篇文章" in cross.json()["detail"]


# ========== 响应格式测试 ==========

@pytest.mark.asyncio
async def test_get_post_comments_response_format(client: AsyncClient, published_post, auth_headers):
    """评论列表响应格式：total/comments + 评论字段完整 + 回复树包含嵌套回复"""
    post_id = published_post["id"]
    root = await _create_comment(client, post_id, auth_headers, content="树根评论")
    await _create_comment(client, post_id, auth_headers, content="树回复", parent_id=root["id"])

    response = await client.get(f"/api/comments/post/{post_id}")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert "total" in data and "comments" in data
    assert data["total"] == 1
    assert isinstance(data["comments"], list)
    comment = data["comments"][0]
    for field in ("id", "post_id", "author", "content", "created_at", "replies", "reply_count", "is_deleted"):
        assert field in comment, f"评论缺少字段 {field}"
    assert comment["id"] == root["id"]
    assert comment["reply_count"] == 1
    assert len(comment["replies"]) == 1
    assert comment["replies"][0]["parent_id"] == root["id"]


@pytest.mark.asyncio
async def test_get_comment_detail_response_format(client: AsyncClient, published_post, auth_headers):
    """评论详情响应格式：字段完整、回复列表与 parent_id 正确"""
    post_id = published_post["id"]
    root = await _create_comment(client, post_id, auth_headers, content="详情根评论")
    reply = await _create_comment(
        client, post_id, auth_headers, content="详情回复", parent_id=root["id"]
    )

    response = await client.get(f"/api/comments/{root['id']}")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    for field in ("id", "post_id", "author", "content", "created_at", "updated_at", "replies"):
        assert field in data, f"评论详情缺少字段 {field}"
    assert data["content"] == "详情根评论"
    assert [item["id"] for item in data["replies"]] == [reply["id"]]

    reply_detail = await client.get(f"/api/comments/{reply['id']}")
    assert reply_detail.status_code == status.HTTP_200_OK, reply_detail.text
    assert reply_detail.json()["parent_id"] == root["id"]
    assert reply_detail.json()["replies"] == []


# ========== 权限测试 ==========

@pytest.mark.asyncio
async def test_update_other_user_comment(
    client: AsyncClient, published_post, auth_headers, account_factory
):
    """更新他人评论 → 403；作者本人可更新"""
    other = await account_factory(prefix="comment_other")
    comment = await _create_comment(client, published_post["id"], auth_headers, content="原内容")

    forbidden = await client.put(
        f"/api/comments/{comment['id']}",
        json={"content": "越权修改"},
        headers=other["headers"],
    )
    assert forbidden.status_code == status.HTTP_403_FORBIDDEN, forbidden.text
    assert "只能更新自己的评论" in forbidden.json()["detail"]

    updated = await client.put(
        f"/api/comments/{comment['id']}",
        json={"content": "作者修改后的内容"},
        headers=auth_headers,
    )
    assert updated.status_code == status.HTTP_200_OK, updated.text
    assert updated.json()["content"] == "作者修改后的内容"

    missing = await client.put(
        f"/api/comments/{uuid.uuid4()}",
        json={"content": "不存在"},
        headers=auth_headers,
    )
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text


@pytest.mark.asyncio
async def test_delete_other_user_comment(
    client: AsyncClient, published_post, auth_headers, account_factory
):
    """删除他人评论 → 403；作者本人可软删，二次删除 400"""
    other = await account_factory(prefix="comment_del_other")
    comment = await _create_comment(client, published_post["id"], auth_headers, content="待删除评论")

    forbidden = await client.delete(f"/api/comments/{comment['id']}", headers=other["headers"])
    assert forbidden.status_code == status.HTTP_403_FORBIDDEN, forbidden.text
    assert "只能删除自己的评论" in forbidden.json()["detail"]

    deleted = await client.delete(f"/api/comments/{comment['id']}", headers=auth_headers)
    assert deleted.status_code == status.HTTP_200_OK, deleted.text
    assert deleted.json()["success"] is True

    # 软删落库；已删除且无回复的评论详情按现行契约返回 404
    row = await db_manager.db.get("comments", comment["id"])
    assert row.get("success") and row["data"]["is_deleted"] is True
    assert row["data"]["content"] == "[评论已删除]"
    detail = await client.get(f"/api/comments/{comment['id']}")
    assert detail.status_code == status.HTTP_404_NOT_FOUND, detail.text

    again = await client.delete(f"/api/comments/{comment['id']}", headers=auth_headers)
    assert again.status_code == status.HTTP_400_BAD_REQUEST, again.text


# ========== 匿名评论测试 ==========

@pytest.mark.asyncio
async def test_create_anonymous_comment_success(client: AsyncClient, published_post):
    """匿名评论成功：名称必填、邮箱可选、按 IP 落库（xss 转义/响应不暴露邮箱）"""
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        response = await anon_client.post(
            "/api/comments",
            json={
                "post_id": published_post["id"],
                "content": "匿名测试评论",
                "author_name": "路人甲",
                "author_email": "guest@example.com",
            },
        )
    assert response.status_code == status.HTTP_201_CREATED, response.text
    data = response.json()
    assert data["author"]["id"] == "anonymous"
    assert data["author"]["username"] == "路人甲"
    assert "author_email" not in data and "ip_address" not in data

    stored = await db_manager.db.get("comments", data["id"])
    assert stored.get("success"), stored
    assert stored["data"]["author_id"] is None
    assert stored["data"]["author_name"] == "路人甲"
    assert stored["data"]["author_email"] == "guest@example.com"
    assert ipaddress.ip_address(str(stored["data"]["ip_address"])) == ipaddress.ip_address(ip)


@pytest.mark.asyncio
async def test_create_anonymous_comment_without_name(client: AsyncClient, published_post):
    """匿名评论缺名称 → 422"""
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        response = await anon_client.post(
            "/api/comments",
            json={"post_id": published_post["id"], "content": "没有名称的评论"},
        )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text
    assert "匿名评论必须填写名称" in response.json()["detail"]


@pytest.mark.asyncio
async def test_create_anonymous_comment_invalid_email(client: AsyncClient, published_post):
    """匿名评论邮箱格式非法 → 422"""
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        response = await anon_client.post(
            "/api/comments",
            json={
                "post_id": published_post["id"],
                "content": "邮箱格式错误",
                "author_name": "路人乙",
                "author_email": "not-an-email",
            },
        )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_anonymous_comment_daily_limit(
    client: AsyncClient, published_post, monkeypatch
):
    """匿名评论每日上限：限额 2 时前两条成功，第三条触发 429"""
    monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_DAILY_LIMIT", 2)
    monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_MIN_INTERVAL", 0)
    post_id = published_post["id"]
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        for i in range(2):
            response = await anon_client.post(
                "/api/comments",
                json={
                    "post_id": post_id,
                    "content": f"限流测试评论{i}",
                    "author_name": "限流测试",
                },
            )
            assert response.status_code == status.HTTP_201_CREATED, response.text

        blocked = await anon_client.post(
            "/api/comments",
            json={
                "post_id": post_id,
                "content": "限流测试评论2",
                "author_name": "限流测试",
            },
        )
        assert blocked.status_code == status.HTTP_429_TOO_MANY_REQUESTS, blocked.text
    assert (await db_manager.db.count("comments", filters={"post_id": post_id}))["count"] == 2


@pytest.mark.asyncio
async def test_anonymous_comment_min_interval(
    client: AsyncClient, published_post, monkeypatch
):
    """匿名评论最小间隔：首条成功，紧接第二条触发 429"""
    monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_DAILY_LIMIT", 100)
    monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_MIN_INTERVAL", 3600)
    post_id = published_post["id"]
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        first = await anon_client.post(
            "/api/comments",
            json={
                "post_id": post_id,
                "content": "间隔测试评论1",
                "author_name": "间隔测试",
            },
        )
        assert first.status_code == status.HTTP_201_CREATED, first.text

        blocked = await anon_client.post(
            "/api/comments",
            json={
                "post_id": post_id,
                "content": "间隔测试评论2",
                "author_name": "间隔测试",
            },
        )
        assert blocked.status_code == status.HTTP_429_TOO_MANY_REQUESTS, blocked.text
        assert "秒后再试" in blocked.json()["detail"]


@pytest.mark.asyncio
async def test_logged_in_comment_not_rate_limited(
    client: AsyncClient, published_post, auth_user, monkeypatch
):
    """登录用户评论不受匿名限流影响，且忽略匿名字段（作者来自登录账号）"""
    monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_DAILY_LIMIT", 1)
    monkeypatch.setattr("app.routers.comments.ANONYMOUS_COMMENT_MIN_INTERVAL", 0)
    post_id = published_post["id"]
    headers = auth_user["headers"]

    for i in range(3):
        response = await client.post(
            "/api/comments",
            headers=headers,
            json={
                "post_id": post_id,
                "content": f"登录用户评论{i}",
                "author_name": "恶意昵称",
                "author_email": "spam@example.com",
            },
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        data = response.json()
        assert data["author"]["id"] == auth_user["id"]
        assert data["author"]["username"] == auth_user["username"]
        assert data["author"]["username"] != "恶意昵称"

    rows = await db_manager.db.find("comments", filters={"post_id": post_id}, limit=10)
    assert len(rows.get("data", [])) == 3
    for row in rows["data"]:
        assert row["author_id"] == auth_user["id"]
        assert row["author_name"] is None
        assert row["author_email"] is None
