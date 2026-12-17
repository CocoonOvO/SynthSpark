"""
点赞功能接口测试（ASGI + 独立业务库，自包含种子数据）

覆盖现行契约：
- 登录用户点赞/取消（201/200）、重复点赞幂等、点赞数来自 likes 真实聚合
- 匿名点赞（首次返回 anonymous_token；重复/携带同 token 幂等）、取消需 token（缺失 400）
- 点赞状态：登录/匿名 token 判定 is_liked；未登录始终 False；文章不存在返回 0/false
- 我的点赞：仅登录、点赞后包含该文章、取消后不包含
- 点赞者列表：只展示登录用户信息
"""
import uuid

import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient

from app.db_manager import db_manager
from app.main import app


def _unique_ip() -> str:
    h = uuid.uuid4().hex
    return f"2001:db8:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}"


def _client_with_ip(ip: str) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, client=(ip, 4321)), base_url="http://test")


@pytest.mark.asyncio
async def test_like_post_success(client: AsyncClient, published_post, auth_headers):
    """登录用户点赞成功：201、is_liked、真实点赞数 1；重复点赞幂等不双计"""
    post_id = published_post["id"]
    response = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    data = response.json()
    assert data["post_id"] == post_id
    assert data["is_liked"] is True
    assert data["like_count"] == 1

    again = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
    assert again.status_code == status.HTTP_201_CREATED, again.text
    assert again.json()["like_count"] == 1
    assert (await db_manager.db.count("likes", filters={"post_id": post_id}))["count"] == 1


@pytest.mark.asyncio
async def test_like_post_not_found(client: AsyncClient, auth_headers):
    """点赞不存在的文章 → 404"""
    for post_id in ("non-existent-post-id", str(uuid.uuid4())):
        response = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
        assert response.status_code == status.HTTP_404_NOT_FOUND, response.text


@pytest.mark.asyncio
async def test_like_post_unauthorized(client: AsyncClient, published_post):
    """匿名点赞已支持：首次返回 anonymous_token；带同 token 重复点赞幂等（like_count 不增）"""
    post_id = published_post["id"]
    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        first = await anon_client.post(f"/api/likes/{post_id}")
        assert first.status_code == status.HTTP_201_CREATED, first.text
        body = first.json()
        assert body["is_liked"] is True
        assert body["like_count"] == 1
        token = body["anonymous_token"]
        assert isinstance(token, str) and len(token) > 10

        second = await anon_client.post(
            f"/api/likes/{post_id}", headers={"X-Anonymous-Token": token}
        )
        assert second.status_code == status.HTTP_201_CREATED, second.text
        assert second.json()["like_count"] == 1
        assert second.json()["anonymous_token"] is None

        # 不带 token 的新请求视为新匿名用户：新增一条点赞，计数 2
        third = await anon_client.post(f"/api/likes/{post_id}")
        assert third.status_code == status.HTTP_201_CREATED, third.text
        assert third.json()["like_count"] == 2
    assert (await db_manager.db.count("likes", filters={"post_id": post_id}))["count"] == 2


