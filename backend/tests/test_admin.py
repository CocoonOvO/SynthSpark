"""
超管配置接口测试

测试 /api/admin/* 相关接口
"""
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from fastapi import status

from app.config import get_settings
from app.config_db import config_db_manager
from app.config_db.models import DEFAULT_ADMIN, DatabaseConfig, DatabaseType, SystemConfig
from app.db_manager import db_manager
from app.main import app
from app.routers.admin import database_test_limiter
from app.routers.auth import limiter as auth_limiter
from app.utils.security import create_access_token


@pytest.mark.asyncio
async def test_admin_login_wrong_password(client: AsyncClient):
    """测试超管登录密码错误（真实路由返回 401）"""
    response = await client.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "wrongpassword"
        }
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_admin_login_invalid_username(client: AsyncClient):
    """测试超管登录用户名不存在（真实路由返回 401）"""
    response = await client.post(
        "/api/admin/login",
        json={
            "username": "nonexistent",
            "password": "123456"
        }
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_get_setup_status(client: AsyncClient):
    """测试获取项目设置状态（公开接口，真实响应结构与当前配置库状态）"""
    response = await client.get("/api/admin/setup-status")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert data["config_db_initialized"] is True
    assert data["has_admin_account"] is True
    assert data["has_database_config"] is False
    assert data["database_connected"] is False
    assert data["database_error"] is None


@pytest.mark.asyncio
async def test_get_database_configs_no_auth(client: AsyncClient):
    """测试未认证获取数据库配置（真实路由 GET /api/admin/database）"""
    response = await client.get("/api/admin/database")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_get_system_configs_no_auth(client: AsyncClient):
    """测试未认证获取系统配置列表（真实路由 GET /api/admin/configs）"""
    response = await client.get("/api/admin/configs")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_create_database_config_no_auth(client: AsyncClient):
    """测试未认证创建数据库配置（真实路由 POST /api/admin/database）"""
    response = await client.post(
        "/api/admin/database",
        json={
            "name": "test_config",
            "host": "localhost",
            "port": 5432,
            "database": "test_db",
            "username": "test",
            "password": "test123"
        }
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_update_system_config_no_auth(client: AsyncClient):
    """测试未认证更新系统配置（真实路由 PUT /api/admin/configs/{key}）"""
    response = await client.put(
        "/api/admin/configs/test_key",
        json={
            "value": "test_value"
        }
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio
async def test_get_audit_logs_no_auth(client: AsyncClient):
    """测试未认证获取审计日志（真实路由 GET /api/admin/audit-logs）"""
    response = await client.get("/api/admin/audit-logs")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
    assert "detail" in response.json()


_DATABASE_TEST_URL = "/api/admin/database/test"


class _FailingAdapter:
    def __init__(self, dsn, schema="public"):
        self.dsn = dsn

    async def connect(self):
        raise RuntimeError("connection refused password=secret")

    async def disconnect(self):
        return None


@pytest.fixture(autouse=True)
def _reset_database_test_limiter():
    database_test_limiter.reset()
    auth_limiter.reset()
    yield
    database_test_limiter.reset()
    auth_limiter.reset()


@pytest_asyncio.fixture
async def admin_client(tmp_path, monkeypatch):
    monkeypatch.setattr(config_db_manager, "db_path", tmp_path / "config.db")
    monkeypatch.setattr(config_db_manager, "_initialized", False)
    await config_db_manager.initialize()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    config_db_manager.close()


def _payload(**overrides):
    data = {
        "db_type": "postgresql",
        "host": "db.internal",
        "port": 5432,
        "database": "synthspark",
        "username": "synthspark",
        "password": "secret",
    }
    data.update(overrides)
    return data


async def _admin_headers(client: AsyncClient) -> dict:
    response = await client.post(
        "/api/admin/login",
        json={
            "username": DEFAULT_ADMIN["username"],
            "password": DEFAULT_ADMIN["password"],
        },
    )
    assert response.status_code == status.HTTP_200_OK
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.asyncio
async def test_database_test_rejects_anonymous(admin_client, monkeypatch):
    calls = []

    class _Adapter:
        def __init__(self, dsn, schema="public"):
            calls.append(dsn)

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)

    response = await admin_client.post(_DATABASE_TEST_URL, json=_payload())

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert calls == []


@pytest.mark.asyncio
async def test_database_test_rejects_business_token(admin_client, monkeypatch):
    calls = []

    class _Adapter:
        def __init__(self, dsn, schema="public"):
            calls.append(dsn)

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)
    token = create_access_token({"sub": "biz-user-1", "username": "bob"})

    response = await admin_client.post(
        _DATABASE_TEST_URL,
        json=_payload(),
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "postgresql://synthspark:secret@db.internal:5432/synthspark",
        "postgres://synthspark:secret@db.internal:5432/synthspark",
        "postgresql+asyncpg://synthspark:secret@db.internal:5432/synthspark",
        "postgres+asyncpg://synthspark:secret@db.internal:5432/synthspark",
    ],
)
async def test_database_test_admin_reaches_connection_attempt(admin_client, monkeypatch, url):
    calls = []
    connects = []

    class _Adapter:
        def __init__(self, dsn, schema="public"):
            self.dsn = dsn
            calls.append(dsn)

        async def connect(self):
            connects.append(self.dsn)

        async def disconnect(self):
            return None

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)
    headers = await _admin_headers(admin_client)

    response = await admin_client.post(
        _DATABASE_TEST_URL, json=_payload(url=url), headers=headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["success"] is True
    assert calls == [url]
    assert connects == [url]


@pytest.mark.asyncio
async def test_database_test_admin_builds_dsn_from_fields(admin_client, monkeypatch):
    calls = []

    class _Adapter:
        def __init__(self, dsn, schema="public"):
            calls.append(dsn)

        async def connect(self):
            return None

        async def disconnect(self):
            return None

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)
    headers = await _admin_headers(admin_client)

    response = await admin_client.post(
        _DATABASE_TEST_URL, json=_payload(), headers=headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert calls == [
        "postgresql+asyncpg://synthspark:secret@db.internal:5432/synthspark"
    ]


@pytest.mark.asyncio
async def test_database_test_rejects_non_postgresql_db_type(admin_client, monkeypatch):
    calls = []

    class _Adapter:
        def __init__(self, dsn, schema="public"):
            calls.append(dsn)

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)
    headers = await _admin_headers(admin_client)

    for db_type in ("sqlite", "oracle"):
        response = await admin_client.post(
            _DATABASE_TEST_URL, json=_payload(db_type=db_type), headers=headers
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "mongodb://synthspark:secret@db.internal:27017/synthspark",
        "sqlite:///./synthspark.db",
        "http://127.0.0.1:8002/api/admin/setup-status",
        "file:///etc/passwd",
    ],
)
async def test_database_test_rejects_non_postgresql_url_scheme(admin_client, monkeypatch, url):
    calls = []

    class _Adapter:
        def __init__(self, dsn, schema="public"):
            calls.append(dsn)

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)
    headers = await _admin_headers(admin_client)

    response = await admin_client.post(
        _DATABASE_TEST_URL, json=_payload(url=url), headers=headers
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert calls == []


@pytest.mark.asyncio
async def test_database_test_is_rate_limited(admin_client, monkeypatch):
    class _Adapter:
        def __init__(self, dsn, schema="public"):
            self.dsn = dsn

        async def connect(self):
            return None

        async def disconnect(self):
            return None

    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _Adapter)
    headers = await _admin_headers(admin_client)
    amount = int(get_settings().RATE_LIMIT_LOGIN.split("/")[0])

    for _ in range(amount):
        response = await admin_client.post(
            _DATABASE_TEST_URL, json=_payload(), headers=headers
        )
        assert response.status_code == status.HTTP_200_OK

    response = await admin_client.post(
        _DATABASE_TEST_URL, json=_payload(), headers=headers
    )

    assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS


