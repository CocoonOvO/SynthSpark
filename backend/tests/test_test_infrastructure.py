"""
测试基础设施回归（task-62）

- 全局配置库指向会话级临时目录，不读写/污染 worktree 的 backend/config.db
- live marker 注册并由默认 addopts 排除；仅 test_smoke 标记 live，ASGI 化的测试不带 live
- auth_headers/auth_user 直接写库建号并登录，权限用例真实执行（403/200），不依赖公开注册
"""
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config_db import config_db_manager


def test_global_config_db_isolated_to_temp_dir(request):
    """全局配置库必须指向临时目录而非 worktree backend/config.db，且已完成默认初始化"""
    db_path = Path(config_db_manager.db_path).resolve()
    worktree_config = (Path.cwd() / "config.db").resolve()
    assert db_path != worktree_config, "全局配置库不能指向 worktree 的 config.db"
    assert db_path.exists()
    assert db_path.parent != worktree_config.parent

    # 临时配置库已由会话夹具初始化：默认超管与 jwt 密钥可用
    admin = config_db_manager.get_admin_by_username("admin")
    assert admin is not None and admin.username == "admin"
    assert config_db_manager.get_system_config_value("jwt_secret_key", "")
    assert config_db_manager.has_active_admin() is True


def test_live_marker_configuration(request):
    """live marker 已注册；默认由 conftest 钩子排除；仅 test_smoke 保留 live 标记"""
    markers = request.config.getini("markers")
    assert any(str(m).startswith("live:") for m in markers)

    import tests.conftest as conftest_module

    assert callable(getattr(conftest_module, "pytest_collection_modifyitems", None))

    import tests.test_smoke as smoke_module

    smoke_marks = smoke_module.pytestmark
    if not isinstance(smoke_marks, list):
        smoke_marks = [smoke_marks]
    assert any(getattr(m, "name", None) == "live" for m in smoke_marks)

    for module_name in (
        "test_register_api",
        "test_integration",
        "test_comments",
        "test_likes",
        "test_admin",
    ):
        module = __import__(f"tests.{module_name}", fromlist=["pytestmark"])
        marks = getattr(module, "pytestmark", [])
        if not isinstance(marks, list):
            marks = [marks]
        assert not any(getattr(m, "name", None) == "live" for m in marks), module_name


@pytest.mark.asyncio
async def test_auth_headers_provides_working_non_superuser(
    client: AsyncClient, auth_user, auth_headers
):
    """auth_headers 直接写库建号并登录：受保护接口 200，超管接口 403（权限用例真实执行）"""
    me = await client.get("/api/users/me", headers=auth_headers)
    assert me.status_code == 200, me.text
    assert me.json()["username"] == auth_user["username"]
    assert me.json()["is_superuser"] is False

    forbidden = await client.get("/api/users/", headers=auth_headers)
    assert forbidden.status_code == 403, forbidden.text
    assert "detail" in forbidden.json()