@pytest.mark.asyncio
async def test_unlike_post_success(client: AsyncClient, published_post, auth_headers):
    """取消点赞成功：200、is_liked=False、真实计数归零；重复取消幂等"""
    post_id = published_post["id"]
    liked = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
    assert liked.status_code == status.HTTP_201_CREATED

    response = await client.delete(f"/api/likes/{post_id}", headers=auth_headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert data["post_id"] == post_id
    assert data["is_liked"] is False
    assert data["like_count"] == 0
    assert (await db_manager.db.count("likes", filters={"post_id": post_id}))["count"] == 0

    again = await client.delete(f"/api/likes/{post_id}", headers=auth_headers)
    assert again.status_code == status.HTTP_200_OK, again.text
    assert again.json()["like_count"] == 0


@pytest.mark.asyncio
async def test_unlike_post_unauthorized(client: AsyncClient, published_post):
    """匿名取消点赞缺 X-Anonymous-Token → 400；不存在文章且带 token → 404"""
    missing_token = await client.delete(f"/api/likes/{published_post['id']}")
    assert missing_token.status_code == status.HTTP_400_BAD_REQUEST, missing_token.text

    missing_post = await client.delete(
        f"/api/likes/{uuid.uuid4()}", headers={"X-Anonymous-Token": "some-token"}
    )
    assert missing_post.status_code == status.HTTP_404_NOT_FOUND, missing_post.text


@pytest.mark.asyncio
async def test_get_like_status_public(client: AsyncClient, published_post, auth_headers):
    """公开点赞状态：未登录始终 is_liked=False，like_count 为真实聚合值"""
    post_id = published_post["id"]
    initial = await client.get(f"/api/likes/{post_id}/status")
    assert initial.status_code == status.HTTP_200_OK, initial.text
    body = initial.json()
    assert body["post_id"] == post_id
    assert body["like_count"] == 0
    assert body["is_liked"] is False
    assert body.get("anonymous_token") is None

    liked = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
    assert liked.status_code == status.HTTP_201_CREATED
    response = await client.get(f"/api/likes/{post_id}/status")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert data["post_id"] == post_id
    assert data["is_liked"] is False  # 未登录用户始终为 False
    assert data["like_count"] == 1

    missing = await client.get(f"/api/likes/{uuid.uuid4()}/status")
    assert missing.status_code == status.HTTP_200_OK
    assert missing.json()["like_count"] == 0 and missing.json()["is_liked"] is False


@pytest.mark.asyncio
async def test_get_like_status_authenticated(
    client: AsyncClient, published_post, auth_headers, account_factory
):
    """登录用户点赞状态：本人 True、他人 False；匿名 token 查询同样准确"""
    post_id = published_post["id"]
    other = await account_factory(prefix="like_status_other")
    liked = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
    assert liked.status_code == status.HTTP_201_CREATED

    mine = await client.get(f"/api/likes/{post_id}/status", headers=auth_headers)
    assert mine.status_code == status.HTTP_200_OK, mine.text
    assert mine.json()["is_liked"] is True
    assert mine.json()["like_count"] == 1

    theirs = await client.get(f"/api/likes/{post_id}/status", headers=other["headers"])
    assert theirs.status_code == status.HTTP_200_OK, theirs.text
    assert theirs.json()["is_liked"] is False
    assert theirs.json()["like_count"] == 1

    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        anon_like = await anon_client.post(f"/api/likes/{post_id}")
        assert anon_like.status_code == status.HTTP_201_CREATED
        token = anon_like.json()["anonymous_token"]
        anon_status = await anon_client.get(
            f"/api/likes/{post_id}/status", headers={"X-Anonymous-Token": token}
        )
        assert anon_status.status_code == status.HTTP_200_OK, anon_status.text
        assert anon_status.json()["is_liked"] is True
        assert anon_status.json()["like_count"] == 2


@pytest.mark.asyncio
async def test_get_my_liked_posts(client: AsyncClient, published_post, auth_headers):
    """我的点赞列表：未点赞为空；点赞后包含该文章；取消后不包含"""
    post_id = published_post["id"]
    empty = await client.get("/api/likes/user/me", headers=auth_headers)
    assert empty.status_code == status.HTTP_200_OK, empty.text
    assert empty.json() == []

    liked = await client.post(f"/api/likes/{post_id}", headers=auth_headers)
    assert liked.status_code == status.HTTP_201_CREATED
    data = await client.get("/api/likes/user/me", headers=auth_headers)
    assert data.status_code == status.HTTP_200_OK, data.text
    items = data.json()
    assert len(items) == 1
    assert items[0]["post_id"] == post_id
    assert items[0]["is_liked"] is True
    assert items[0]["like_count"] == 1

    unliked = await client.delete(f"/api/likes/{post_id}", headers=auth_headers)
    assert unliked.status_code == status.HTTP_200_OK
    after = await client.get("/api/likes/user/me", headers=auth_headers)
    assert after.status_code == status.HTTP_200_OK
    assert after.json() == []


@pytest.mark.asyncio
async def test_get_my_liked_posts_unauthorized(client: AsyncClient):
    """未登录获取我的点赞列表 → 401"""
    response = await client.get("/api/likes/user/me")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text


@pytest.mark.asyncio
async def test_get_post_likers(client: AsyncClient, published_post, auth_headers, account_factory):
    """文章点赞者列表：只展示登录用户信息（含 id/username/liked_at），匿名点赞不显示"""
    post_id = published_post["id"]
    liker = await account_factory(prefix="liker")
    liked = await client.post(f"/api/likes/{post_id}", headers=liker["headers"])
    assert liked.status_code == status.HTTP_201_CREATED

    ip = _unique_ip()
    async with _client_with_ip(ip) as anon_client:
        anon_like = await anon_client.post(f"/api/likes/{post_id}")
        assert anon_like.status_code == status.HTTP_201_CREATED

    response = await client.get(f"/api/likes/post/{post_id}/users")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert len(data) == 1
    assert data[0]["id"] == liker["id"]
    assert data[0]["username"] == liker["username"]
    assert "liked_at" in data[0]

    missing = await client.get(f"/api/likes/post/{uuid.uuid4()}/users")
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text
