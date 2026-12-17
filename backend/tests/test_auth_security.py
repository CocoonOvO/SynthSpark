"""
后端认证与访问安全回归测试（task-40）

覆盖：
- XFF/客户端 IP：默认不信任转发头、TRUSTED_PROXIES、严格校验与 warning、畸形头不 500
- 密码哈希：bcrypt 写入、兼容旧 salt$sha256、登录透明升级、移除明文回退
- 配置库超管改密、默认口令标记清除、审计、旧哈希透明升级
- 令牌生命周期：token_version 写入/校验、登出与改密失效、旧 token 兼容
- 请求体迁移：/auth/refresh 与 /auth/password/reset 支持 JSON body 并保留 query 兼容
- 最小登录/刷新响应模型（OpenAPI 可见）
- 权限：分组排序收紧超管；标签/分组 CRUD 保持登录用户；删除守卫保留
"""
import asyncio
import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from fastapi import status
from httpx import ASGITransport, AsyncClient
from jose import jwt
from starlette.requests import Request

from app.config import get_settings
from app.config_db import config_db_manager
from app.config_db.models import DEFAULT_ADMIN
from app.db_manager import db_manager
from app.main import app
from app.routers.auth import limiter as auth_limiter
from app.utils.ip import get_client_ip
from app.utils.security import (
    decode_access_token,
    get_password_hash,
    hash_password,
    is_legacy_password_hash,
    needs_password_rehash,
    verify_password,
)

PASSWORD = "auth_sec_pass_1234"


def _name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _unique_ip(prefix: str = "2001:db8") -> str:
    h = uuid.uuid4().hex
    return f"{prefix}:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}"


def _legacy_hash(password: str, salt: str = "a1b2c3d4e5f60708") -> str:
    """构造旧版 salt$sha256 哈希（仅测试兼容/透明升级用）"""
    digest = hashlib.sha256((salt + password).encode()).hexdigest()
    return f"{salt}${digest}"


def _make_request(client_host, headers=None) -> Request:
    raw_headers = [
        (key.lower().encode("latin-1"), value.encode("latin-1"))
        for key, value in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": raw_headers,
        "client": (client_host, 12345) if client_host is not None else None,
    }
    return Request(scope)


def _client_with_ip(ip: str) -> AsyncClient:
    """按直连对端 IP 构造客户端（默认不信任 XFF，匿名限流按直连 IP 计）"""
    return AsyncClient(transport=ASGITransport(app=app, client=(ip, 4321)), base_url="http://test")


async def _insert_user(
    password: str,
    *,
    prefix: str = "auth_sec",
    is_superuser: bool = False,
    legacy: bool = False,
    token_version=None,
) -> dict:
    username = _name(prefix)
    hashed = _legacy_hash(password) if legacy else await asyncio.to_thread(hash_password, password)
    data = {
        "username": username,
        "email": f"{username}@example.com",
        "hashed_password": hashed,
        "is_active": True,
        "is_superuser": is_superuser,
        "user_type": "user",
    }
    if token_version is not None:
        data["token_version"] = token_version
    created = await db_manager.db.insert("users", data)
    assert created.get("success"), created
    return {"id": created["data"]["id"], "username": username, "password": password}


async def _login(client: AsyncClient, username: str, password: str) -> dict:
    response = await client.post("/api/auth/token", data={"username": username, "password": password})
    assert response.status_code == status.HTTP_200_OK, response.text
    return response.json()


async def _make_account(client: AsyncClient, *, prefix: str = "perm", is_superuser: bool = False) -> dict:
    user = await _insert_user(PASSWORD, prefix=prefix, is_superuser=is_superuser)
    tokens = await _login(client, user["username"], PASSWORD)
    user["headers"] = {"Authorization": f"Bearer {tokens['access_token']}"}
    return user


# ========== XFF / 客户端 IP 单元测试 ==========


def test_client_ip_default_untrusted_ignores_forwarded_headers(monkeypatch):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "")
    request = _make_request(
        "203.0.113.10",
        {"X-Forwarded-For": "198.51.100.1, 10.0.0.1", "X-Real-IP": "198.51.100.2"},
    )
    assert get_client_ip(request) == "203.0.113.10"


