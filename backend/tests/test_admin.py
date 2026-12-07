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
from app.config_db.models import DEFAULT_ADMIN
from app.main import app
from app.routers.admin import database_test_limiter
from app.utils.security import create_access_token


@pytest.mark.asyncio
async def test_admin_login_wrong_password(client: AsyncClient):
    """测试超管登录密码错误"""
    response = await client.post(
        "/api/admin/login",
        json={
            "username": "admin",
            "password": "wrongpassword"
        }
    )
    # 应该返回401或404（如果路由未注册）
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


@pytest.mark.asyncio
async def test_admin_login_invalid_username(client: AsyncClient):
    """测试超管登录用户名不存在"""
    response = await client.post(
        "/api/admin/login",
        json={
            "username": "nonexistent",
            "password": "123456"
        }
    )
    # 应该返回401或404
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


@pytest.mark.asyncio
async def test_get_setup_status(client: AsyncClient):
    """测试获取项目设置状态（公开接口）"""
    response = await client.get("/api/admin/setup-status")
    # 可能返回200或404（如果路由未注册）
    assert response.status_code in [status.HTTP_200_OK, status.HTTP_404_NOT_FOUND]
    
    if response.status_code == 200:
        data = response.json()
        assert "config_db_initialized" in data
        assert "has_admin_account" in data
        assert "has_database_config" in data
        assert "database_connected" in data


@pytest.mark.asyncio
async def test_get_database_configs_no_auth(client: AsyncClient):
    """测试未认证获取数据库配置列表"""
    response = await client.get("/api/admin/database-configs")
    # 应该返回401或404
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


@pytest.mark.asyncio
async def test_get_system_configs_no_auth(client: AsyncClient):
    """测试未认证获取系统配置列表"""
    response = await client.get("/api/admin/system-configs")
    # 应该返回401或404
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


@pytest.mark.asyncio
async def test_create_database_config_no_auth(client: AsyncClient):
    """测试未认证创建数据库配置"""
    response = await client.post(
        "/api/admin/database-configs",
        json={
            "name": "test_config",
            "host": "localhost",
            "port": 5432,
            "database": "test_db",
            "username": "test",
            "password": "test123"
        }
    )
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


@pytest.mark.asyncio
async def test_update_system_config_no_auth(client: AsyncClient):
    """测试未认证更新系统配置"""
    response = await client.put(
        "/api/admin/system-configs/test_key",
        json={
            "value": "test_value"
        }
    )
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


@pytest.mark.asyncio
async def test_get_audit_logs_no_auth(client: AsyncClient):
    """测试未认证获取审计日志"""
    response = await client.get("/api/admin/audit-logs")
    assert response.status_code in [status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND]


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


@pytest_asyncio.fixture
async def admin_client(tmp_path, monkeypatch):
    monkeypatch.setattr(config_db_manager, "db_path", tmp_path / "config.db")
    monkeypatch.setattr(config_db_manager, "_initialized", False)
    await config_db_manager.initialize()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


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

    for db_type in ("mysql", "sqlite", "oracle"):
        response = await admin_client.post(
            _DATABASE_TEST_URL, json=_payload(db_type=db_type), headers=headers
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "mysql://synthspark:secret@db.internal:3306/synthspark",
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