@pytest.mark.asyncio
async def test_database_test_production_error_is_generic(admin_client, monkeypatch):
    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _FailingAdapter)
    headers = await _admin_headers(admin_client)
    monkeypatch.setattr(
        "app.routers.admin.get_settings", lambda: SimpleNamespace(DEBUG_MODE=False)
    )

    response = await admin_client.post(
        _DATABASE_TEST_URL, json=_payload(), headers=headers
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["success"] is False
    assert body["error"] == "无法连接到数据库"
    assert "secret" not in response.text


@pytest.mark.asyncio
async def test_database_test_debug_error_keeps_detail(admin_client, monkeypatch):
    monkeypatch.setattr("app.adapter.postgres_adapter.PostgresAdapter", _FailingAdapter)
    headers = await _admin_headers(admin_client)
    monkeypatch.setattr(
        "app.routers.admin.get_settings", lambda: SimpleNamespace(DEBUG_MODE=True)
    )

    response = await admin_client.post(
        _DATABASE_TEST_URL, json=_payload(), headers=headers
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["success"] is False
    assert "connection refused password=secret" in body["error"]


@pytest.mark.asyncio
async def test_admin_login_is_rate_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(config_db_manager, "db_path", tmp_path / "config.db")
    monkeypatch.setattr(config_db_manager, "_initialized", False)
    await config_db_manager.initialize()
    amount = int(get_settings().RATE_LIMIT_LOGIN.split("/")[0])
    transport = ASGITransport(app=app, client=("198.51.100.44", 4321))
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        for _ in range(amount):
            response = await ac.post(
                "/api/admin/login",
                json={"username": "admin", "password": "wrong-password"},
            )
            assert response.status_code == status.HTTP_401_UNAUTHORIZED
        response = await ac.post(
            "/api/admin/login",
            json={"username": "admin", "password": "wrong-password"},
        )
        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS

    other_transport = ASGITransport(app=app, client=("198.51.100.45", 4322))
    async with AsyncClient(transport=other_transport, base_url="http://test") as other:
        response = await other.post(
            "/api/admin/login",
            json={"username": "admin", "password": "wrong-password"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        valid = await other.post(
            "/api/admin/login",
            json={
                "username": DEFAULT_ADMIN["username"],
                "password": DEFAULT_ADMIN["password"],
            },
        )
        assert valid.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_setup_status_detects_any_active_admin(admin_client):
    response = await admin_client.get("/api/admin/setup-status")
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["has_admin_account"] is True

    with config_db_manager._get_conn() as conn:
        conn.execute("UPDATE config_admins SET is_active = 0")
    response = await admin_client.get("/api/admin/setup-status")
    assert response.json()["has_admin_account"] is False

    config_db_manager.create_admin("ops_admin", "hash")
    response = await admin_client.get("/api/admin/setup-status")
    assert response.json()["has_admin_account"] is True


@pytest.mark.asyncio
async def test_database_config_keeps_schema_in_responses(admin_client):
    headers = await _admin_headers(admin_client)
    payload = _payload(name="schema_check", db_schema="myschema")
    created = await admin_client.post(
        "/api/admin/database", json=payload, headers=headers
    )
    assert created.status_code == status.HTTP_200_OK
    assert created.json()["db_schema"] == "myschema"

    fetched = await admin_client.get("/api/admin/database", headers=headers)
    assert fetched.status_code == status.HTTP_200_OK
    assert fetched.json()["db_schema"] == "myschema"


@pytest.mark.asyncio
async def test_database_connect_without_config_returns_503(admin_client):
    headers = await _admin_headers(admin_client)
    response = await admin_client.post("/api/admin/database/connect", headers=headers)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json()["detail"]["code"] == "DATABASE_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_database_connect_establishes_connection(admin_client, monkeypatch):
    headers = await _admin_headers(admin_client)
    config = DatabaseConfig(
        name="connect_test",
        db_type=DatabaseType.POSTGRESQL,
        host="db.internal",
        port=5432,
        database="synthspark",
        db_schema="custom",
        username="user",
        password="pass",
        is_active=True,
    )
    config_id = config_db_manager.save_database_config(config)
    config_db_manager.set_active_database(config_id)
    calls = []

    monkeypatch.setattr(db_manager, "_biz_adapter", None)

    async def fake_init_biz_db(dsn, **kwargs):
        calls.append((dsn, kwargs))
        db_manager._biz_adapter = object()

    monkeypatch.setattr(db_manager, "init_biz_db", fake_init_biz_db)

    response = await admin_client.post("/api/admin/database/connect", headers=headers)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["success"] is True
    assert calls == [
        (
            "postgresql+asyncpg://user:pass@db.internal:5432/synthspark",
            {"schema": "custom"},
        )
    ]
    stored = config_db_manager.get_active_database_config()
    assert stored.is_connected is True


@pytest.mark.asyncio
async def test_database_connect_failure_returns_503(admin_client, monkeypatch):
    headers = await _admin_headers(admin_client)
    config = DatabaseConfig(
        name="connect_fail",
        db_type=DatabaseType.POSTGRESQL,
        host="db.internal",
        port=5432,
        database="synthspark",
        username="user",
        password="pass",
        is_active=True,
    )
    config_id = config_db_manager.save_database_config(config)
    config_db_manager.set_active_database(config_id)

    class _DummyAdapter:
        async def disconnect(self):
            return None

    monkeypatch.setattr(db_manager, "_biz_adapter", None)

    async def fake_init_fail(dsn, **kwargs):
        db_manager._biz_adapter = _DummyAdapter()
        raise RuntimeError("connection refused")

    monkeypatch.setattr(db_manager, "init_biz_db", fake_init_fail)

    response = await admin_client.post("/api/admin/database/connect", headers=headers)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json()["detail"]["code"] == "DATABASE_CONNECTION_FAILED"
    stored = config_db_manager.get_active_database_config()
    assert stored.is_connected is False
    assert db_manager.is_biz_db_ready is False


@pytest.mark.asyncio
async def test_get_secret_system_config_forbidden(admin_client):
    headers = await _admin_headers(admin_client)
    secret_value = config_db_manager.get_system_config_value("jwt_secret_key", "")
    assert secret_value

    response = await admin_client.get(
        "/api/admin/configs/jwt_secret_key", headers=headers
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert secret_value not in response.text

    # 非敏感配置可正常读取（默认种子已收敛为仅 jwt_secret_key，这里显式写入一条公共配置）
    config_db_manager.set_system_config(SystemConfig(
        key="public_test_key", value="SynthSpark", value_type="string",
        description="test", category="test",
    ))
    normal = await admin_client.get("/api/admin/configs/public_test_key", headers=headers)
    assert normal.status_code == status.HTTP_200_OK
    assert normal.json()["value"] == "SynthSpark"


@pytest.mark.asyncio
async def test_missing_jwt_secret_is_persisted_and_tokens_stable(admin_client):
    credentials = {
        "username": DEFAULT_ADMIN["username"],
        "password": DEFAULT_ADMIN["password"],
    }
    with config_db_manager._get_conn() as conn:
        conn.execute("DELETE FROM system_configs WHERE key = 'jwt_secret_key'")

    first = await admin_client.post("/api/admin/login", json=credentials)
    assert first.status_code == status.HTTP_200_OK
    token1 = first.json()["access_token"]
    stored = config_db_manager.get_system_config("jwt_secret_key")
    assert stored is not None and stored.value
    assert stored.is_secret is True

    second = await admin_client.post("/api/admin/login", json=credentials)
    assert second.status_code == status.HTTP_200_OK
    token2 = second.json()["access_token"]

    for token in (token1, token2):
        me = await admin_client.get(
            "/api/admin/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert me.status_code == status.HTTP_200_OK

    blank = config_db_manager.get_system_config("jwt_secret_key")
    blank.value = ""
    config_db_manager.set_system_config(blank)
    third = await admin_client.post("/api/admin/login", json=credentials)
    assert third.status_code == status.HTTP_200_OK
    assert config_db_manager.get_system_config_value("jwt_secret_key", "")
    me = await admin_client.get(
        "/api/admin/me",
        headers={"Authorization": f"Bearer {third.json()['access_token']}"},
    )
    assert me.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_admin_audit_logs_pagination_bounds(admin_client):
    headers = await _admin_headers(admin_client)
    for params in ({"limit": 0}, {"limit": 101}, {"limit": -1}, {"offset": -1}):
        response = await admin_client.get(
            "/api/admin/audit-logs", params=params, headers=headers
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, params

    ok = await admin_client.get(
        "/api/admin/audit-logs",
        params={"limit": 100, "offset": 0},
        headers=headers,
    )
    assert ok.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_admin_configs_list_pagination_bounds(admin_client):
    headers = await _admin_headers(admin_client)
    # 默认种子已收敛为仅敏感项 jwt_secret_key（列表默认不返回敏感项），这里显式写入两条公共配置验证分页
    for idx in ("a", "b"):
        config_db_manager.set_system_config(SystemConfig(
            key=f"pagination_{idx}", value=idx, value_type="string",
            description="", category="test",
        ))
    for params in ({"limit": 0}, {"limit": 101}, {"limit": -1}, {"offset": -1}):
        response = await admin_client.get(
            "/api/admin/configs", params=params, headers=headers
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, params

    page = await admin_client.get(
        "/api/admin/configs", params={"limit": 1, "offset": 0}, headers=headers
    )
    assert page.status_code == status.HTTP_200_OK
    assert len(page.json()) == 1

    full = await admin_client.get(
        "/api/admin/configs", params={"limit": 100, "offset": 0}, headers=headers
    )
    assert full.status_code == status.HTTP_200_OK
    assert len(full.json()) > 1