def test_client_ip_trusted_proxy_parses_forwarded_headers(monkeypatch):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "203.0.113.0/24, 10.0.0.1")

    # 直连属于可信 CIDR：XFF 取第一个地址
    req_xff = _make_request("203.0.113.10", {"X-Forwarded-For": "198.51.100.1, 203.0.113.10"})
    assert get_client_ip(req_xff) == "198.51.100.1"

    # 无 XFF 时使用 X-Real-IP
    req_real = _make_request("203.0.113.11", {"X-Real-IP": " 198.51.100.2 "})
    assert get_client_ip(req_real) == "198.51.100.2"

    # IPv6 转发地址
    req_v6 = _make_request("203.0.113.12", {"X-Forwarded-For": "2001:db8::5"})
    assert get_client_ip(req_v6) == "2001:db8::5"

    # 精确匹配的可信代理
    req_exact = _make_request("10.0.0.1", {"X-Forwarded-For": "198.51.100.3"})
    assert get_client_ip(req_exact) == "198.51.100.3"

    # 不在可信列表内的直连对端：转发头被忽略
    req_untrusted = _make_request("10.0.0.2", {"X-Forwarded-For": "198.51.100.4"})
    assert get_client_ip(req_untrusted) == "10.0.0.2"


def test_client_ip_malformed_forwarded_header_falls_back_with_warning(monkeypatch, caplog):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "127.0.0.1")

    with caplog.at_level(logging.WARNING, logger="app.utils.ip"):
        req_xff = _make_request(
            "127.0.0.1",
            {"X-Forwarded-For": "not-an-ip, 198.51.100.1", "X-Real-IP": "198.51.100.9"},
        )
        assert get_client_ip(req_xff) == "127.0.0.1"
    assert any("X-Forwarded-For" in rec.getMessage() for rec in caplog.records)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.utils.ip"):
        req_real = _make_request("127.0.0.1", {"X-Real-IP": "999.1.1.1"})
        assert get_client_ip(req_real) == "127.0.0.1"
    assert any("X-Real-IP" in rec.getMessage() for rec in caplog.records)


def test_client_ip_invalid_trusted_proxy_config_entries_ignored(monkeypatch, caplog):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "not-a-cidr, 127.0.0.1/32, 999.999.999.999")

    with caplog.at_level(logging.WARNING, logger="app.utils.ip"):
        req = _make_request("127.0.0.1", {"X-Forwarded-For": "198.51.100.7"})
        assert get_client_ip(req) == "198.51.100.7"
    assert any("TRUSTED_PROXIES" in rec.getMessage() for rec in caplog.records)


