"""
集成测试（ASGI + 独立业务库）

按现行契约验证完整流程：
- 注册仅超管可用；普通用户由超管注册后登录、自助改资料、自助删号
- 文章：创建草稿 → 匿名不可见（404）→ 作者可见 → 更新 → 发布 → 公开可见 → 删除
- 受保护接口未认证统一 401
"""
import uuid

import pytest
from httpx import AsyncClient
from fastapi import status

from app.db_manager import db_manager


def _uid() -> str:
    return uuid.uuid4().hex[:8]


@pytest.mark.asyncio
async def test_full_user_flow(client: AsyncClient, account_factory):
    """完整用户流程：超管注册 → 登录 → 获取信息 → 更新 → 删除 → 失效"""
    superuser = await account_factory(is_superuser=True, prefix="int_super")
    username = f"testuser_{_uid()}"
    email = f"{username}@example.com"
    password = "testpassword123"
    user_id = None
    try:
        # 1. 超管注册普通用户
        register_response = await client.post(
            "/api/auth/register",
            headers=superuser["headers"],
            json={"username": username, "email": email, "password": password},
        )
        assert register_response.status_code == status.HTTP_201_CREATED, register_response.text
        body = register_response.json()
        assert body["username"] == username
        assert "hashed_password" not in body
        user_id = body["id"]

        # 2. 登录
        login_response = await client.post(
            "/api/auth/token",
            data={"username": username, "password": password},
        )
        assert login_response.status_code == status.HTTP_200_OK, login_response.text
        token = login_response.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 3. 获取当前用户信息
        me_response = await client.get("/api/users/me", headers=headers)
        assert me_response.status_code == status.HTTP_200_OK
        assert me_response.json()["username"] == username

        # 4. 更新用户信息
        update_response = await client.put(
            "/api/users/me",
            headers=headers,
            json={"display_name": "Updated Name", "bio": "Test bio"},
        )
        assert update_response.status_code == status.HTTP_200_OK
        assert update_response.json()["display_name"] == "Updated Name"
        assert update_response.json()["bio"] == "Test bio"

        # 5. 删除用户（本人）
        deleted_user_id = user_id
        delete_response = await client.delete(f"/api/users/{user_id}", headers=headers)
        assert delete_response.status_code == status.HTTP_200_OK
        user_id = None

        # 6. 删除后：旧令牌失效、无法再登录、公开查询 404
        me_after = await client.get("/api/users/me", headers=headers)
        assert me_after.status_code == status.HTTP_401_UNAUTHORIZED
        relogin = await client.post(
            "/api/auth/token",
            data={"username": username, "password": password},
        )
        assert relogin.status_code == status.HTTP_401_UNAUTHORIZED
        public_user = await client.get(f"/api/users/{deleted_user_id}")
        assert public_user.status_code == status.HTTP_404_NOT_FOUND
    finally:
        if user_id and db_manager.is_biz_db_ready:
            await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_full_post_flow(client: AsyncClient, account_factory):
    """完整文章流程：创建草稿 → 草稿仅作者可见 → 更新 → 发布 → 公开可见 → 删除"""
    author = await account_factory(prefix="int_author")
    headers = author["headers"]
    post_id = None
    try:
        # 1. 创建草稿
        create_response = await client.post(
            "/api/posts/",
            headers=headers,
            json={
                "title": f"Test Post {_uid()}",
                "content": "Test content",
                "status": "draft",
            },
        )
        assert create_response.status_code == status.HTTP_201_CREATED, create_response.text
        post_id = create_response.json()["id"]
        assert create_response.json()["status"] == "draft"

        # 2. 草稿对匿名/其他用户不可见（现行可见性契约：404）
        anonymous = await client.get(f"/api/posts/{post_id}")
        assert anonymous.status_code == status.HTTP_404_NOT_FOUND, anonymous.text

        # 3. 作者可见
        owner_get = await client.get(f"/api/posts/{post_id}", headers=headers)
        assert owner_get.status_code == status.HTTP_200_OK, owner_get.text
        assert owner_get.json()["id"] == post_id

        # 4. 更新文章
        update_response = await client.put(
            f"/api/posts/{post_id}",
            headers=headers,
            json={"title": "Updated Post", "content": "Updated content"},
        )
        assert update_response.status_code == status.HTTP_200_OK, update_response.text
        assert update_response.json()["title"] == "Updated Post"
        assert update_response.json()["content"] == "Updated content"

        # 5. 发布文章 → 匿名可见且状态为 published
        publish_response = await client.post(
            f"/api/posts/{post_id}/publish", headers=headers
        )
        assert publish_response.status_code == status.HTTP_200_OK, publish_response.text
        assert publish_response.json()["status"] == "published"

        public_get = await client.get(f"/api/posts/{post_id}")
        assert public_get.status_code == status.HTTP_200_OK, public_get.text
        assert public_get.json()["title"] == "Updated Post"
        assert public_get.json()["status"] == "published"

        # 6. 删除文章 → 作者/匿名查询均 404
        deleted_post_id = post_id
        delete_response = await client.delete(f"/api/posts/{post_id}", headers=headers)
        assert delete_response.status_code == status.HTTP_200_OK, delete_response.text
        post_id = None
        assert (await client.get(f"/api/posts/{deleted_post_id}", headers=headers)).status_code == 404
        assert (await client.get(f"/api/posts/{deleted_post_id}")).status_code == 404
    finally:
        if post_id and db_manager.is_biz_db_ready:
            await db_manager.db.delete("posts", post_id)


@pytest.mark.asyncio
async def test_auth_protection(client: AsyncClient):
    """未认证访问受保护接口统一返回 401（不依赖路由是否存在的 404 兜底）"""
    cases = [
        ("GET", "/api/users/me", None),
        ("PUT", "/api/users/me", {"json": {"display_name": "x"}}),
        ("POST", "/api/posts/", {"json": {"title": "x", "content": "x"}}),
        ("GET", "/api/likes/user/me", None),
        ("POST", "/api/upload/image", {"files": {"file": ("a.txt", b"x", "text/plain")}}),
        ("POST", "/api/upload/avatar", {"files": {"file": ("a.txt", b"x", "text/plain")}}),
        ("POST", "/api/upload/attachment", {"files": {"file": ("a.txt", b"x", "text/plain")}}),
    ]
    for method, endpoint, kwargs in cases:
        if method == "GET":
            response = await client.get(endpoint)
        elif method == "PUT":
            response = await client.put(endpoint, **(kwargs or {}))
        elif method == "POST":
            response = await client.post(endpoint, **(kwargs or {}))
        else:  # pragma: no cover - 保留扩展
            continue
        assert response.status_code == status.HTTP_401_UNAUTHORIZED, (
            f"{method} {endpoint} 应返回 401，实际 {response.status_code}: {response.text}"
        )
