"""
后端平台收尾测试（task-44 阶段3）

覆盖：
- SEO 模块/路由/OpenAPI 清理、MySQL 支持移除（枚举/工厂/错误信息不泄露 DSN 口令）
- 配置真相：Settings 收敛（DEBUG 默认 False、移除未消费字段、ALLOWED_ORIGINS 环境变量覆盖）、
  DEFAULT_SYSTEM_CONFIGS 仅保留实际读取的 jwt_secret_key、site_config 运行期配置不受影响
- 日志：统一初始化、访问日志级别（开始 DEBUG/完成 INFO）、默认口令/连接串口令不落日志、连接串脱敏
- 上传上限/目录统一由 Settings 提供
"""
import asyncio
import importlib.util
import inspect
import logging
import uuid

import pytest
from fastapi import status
from httpx import AsyncClient

from app.adapter.postgres_adapter import PostgresAdapter
from app.config import Settings, get_settings
from app.config_db import config_db_manager
from app.config_db.models import DEFAULT_ADMIN, DatabaseType
from app.db_initializer import REQUIRED_TABLES
from app.db_manager import create_biz_adapter, db_manager
from app.logging_config import configure_logging, redact_secrets
from app.main import app
from app.routers import upload
from app.utils.security import hash_password

PASSWORD = "platform_pass_1234"


@pytest.mark.asyncio
async def test_seo_and_mysql_removed(client: AsyncClient):
    """
    旧 SEO 模块与 MySQL 仍保持下线；新 SEO 预渲染模块（app.prerender）独立、无 HTTP 路由。

    更新理由（task-28）：后端新增独立 SEO 预渲染模块 app.prerender（读配置库
    site_config.seo.enabled、经适配器批量取数、调 SSR CLI 生成静态预渲染文件与
    sitemap/robots）。它不复活旧 app.seo / app.routers.seo / /api/seo/* / 旧表 /
    SEO_ENABLED，也不注册任何 HTTP 路由；本测试保留旧模块反回归保护，并补充新模块口径。
    """
    # 旧 SEO 模块与路由不回归
    assert importlib.util.find_spec("app.seo") is None
    assert importlib.util.find_spec("app.routers.seo") is None
    assert not hasattr(db_manager, "seo_db")
    assert "SEO_ENABLED" not in Settings.model_fields
    assert "metadata" not in PostgresAdapter.VALID_TABLES
    assert "redirects" not in PostgresAdapter.VALID_TABLES

    # 新独立预渲染模块存在：只有 Settings 配置项与静态产物，不新增 HTTP 路由/旧表/旧开关
    assert importlib.util.find_spec("app.prerender") is not None
    for field_name in (
        "PRERENDER_OUTPUT_DIR",
        "PRERENDER_RENDERER_COMMAND",
        "PRERENDER_SCAN_INTERVAL_SECONDS",
        "PRERENDER_TIMEOUT_SECONDS",
    ):
        assert field_name in Settings.model_fields
    assert not hasattr(db_manager, "prerender")
    assert not any("seo" in table.lower() for table in PostgresAdapter.VALID_TABLES)
    from app.adapter.sqlite_biz import SQLiteBizAdapter
    assert not any("seo" in table.lower() for table in SQLiteBizAdapter.ALL_TABLES)
    assert not any("seo" in table.lower() for table in REQUIRED_TABLES)

    route_paths = [getattr(route, "path", "") for route in app.routes]
    assert not any("/seo" in path for path in route_paths)
    # 预渲染/sitemap/robots 只产出静态文件，不挂后端 HTTP 路由（由部署端 nginx 提供）
    assert not any(
        "/prerender" in path or "/sitemap" in path or "/robots" in path for path in route_paths
    )
    spec = (await client.get("/api/openapi.json")).json()
    assert not any(path.startswith("/api/seo") for path in spec["paths"])
    assert not any("seo" in path.lower() for path in spec["paths"])
    openapi_tags = {
        tag
        for path_item in spec["paths"].values()
        for op in path_item.values()
        if isinstance(op, dict)
        for tag in op.get("tags", [])
    }
    assert "SEO管理" not in openapi_tags

    # MySQL 支持移除：枚举只剩 PostgreSQL + SQLite；异常信息不携带 DSN 口令
    assert set(DatabaseType.__members__) == {"POSTGRESQL", "SQLITE"}
    with pytest.raises(ValueError) as exc:
        create_biz_adapter("mysql://user:topsecret@localhost:3306/synthspark")
    assert "topsecret" not in str(exc.value)
    assert "mysql" not in str(exc.value).lower()

    # 必需表包含评论/点赞/API 令牌表（SQLite 与 PG 同步）
    assert {"comments", "likes", "user_api_tokens"} <= set(REQUIRED_TABLES)