def test_client_ip_normalizes_ipv4_mapped_and_handles_missing_client(monkeypatch, caplog):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "")
    req_mapped = _make_request("::ffff:203.0.113.9")
    assert get_client_ip(req_mapped) == "203.0.113.9"

    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "203.0.113.0/24")
    req_mapped_proxy = _make_request("::ffff:203.0.113.10", {"X-Forwarded-For": "198.51.100.8"})
    assert get_client_ip(req_mapped_proxy) == "198.51.100.8"

    assert get_client_ip(_make_request(None)) == "unknown"
    with caplog.at_level(logging.WARNING, logger="app.utils.ip"):
        assert get_client_ip(_make_request("not-an-ip")) == "unknown"
    assert any("直连对端地址非法" in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
async def test_forwarded_headers_do_not_cause_500_and_untrusted_are_ignored(client: AsyncClient, caplog):
    user = await _make_account(client, prefix="xff_user")
    post = await client.post(
        "/api/posts/",
        json={"title": _name("xff_post"), "content": "x", "status": "published"},
        headers=user["headers"],
    )
    assert post.status_code == status.HTTP_201_CREATED, post.text
    post_id = post.json()["id"]
    try:
        # 默认不信任：畸形 XFF 不再 500，且落库 IP 是直连对端地址
        direct_bad = "203.0.113.50"
        async with _client_with_ip(direct_bad) as anon:
            r_bad = await anon.post(
                "/api/comments",
                headers={"X-Forwarded-For": "not-an-ip"},
                json={"post_id": post_id, "content": "x1", "author_name": "匿名甲"},
            )
        assert r_bad.status_code == status.HTTP_201_CREATED, r_bad.text
        row = await db_manager.db._fetchrow(
            "SELECT host(ip_address) AS ip FROM public.comments WHERE id = $1", r_bad.json()["id"]
        )
        assert row["ip"] == direct_bad

        # 伪造合法 XFF 同样被忽略
        direct_forged = "203.0.113.51"
        async with _client_with_ip(direct_forged) as anon:
            r_forged = await anon.post(
                "/api/comments",
                headers={"X-Forwarded-For": "198.51.100.77"},
                json={"post_id": post_id, "content": "x2", "author_name": "匿名乙"},
            )
        assert r_forged.status_code == status.HTTP_201_CREATED, r_forged.text
        row2 = await db_manager.db._fetchrow(
            "SELECT host(ip_address) AS ip FROM public.comments WHERE id = $1", r_forged.json()["id"]
        )
        assert row2["ip"] == direct_forged

        # 点赞接口带畸形 XFF 也不 500，落库直连 IP
        direct_like = "203.0.113.52"
        async with _client_with_ip(direct_like) as anon:
            r_like = await anon.post(
                f"/api/likes/{post_id}", headers={"X-Forwarded-For": "not-an-ip"}
            )
        assert r_like.status_code == status.HTTP_201_CREATED, r_like.text
        like_row = await db_manager.db._fetchrow(
            "SELECT host(ip_address) AS ip FROM public.likes WHERE post_id = $1 ORDER BY created_at DESC LIMIT 1",
            post_id,
        )
        assert like_row["ip"] == direct_like
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_trusted_proxy_forwarded_ip_used_for_comments_and_access_log(
    client: AsyncClient, monkeypatch, caplog
):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "203.0.113.0/24")
    user = await _make_account(client, prefix="xff_proxy")
    post = await client.post(
        "/api/posts/",
        json={"title": _name("xff_proxy_post"), "content": "x", "status": "published"},
        headers=user["headers"],
    )
    assert post.status_code == status.HTTP_201_CREATED, post.text
    post_id = post.json()["id"]
    try:
        with caplog.at_level(logging.INFO):
            # 可信代理 + 合法 XFF：按转发 IP 落库
            async with _client_with_ip("203.0.113.60") as anon_a:
                r_a = await anon_a.post(
                    "/api/comments",
                    headers={"X-Forwarded-For": "198.51.100.88"},
                    json={"post_id": post_id, "content": "proxied", "author_name": "代理甲"},
                )
            # 可信代理 + 畸形 XFF：回退直连 IP 并 warning
            async with _client_with_ip("203.0.113.61") as anon_b:
                r_b = await anon_b.post(
                    "/api/comments",
                    headers={"X-Forwarded-For": "bad-forwarded"},
                    json={"post_id": post_id, "content": "bad header", "author_name": "代理乙"},
                )
            # 可信代理 + X-Real-IP：无 XFF 时采用
            async with _client_with_ip("203.0.113.62") as anon_c:
                r_c = await anon_c.post(
                    "/api/comments",
                    headers={"X-Real-IP": "198.51.100.89"},
                    json={"post_id": post_id, "content": "real ip", "author_name": "代理丙"},
                )
        assert r_a.status_code == status.HTTP_201_CREATED, r_a.text
        assert r_b.status_code == status.HTTP_201_CREATED, r_b.text
        assert r_c.status_code == status.HTTP_201_CREATED, r_c.text
        for resp, expected_ip in ((r_a, "198.51.100.88"), (r_b, "203.0.113.61"), (r_c, "198.51.100.89")):
            row = await db_manager.db._fetchrow(
                "SELECT host(ip_address) AS ip FROM public.comments WHERE id = $1", resp.json()["id"]
            )
            assert row["ip"] == expected_ip

        # 访问日志同样走统一 IP 逻辑：可信转发头生效，畸形头回退直连（访问日志不出现 bad-forwarded）
        app_messages = [rec.getMessage() for rec in caplog.records if rec.name == "app.app"]
        assert any("[198.51.100.88]" in msg for msg in app_messages)
        assert any("[203.0.113.61]" in msg for msg in app_messages)
        assert not any("bad-forwarded" in msg for msg in app_messages)
    finally:
        await db_manager.db.delete("users", user["id"])


# ========== 密码哈希单元测试 ==========


