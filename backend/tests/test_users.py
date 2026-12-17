"""
用户管理接口测试

测试 /api/users/* 相关接口
"""
from uuid import uuid4

import pytest
from httpx import AsyncClient
from fastapi import status

from app.db_manager import db_manager
from app.utils.security import get_password_hash


async def _make_superuser_headers(client: AsyncClient):
    username = f"users_admin_{uuid4().hex[:8]}"
    password = "users_admin_pass_2026"
    inserted = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(password),
            "is_active": True,
            "is_superuser": True,
            "user_type": "user",
        },
    )
    assert inserted.get("success"), inserted
    login = await client.post(
        "/api/auth/token",
        data={"username": username, "password": password},
    )
    assert login.status_code == status.HTTP_200_OK, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return inserted["data"]["id"], headers


@pytest.mark.asyncio
async def test_get_current_user_no_auth(client: AsyncClient):
    """测试未认证获取当前用户信息"""
    response = await client.get("/api/users/me")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_get_user_not_found(client: AsyncClient):
    """测试获取不存在的用户：公开查询非法/不存在 ID → 404；受保护接口伪造 token → 401"""
    fake_on_protected = await client.get(
        "/api/users/me", headers={"Authorization": "Bearer fake_token"}
    )
    assert fake_on_protected.status_code == status.HTTP_401_UNAUTHORIZED, fake_on_protected.text

    fake = await client.get(
        "/api/users/non-existent-id", headers={"Authorization": "Bearer fake_token"}
    )
    assert fake.status_code == status.HTTP_404_NOT_FOUND, fake.text
    missing = await client.get(f"/api/users/{uuid4()}")
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text


@pytest.mark.asyncio
async def test_list_users_no_auth(client: AsyncClient):
    """测试未认证获取用户列表"""
    response = await client.get("/api/users/")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_delete_user_no_auth(client: AsyncClient):
    """测试未认证删除用户"""
    response = await client.delete("/api/users/some-id")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_update_user_no_auth(client: AsyncClient):
    """测试未认证更新用户"""
    response = await client.put(
        "/api/users/me",
        json={"display_name": "Test"}
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_list_users_pagination_bounds(client: AsyncClient):
    superuser_id, headers = await _make_superuser_headers(client)
    try:
        for params in ({"skip": -1}, {"limit": 0}, {"limit": 101}):
            response = await client.get("/api/users/", params=params, headers=headers)
            assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, params

        ok = await client.get(
            "/api/users/", params={"skip": 0, "limit": 100}, headers=headers
        )
        assert ok.status_code == status.HTTP_200_OK
    finally:
        await db_manager.db.delete("users", superuser_id)


@pytest.mark.asyncio
async def test_register_and_update_email_validation_consistent(client: AsyncClient):
    superuser_id, headers = await _make_superuser_headers(client)
    created_usernames = []
    try:
        bad_username = f"badmail_{uuid4().hex[:8]}"
        response = await client.post(
            "/api/auth/register",
            headers=headers,
            json={
                "username": bad_username,
                "email": "not-an-email",
                "password": "TestPass123!",
            },
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        found = await db_manager.db.find(
            "users", filters={"username": bad_username}, limit=1
        )
        assert found.get("data") == []

        no_email_username = f"noemail_{uuid4().hex[:8]}"
        response = await client.post(
            "/api/auth/register",
            headers=headers,
            json={"username": no_email_username, "password": "TestPass123!"},
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        created_usernames.append(no_email_username)
        assert response.json().get("email") is None

        good_username = f"goodmail_{uuid4().hex[:8]}"
        response = await client.post(
            "/api/auth/register",
            headers=headers,
            json={
                "username": good_username,
                "email": f"{good_username}@example.com",
                "password": "TestPass123!",
            },
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        created_usernames.append(good_username)

        login = await client.post(
            "/api/auth/token",
            data={"username": good_username, "password": "TestPass123!"},
        )
        assert login.status_code == status.HTTP_200_OK
        user_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        bad_update = await client.put(
            "/api/users/me", headers=user_headers, json={"email": "still-bad"}
        )
        assert bad_update.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

        good_update = await client.put(
            "/api/users/me",
            headers=user_headers,
            json={"email": f"{good_username}.new@example.com"},
        )
        assert good_update.status_code == status.HTTP_200_OK
    finally:
        for username in created_usernames:
            found = await db_manager.db.find(
                "users", filters={"username": username}, limit=1
            )
            if found.get("data"):
                await db_manager.db.delete("users", found["data"][0]["id"])
        await db_manager.db.delete("users", superuser_id)