def test_settings_debug_default_and_env_overrides(monkeypatch):
    # 隔离 conftest 为测试显式设置的 DEBUG_MODE=true
    monkeypatch.delenv("DEBUG_MODE", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)

    base = Settings(_env_file=None, SECRET_KEY="unit-secret")
    assert base.DEBUG_MODE is False
    assert base.LOG_LEVEL == "INFO"
    assert base.ALLOWED_ORIGINS  # 默认保留本地开发端口
    # 未生效的历史字段已收敛
    for removed in ("DATABASE_URL", "SITE_NAME", "SITE_DESCRIPTION", "RATE_LIMIT_DEFAULT"):
        assert removed not in Settings.model_fields
        assert not hasattr(base, removed)

    # .env 显式 DEBUG_MODE=true 仍生效
    monkeypatch.setenv("DEBUG_MODE", "true")
    assert Settings(_env_file=None, SECRET_KEY="unit-secret").DEBUG_MODE is True
    monkeypatch.delenv("DEBUG_MODE", raising=False)

    # 日志级别可由环境变量配置
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    assert Settings(_env_file=None, SECRET_KEY="unit-secret").LOG_LEVEL == "DEBUG"
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    # CORS 来源支持逗号分隔与 JSON 数组两种环境变量写法
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.example, https://b.example")
    assert Settings(_env_file=None, SECRET_KEY="unit-secret").ALLOWED_ORIGINS == [
        "https://a.example", "https://b.example",
    ]
    monkeypatch.setenv("ALLOWED_ORIGINS", '["https://c.example","https://d.example"]')
    assert Settings(_env_file=None, SECRET_KEY="unit-secret").ALLOWED_ORIGINS == [
        "https://c.example", "https://d.example",
    ]


def test_config_db_defaults_are_effective_only(config_db_manager):
    """DEFAULT_SYSTEM_CONFIGS 只保留实际被读取的 jwt_secret_key；site_config 仍独立工作"""
    keys = {cfg.key for cfg in config_db_manager.list_system_configs(include_secret=True)}
    assert keys == {"jwt_secret_key"}
    assert config_db_manager.get_system_config_value("jwt_secret_key")
    for stale_key in ("site_name", "site_description", "debug_mode", "max_upload_size",
                      "cors_origins", "upload_dir", "allowed_upload_types",
                      "maintenance_mode", "allow_registration", "default_user_role",
                      "jwt_algorithm", "jwt_expire_minutes"):
        assert config_db_manager.get_system_config(stale_key) is None

    # 运行期站点配置（key=site_config）不受影响
    config_db_manager.set_site_config({"site": {"name": "测试站点"}, "navbar": []})
    assert config_db_manager.get_site_config() == {"site": {"name": "测试站点"}, "navbar": []}