def test_bcrypt_hash_and_verify():
    hashed = hash_password("CorrectHorse1")
    assert hashed.startswith("$2")
    assert needs_password_rehash(hashed) is False
    assert is_legacy_password_hash(hashed) is False
    assert verify_password("CorrectHorse1", hashed) is True
    assert verify_password("WrongHorse1", hashed) is False
    assert verify_password("CorrectHorse1", "$2b$12$invalid") is False
    assert verify_password("CorrectHorse1", "") is False
    # get_password_hash 兼容旧调用名，同样产出 bcrypt
    assert get_password_hash("CorrectHorse1").startswith("$2")
    # 超过 72 字节的口令显式截断（bcrypt 上限），不抛异常且可校验
    long_pw = "a" * 100
    long_hash = hash_password(long_pw)
    assert verify_password(long_pw, long_hash) is True
    assert verify_password("a" * 72 + "different-tail", long_hash) is True
    assert verify_password("a" * 71 + "b", long_hash) is False


def test_legacy_hash_verify_and_plaintext_fallback_removed():
    legacy = _legacy_hash("legacy_pass_123")
    assert is_legacy_password_hash(legacy) is True
    assert needs_password_rehash(legacy) is True
    assert verify_password("legacy_pass_123", legacy) is True
    assert verify_password("wrong_pass_123", legacy) is False

    # 明文与未知格式一律拒绝（明文兼容回退已移除）
    assert verify_password("plain_secret", "plain_secret") is False
    assert verify_password("plain_secret", "salt$not-a-sha256") is False
    assert verify_password("plain_secret", "unknown-format") is False
    assert verify_password("", "") is False


