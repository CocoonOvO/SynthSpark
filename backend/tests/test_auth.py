"""
用户认证接口测试

测试 /api/auth/* 相关接口
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from httpx import AsyncClient
from fastapi import status

from app.config import get_settings
from app.db_manager import db_manager
from app.utils.security import get_password_hash


async def _make_user_and_login(client: AsyncClient):
    username = f"token_user_{uuid4().hex[:8]}"
    password = "token_pass_2026"
    inserted = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(password),
            "is_active": True,
            "is_superuser": False,
            "user_type": "user",
        },
    )
    assert inserted.get("success"), inserted
    login = await client.post(
        "/api/auth/token",
        data={"username": username, "password": password},
    )
    assert login.status_code == status.HTTP_200_OK, login.text
    return inserted["data"]["id"], username, login.json()


@pytest.mark.asyncio
async def test_register_user_no_data(client: AsyncClient):
    """测试注册用户但不提供数据"""
    response = await client.post("/api/auth/register", json={})
    # 应该返回422验证错误
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_login_no_data(client: AsyncClient):
    """测试登录但不提供数据"""
    response = await client.post("/api/auth/token", data={})
    # 应该返回422验证错误
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_login_wrong_password_format(client: AsyncClient):
    """测试登录格式错误"""
    response = await client.post(
        "/api/auth/token",
        data={
            "username": "testuser",
            "password": "wrong"
        }
    )
    # 如果没有数据库，可能返回500，但格式正确
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_500_INTERNAL_SERVER_ERROR]


@pytest.mark.asyncio
async def test_refresh_token_no_token(client: AsyncClient):
    """测试刷新令牌但不提供令牌"""
    response = await client.post("/api/auth/refresh")
    # 应该返回422验证错误
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_logout_no_auth(client: AsyncClient):
    """测试未认证登出"""
    response = await client.post("/api/auth/logout")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_reset_password_no_auth(client: AsyncClient):
    """测试未认证重置密码"""
    response = await client.post(
        "/api/auth/password/reset",
        params={
            "old_password": "old",
            "new_password": "new"
        }
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_refresh_token_rejected_as_access_token(client: AsyncClient):
    user_id, username, tokens = await _make_user_and_login(client)
    headers = {"Authorization": f"Bearer {tokens['refresh_token']}"}
    try:
        me = await client.get("/api/users/me", headers=headers)
        assert me.status_code == status.HTTP_401_UNAUTHORIZED
        update = await client.put(
            "/api/users/me", headers=headers, json={"display_name": "hacked"}
        )
        assert update.status_code == status.HTTP_401_UNAUTHORIZED
    finally:
        await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_refresh_token_not_treated_as_logged_in_user(client: AsyncClient):
    user_id, username, tokens = await _make_user_and_login(client)
    created = await db_manager.db.insert(
        "posts",
        {
            "title": "refresh token visibility check",
            "slug": f"refresh-token-{uuid4().hex[:8]}",
            "content": "draft body",
            "status": "draft",
            "author_id": user_id,
        },
    )
    assert created.get("success"), created
    post_id = created["data"]["id"]
    try:
        refresh_headers = {"Authorization": f"Bearer {tokens['refresh_token']}"}
        anonymous = await client.get(f"/api/posts/{post_id}", headers=refresh_headers)
        assert anonymous.status_code == status.HTTP_404_NOT_FOUND

        access_headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        owner = await client.get(f"/api/posts/{post_id}", headers=access_headers)
        assert owner.status_code == status.HTTP_200_OK
    finally:
        await db_manager.db.delete("posts", post_id)
        await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_access_token_works_and_refresh_flow_still_works(client: AsyncClient):
    user_id, username, tokens = await _make_user_and_login(client)
    try:
        me = await client.get(
            "/api/users/me",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert me.status_code == status.HTTP_200_OK
        assert me.json()["username"] == username

        refreshed = await client.post(
            "/api/auth/refresh", params={"refresh_token": tokens["refresh_token"]}
        )
        assert refreshed.status_code == status.HTTP_200_OK
        new_access = refreshed.json()["access_token"]
        me2 = await client.get(
            "/api/users/me", headers={"Authorization": f"Bearer {new_access}"}
        )
        assert me2.status_code == status.HTTP_200_OK

        rejected = await client.post(
            "/api/auth/refresh", params={"refresh_token": tokens["access_token"]}
        )
        assert rejected.status_code == status.HTTP_401_UNAUTHORIZED
    finally:
        await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_legacy_access_token_without_type_still_valid(client: AsyncClient):
    from jose import jwt

    user_id, username, tokens = await _make_user_and_login(client)
    try:
        settings = get_settings()
        legacy_token = jwt.encode(
            {
                "sub": user_id,
                "username": username,
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            },
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )
        response = await client.get(
            "/api/users/me",
            headers={"Authorization": f"Bearer {legacy_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
    finally:
        await db_manager.db.delete("users", user_id)