def test_logging_configure_and_redact_secrets():
    redacted = redact_secrets(
        "connect failed: postgresql+asyncpg://alice:topsecret@db.local:5432/synthspark"
        "?password=topsecret&token=abc123"
    )
    assert "topsecret" not in redacted
    assert "abc123" not in redacted
    assert "postgresql+asyncpg://alice:***@db.local:5432/synthspark" in redacted
    assert "password=***" in redacted and "token=***" in redacted

    root_logger = logging.getLogger()
    old_level = root_logger.level
    handlers_before = len(root_logger.handlers)
    try:
        assert configure_logging("DEBUG") == logging.DEBUG
        assert root_logger.level == logging.DEBUG
        assert configure_logging("INFO") == logging.INFO
        assert root_logger.level == logging.INFO
        # 幂等：不会重复挂载 handler
        assert len(root_logger.handlers) <= max(handlers_before, 1)
    finally:
        root_logger.setLevel(old_level)


@pytest.mark.asyncio
async def test_default_admin_log_and_login_description_do_not_leak_password(tmp_path, caplog, client):
    # 新建配置库触发默认超管创建日志：只出现用户名，不出现默认口令
    manager = object.__new__(config_db_manager.__class__)
    manager._initialized = False
    manager.db_path = tmp_path / "config_log.db"
    with caplog.at_level(logging.WARNING, logger="app.config_db.manager"):
        await manager.initialize()
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert DEFAULT_ADMIN["username"] in messages
    assert DEFAULT_ADMIN["password"] not in messages
    assert "admin / " not in messages

    # 应用启动日志源码不再打印默认口令；登录接口 OpenAPI 描述也不含默认口令
    import app.app as app_module

    lifespan_source = inspect.getsource(app_module.lifespan)
    assert DEFAULT_ADMIN["password"] not in lifespan_source
    spec = (await client.get("/api/openapi.json")).json()
    login_description = spec["paths"]["/api/admin/login"]["post"].get("description", "")
    assert DEFAULT_ADMIN["password"] not in login_description


@pytest.mark.asyncio
async def test_access_log_levels(client: AsyncClient, caplog):
    with caplog.at_level(logging.DEBUG, logger="app.app"):
        response = await client.get("/api/stats/summary")
    assert response.status_code == status.HTTP_200_OK

    records = [rec for rec in caplog.records if rec.name == "app.app"]
    start_records = [rec for rec in records if "开始处理" in rec.getMessage()]
    finish_records = [rec for rec in records if "状态:" in rec.getMessage()]
    assert start_records and all(rec.levelno == logging.DEBUG for rec in start_records)
    assert finish_records and all(rec.levelno == logging.INFO for rec in finish_records)


@pytest.mark.asyncio
async def test_upload_uses_settings_max_upload_size_and_upload_dir(client: AsyncClient, tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE", 4)
    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))

    assert upload.validate_file_size(4) is True
    assert upload.validate_file_size(5) is False
    assert upload.get_upload_dir() == upload_root

    username = f"upload_cfg_{uuid.uuid4().hex[:8]}"
    hashed = await asyncio.to_thread(hash_password, PASSWORD)
    created = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": hashed,
            "is_active": True,
            "is_superuser": False,
            "user_type": "user",
        },
    )
    assert created.get("success"), created
    user_id = created["data"]["id"]
    try:
        login = await client.post("/api/auth/token", data={"username": username, "password": PASSWORD})
        assert login.status_code == status.HTTP_200_OK, login.text
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        too_big = await client.post(
            "/api/upload/attachment",
            headers=headers,
            files={"file": ("a.txt", b"12345", "text/plain")},
        )
        assert too_big.status_code == status.HTTP_413_CONTENT_TOO_LARGE, too_big.text
        assert "超过限制" in too_big.json()["detail"]

        ok = await client.post(
            "/api/upload/attachment",
            headers=headers,
            files={"file": ("a.txt", b"1234", "text/plain")},
        )
        assert ok.status_code == status.HTTP_200_OK, ok.text
        saved = upload_root / "attachments" / user_id / ok.json()["filename"]
        assert saved.exists() and saved.read_bytes() == b"1234"
    finally:
        await db_manager.db.delete("users", user_id)