@pytest.mark.asyncio
async def test_legacy_user_login_transparently_upgrades_to_bcrypt(client: AsyncClient):
    user = await _insert_user("legacy_pass_123", prefix="legacy_login", legacy=True)
    try:
        tokens = await _login(client, user["username"], "legacy_pass_123")
        stored = await db_manager.db.get("users", user["id"])
        assert stored.get("success")
        upgraded = stored["data"]["hashed_password"]
        assert upgraded.startswith("$2")
        assert verify_password("legacy_pass_123", upgraded) is True
        # 升级不影响已签发 token 使用
        me = await client.get(
            "/api/users/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )
        assert me.status_code == status.HTTP_200_OK
        # 再次登录仍成功
        await _login(client, user["username"], "legacy_pass_123")
        # 错误密码不会触发升级/破坏哈希
        bad = await client.post(
            "/api/auth/token", data={"username": user["username"], "password": "wrong_password"}
        )
        assert bad.status_code == status.HTTP_401_UNAUTHORIZED
        stored_after = await db_manager.db.get("users", user["id"])
        assert stored_after["data"]["hashed_password"] == upgraded
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_plaintext_hash_row_cannot_login(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="plain_login")
    try:
        await db_manager.db.update_password_hash(user["id"], user["password"])
        response = await client.post(
            "/api/auth/token", data={"username": user["username"], "password": user["password"]}
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        stored = await db_manager.db.get("users", user["id"])
        assert stored["data"]["hashed_password"] == user["password"]
    finally:
        await db_manager.db.delete("users", user["id"])


# ========== 配置库超管改密 / 默认口令策略 ==========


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


async def _admin_login(client: AsyncClient, username: str, password: str):
    return await client.post("/api/admin/login", json={"username": username, "password": password})


@pytest.mark.asyncio
async def test_admin_change_password_flow(admin_api: AsyncClient):
    # 默认口令登录：仍允许（不强制拦截），并带默认密码提示
    login = await _admin_login(admin_api, DEFAULT_ADMIN["username"], DEFAULT_ADMIN["password"])
    assert login.status_code == status.HTTP_200_OK, login.text
    body = login.json()
    assert body["is_default_password"] is True
    assert body["security_warning"]
    token = body["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 未认证不能改密
    no_auth = await admin_api.post(
        "/api/admin/password/change",
        json={"old_password": DEFAULT_ADMIN["password"], "new_password": "new_admin_pass_1"},
    )
    assert no_auth.status_code == status.HTTP_401_UNAUTHORIZED

    # 旧密码错误 -> 400
    wrong_old = await admin_api.post(
        "/api/admin/password/change",
        headers=headers,
        json={"old_password": "wrong-old-pass", "new_password": "new_admin_pass_1"},
    )
    assert wrong_old.status_code == status.HTTP_400_BAD_REQUEST, wrong_old.text

    # 新密码过短 -> 400
    short_new = await admin_api.post(
        "/api/admin/password/change",
        headers=headers,
        json={"old_password": DEFAULT_ADMIN["password"], "new_password": "short"},
    )
    assert short_new.status_code == status.HTTP_400_BAD_REQUEST, short_new.text

    new_password = "new_admin_pass_1"
    changed = await admin_api.post(
        "/api/admin/password/change",
        headers=headers,
        json={"old_password": DEFAULT_ADMIN["password"], "new_password": new_password},
    )
    assert changed.status_code == status.HTTP_200_OK, changed.text
    assert changed.json().get("success") is True

    admin_row = config_db_manager.get_admin_by_username(DEFAULT_ADMIN["username"])
    assert admin_row is not None
    assert admin_row.password_hash.startswith("$2")
    assert admin_row.is_default is False
    # 审计：记录 change_password，不写入口令值
    logs = config_db_manager.get_audit_logs(admin_id=admin_row.id)
    change_logs = [log for log in logs if log.action == "change_password"]
    assert change_logs, logs
    assert change_logs[0].target_type == "admin"
    assert change_logs[0].old_value is None and change_logs[0].new_value is None

    # 旧密码失效，新密码可登录且不再提示默认密码
    old_login = await _admin_login(admin_api, DEFAULT_ADMIN["username"], DEFAULT_ADMIN["password"])
    assert old_login.status_code == status.HTTP_401_UNAUTHORIZED
    new_login = await _admin_login(admin_api, DEFAULT_ADMIN["username"], new_password)
    assert new_login.status_code == status.HTTP_200_OK, new_login.text
    assert new_login.json()["is_default_password"] is False
    assert new_login.json()["security_warning"] is None


@pytest.mark.asyncio
async def test_admin_legacy_hash_login_upgrades_without_clearing_default_flag(admin_api: AsyncClient):
    admin = config_db_manager.get_admin_by_username(DEFAULT_ADMIN["username"])
    assert admin is not None
    # 模拟旧库：超管密码哈希为 salt$sha256，is_default=1
    config_db_manager.update_admin_password(
        admin.id, _legacy_hash(DEFAULT_ADMIN["password"]), clear_default=False
    )
    with config_db_manager._get_conn() as conn:
        conn.execute("UPDATE config_admins SET is_default = 1 WHERE id = ?", (admin.id,))
    legacy_row = config_db_manager.get_admin_by_username(DEFAULT_ADMIN["username"])
    assert is_legacy_password_hash(legacy_row.password_hash)

    login = await _admin_login(admin_api, DEFAULT_ADMIN["username"], DEFAULT_ADMIN["password"])
    assert login.status_code == status.HTTP_200_OK, login.text
    assert login.json()["is_default_password"] is True

    upgraded = config_db_manager.get_admin_by_username(DEFAULT_ADMIN["username"])
    assert upgraded.password_hash.startswith("$2")
    assert upgraded.is_default is True
    # 升级后再次登录正常
    again = await _admin_login(admin_api, DEFAULT_ADMIN["username"], DEFAULT_ADMIN["password"])
    assert again.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_admin_login_audit_ip_uses_unified_client_ip(admin_api: AsyncClient, monkeypatch):
    monkeypatch.setattr(get_settings(), "TRUSTED_PROXIES", "127.0.0.1")
    response = await admin_api.post(
        "/api/admin/login",
        headers={"X-Forwarded-For": "198.51.100.66"},
        json={"username": DEFAULT_ADMIN["username"], "password": DEFAULT_ADMIN["password"]},
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    admin = config_db_manager.get_admin_by_username(DEFAULT_ADMIN["username"])
    logs = config_db_manager.get_audit_logs(admin_id=admin.id)
    login_logs = [log for log in logs if log.action == "login"]
    assert login_logs
    assert login_logs[0].ip_address == "198.51.100.66"


# ========== 令牌生命周期 / 响应模型 / 请求体迁移 ==========


@pytest.mark.asyncio
async def test_login_response_model_and_token_version_claim(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="token_claim")
    try:
        body = await _login(client, user["username"], PASSWORD)
        assert set(body.keys()) == {"access_token", "refresh_token", "token_type", "expires_in", "user"}
        assert body["token_type"] == "bearer"
        assert body["expires_in"] == get_settings().ACCESS_TOKEN_EXPIRE_MINUTES * 60
        assert "hashed_password" not in body["user"]
        assert "token_version" not in body["user"]

        access_payload = decode_access_token(body["access_token"])
        refresh_payload = decode_access_token(body["refresh_token"])
        assert access_payload["type"] == "access"
        assert refresh_payload["type"] == "refresh"
        assert access_payload["token_version"] == 0
        assert refresh_payload["token_version"] == 0

        # OpenAPI 中可见最小响应模型
        spec = (await client.get("/api/openapi.json")).json()
        schemas = spec["components"]["schemas"]
        assert "LoginResponse" in schemas and "TokenResponse" in schemas
        assert schemas["LoginResponse"]["properties"]["user"]["$ref"].endswith("/User")
        login_schema = spec["paths"]["/api/auth/token"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
        refresh_schema = spec["paths"]["/api/auth/refresh"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert login_schema.get("$ref", "").endswith("/LoginResponse")
        assert refresh_schema.get("$ref", "").endswith("/TokenResponse")
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_logout_invalidates_old_tokens_and_rotates_version(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="logout")
    headers = None
    try:
        tokens = await _login(client, user["username"], PASSWORD)
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        assert (await client.get("/api/users/me", headers=headers)).status_code == 200

        logout = await client.post("/api/auth/logout", headers=headers)
        assert logout.status_code == status.HTTP_200_OK, logout.text
        assert set(logout.json().keys()) == {"success", "message", "user_id", "username"}

        stored = await db_manager.db.get("users", user["id"])
        assert stored["data"]["token_version"] == 1

        # 旧 access 与旧 refresh 均立即失效
        assert (await client.get("/api/users/me", headers=headers)).status_code == 401
        old_refresh = await client.post(
            "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert old_refresh.status_code == 401
        # 旧 access 再登出也 401
        assert (await client.post("/api/auth/logout", headers=headers)).status_code == 401

        # 重新登录得到 version=1 的新令牌并可用
        new_tokens = await _login(client, user["username"], PASSWORD)
        assert decode_access_token(new_tokens["access_token"])["token_version"] == 1
        assert decode_access_token(new_tokens["refresh_token"])["token_version"] == 1
        new_headers = {"Authorization": f"Bearer {new_tokens['access_token']}"}
        assert (await client.get("/api/users/me", headers=new_headers)).status_code == 200
        refreshed = await client.post(
            "/api/auth/refresh", json={"refresh_token": new_tokens["refresh_token"]}
        )
        assert refreshed.status_code == 200
        assert (
            await client.get(
                "/api/users/me", headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"}
            )
        ).status_code == 200
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_password_reset_body_invalidates_old_tokens(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="pwd_reset")
    new_password = "brand_new_pass_5678"
    try:
        tokens = await _login(client, user["username"], PASSWORD)
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        reset = await client.post(
            "/api/auth/password/reset",
            headers=headers,
            json={"old_password": PASSWORD, "new_password": new_password},
        )
        assert reset.status_code == status.HTTP_200_OK, reset.text
        assert reset.json()["success"] is True
        assert reset.json()["user_id"] == user["id"]

        stored = await db_manager.db.get("users", user["id"])
        assert stored["data"]["token_version"] == 1
        assert stored["data"]["hashed_password"].startswith("$2")

        # 旧 access / 旧 refresh 立即失效
        assert (await client.get("/api/users/me", headers=headers)).status_code == 401
        assert (
            await client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        ).status_code == 401

        # 旧密码失效、新密码可登录，新令牌版本为 1
        old_login = await client.post(
            "/api/auth/token", data={"username": user["username"], "password": PASSWORD}
        )
        assert old_login.status_code == 401
        new_tokens = await _login(client, user["username"], new_password)
        assert decode_access_token(new_tokens["access_token"])["token_version"] == 1
        assert (
            await client.get(
                "/api/users/me",
                headers={"Authorization": f"Bearer {new_tokens['access_token']}"},
            )
        ).status_code == 200
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_password_reset_query_compat_and_validation(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="pwd_query")
    new_password = "query_new_pass_999"
    try:
        tokens = await _login(client, user["username"], PASSWORD)
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        # 登录态但完全缺少参数 -> 422
        missing = await client.post("/api/auth/password/reset", headers=headers)
        assert missing.status_code == 422, missing.text
        # 旧密码错误 -> 400
        wrong_old = await client.post(
            "/api/auth/password/reset",
            headers=headers,
            json={"old_password": "not_old_password", "new_password": new_password},
        )
        assert wrong_old.status_code == status.HTTP_400_BAD_REQUEST
        # 新密码过短 -> 400
        short_new = await client.post(
            "/api/auth/password/reset",
            headers=headers,
            json={"old_password": PASSWORD, "new_password": "short"},
        )
        assert short_new.status_code == status.HTTP_400_BAD_REQUEST
        # 旧 query 参数兼容
        ok = await client.post(
            "/api/auth/password/reset",
            headers=headers,
            params={"old_password": PASSWORD, "new_password": new_password},
        )
        assert ok.status_code == status.HTTP_200_OK, ok.text
        assert (await client.get("/api/users/me", headers=headers)).status_code == 401
        await _login(client, user["username"], new_password)
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_refresh_body_migration_and_query_compat(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="refresh_body")
    try:
        tokens = await _login(client, user["username"], PASSWORD)

        # JSON body 刷新
        refreshed = await client.post(
            "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert refreshed.status_code == status.HTTP_200_OK, refreshed.text
        assert set(refreshed.json().keys()) == {"access_token", "token_type", "expires_in"}
        new_access = refreshed.json()["access_token"]
        assert (await client.get("/api/users/me", headers={"Authorization": f"Bearer {new_access}"})).status_code == 200

        # 缺少令牌 / 空对象 / 非法令牌 / access 当 refresh
        assert (await client.post("/api/auth/refresh")).status_code == 422
        assert (await client.post("/api/auth/refresh", json={})).status_code == 422
        assert (
            await client.post("/api/auth/refresh", json={"refresh_token": "invalid-token"})
        ).status_code == 401
        assert (
            await client.post("/api/auth/refresh", json={"refresh_token": tokens["access_token"]})
        ).status_code == 401

        # 旧 query 参数兼容
        query_refresh = await client.post(
            "/api/auth/refresh", params={"refresh_token": tokens["refresh_token"]}
        )
        assert query_refresh.status_code == status.HTTP_200_OK, query_refresh.text
        assert (await client.get(
            "/api/users/me",
            headers={"Authorization": f"Bearer {query_refresh.json()['access_token']}"},
        )).status_code == 200
    finally:
        await db_manager.db.delete("users", user["id"])


@pytest.mark.asyncio
async def test_legacy_token_without_version_and_version_mismatch(client: AsyncClient):
    user = await _insert_user(PASSWORD, prefix="token_ver")
    try:
        settings = get_settings()
        exp = datetime.now(timezone.utc) + timedelta(minutes=10)

        # 旧 token：无 type / 无 token_version，用户版本为 0 时仍可用
        legacy_access = jwt.encode(
            {"sub": user["id"], "username": user["username"], "type": "access", "exp": exp},
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )
        legacy_refresh = jwt.encode(
            {"sub": user["id"], "type": "refresh", "exp": exp},
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )
        assert (
            await client.get("/api/users/me", headers={"Authorization": f"Bearer {legacy_access}"})
        ).status_code == 200
        assert (
            await client.post("/api/auth/refresh", json={"refresh_token": legacy_refresh})
        ).status_code == 200

        # 登出后版本变为 1：无版本声明的旧 token 失效
        out = await client.post(
            "/api/auth/logout", headers={"Authorization": f"Bearer {legacy_access}"}
        )
        assert out.status_code == 200
        assert (
            await client.get("/api/users/me", headers={"Authorization": f"Bearer {legacy_access}"})
        ).status_code == 401
        assert (
            await client.post("/api/auth/refresh", json={"refresh_token": legacy_refresh})
        ).status_code == 401

        # 版本不匹配：用户版本 2，token 版本 0 / 2
        await db_manager.db.update("users", user["id"], {"token_version": 2})
        wrong_ver = jwt.encode(
            {"sub": user["id"], "username": user["username"], "type": "access", "token_version": 0, "exp": exp},
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )
        right_ver = jwt.encode(
            {"sub": user["id"], "username": user["username"], "type": "access", "token_version": 2, "exp": exp},
            settings.SECRET_KEY,
            algorithm=settings.ALGORITHM,
        )
        assert (
            await client.get("/api/users/me", headers={"Authorization": f"Bearer {wrong_ver}"})
        ).status_code == 401
        assert (
            await client.get("/api/users/me", headers={"Authorization": f"Bearer {right_ver}"})
        ).status_code == 200
    finally:
        await db_manager.db.delete("users", user["id"])


# ========== 权限：分组排序收紧超管；标签/分组 CRUD 与删除守卫保持 ==========


@pytest.mark.asyncio
async def test_group_reorder_superuser_only_and_tag_group_crud_guard(client: AsyncClient):
    normal = await _make_account(client, prefix="perm_user")
    admin = await _make_account(client, prefix="perm_admin", is_superuser=True)
    tag_id = group1_id = group2_id = None
    tag_name = _name("perm_tag")
    try:
        # 标签/分组 CRUD 仍对普通登录用户开放
        tag = await client.post("/api/tags/", json={"name": tag_name}, headers=normal["headers"])
        assert tag.status_code == status.HTTP_201_CREATED, tag.text
        tag_id = tag.json()["id"]
        group1 = await client.post(
            "/api/groups/", json={"name": _name("perm_g1")}, headers=normal["headers"]
        )
        assert group1.status_code == status.HTTP_201_CREATED, group1.text
        group1_id = group1.json()["id"]
        group2 = await client.post(
            "/api/groups/", json={"name": _name("perm_g2")}, headers=normal["headers"]
        )
        assert group2.status_code == status.HTTP_201_CREATED, group2.text
        group2_id = group2.json()["id"]

        renamed_tag = _name("perm_tag_new")
        upd_tag = await client.put(
            f"/api/tags/{tag_id}", json={"name": renamed_tag}, headers=normal["headers"]
        )
        assert upd_tag.status_code == status.HTTP_200_OK, upd_tag.text
        upd_group = await client.put(
            f"/api/groups/{group1_id}",
            json={"name": _name("perm_g1_new")},
            headers=normal["headers"],
        )
        assert upd_group.status_code == status.HTTP_200_OK, upd_group.text

        # 未登录创建仍 401
        assert (await client.post("/api/tags/", json={"name": _name("noauth")})).status_code == 401
        assert (await client.post("/api/groups/", json={"name": _name("noauth")})).status_code == 401

        # 分组排序：匿名 401、普通用户 403、超管 200
        assert (
            await client.post("/api/groups/reorder", json={group1_id: 2, group2_id: 1})
        ).status_code == 401
        denied = await client.post(
            "/api/groups/reorder",
            json={group1_id: 2, group2_id: 1},
            headers=normal["headers"],
        )
        assert denied.status_code == status.HTTP_403_FORBIDDEN, denied.text
        allowed = await client.post(
            "/api/groups/reorder",
            json={group1_id: 2, group2_id: 1},
            headers=admin["headers"],
        )
        assert allowed.status_code == status.HTTP_200_OK, allowed.text
        ordered_ids = [g["id"] for g in allowed.json() if g["id"] in (group1_id, group2_id)]
        assert ordered_ids == [group2_id, group1_id]

        # 删除守卫：真实关联（含草稿）存在时 400，移除关联后可删
        post = await client.post(
            "/api/posts/",
            json={
                "title": _name("perm_post"),
                "content": "x",
                "status": "draft",
                "tags": [renamed_tag],
                "group_id": group1_id,
            },
            headers=normal["headers"],
        )
        assert post.status_code == status.HTTP_201_CREATED, post.text
        post_id = post.json()["id"]

        refused_tag = await client.delete(f"/api/tags/{tag_id}", headers=normal["headers"])
        assert refused_tag.status_code == status.HTTP_400_BAD_REQUEST, refused_tag.text
        refused_group = await client.delete(f"/api/groups/{group1_id}", headers=normal["headers"])
        assert refused_group.status_code == status.HTTP_400_BAD_REQUEST, refused_group.text

        assert (await client.delete(f"/api/posts/{post_id}", headers=normal["headers"])).status_code == 200
        assert (await client.delete(f"/api/tags/{tag_id}", headers=normal["headers"])).status_code == 200
        tag_id = None
        assert (await client.delete(f"/api/groups/{group1_id}", headers=normal["headers"])).status_code == 200
        group1_id = None
        assert (await client.delete(f"/api/groups/{group2_id}", headers=normal["headers"])).status_code == 200
        group2_id = None
    finally:
        await db_manager.db.delete("users", normal["id"])
        await db_manager.db.delete("users", admin["id"])
        if tag_id:
            await db_manager.db.delete("tags", tag_id)
        if group1_id:
            await db_manager.db.delete("groups", group1_id)
        if group2_id:
            await db_manager.db.delete("groups", group2_id)
