"""
Pytest配置文件与公共夹具

环境口径：
- 业务库连接串由 TEST_DATABASE_URL 提供（未设置时回退读取 backend/.env）；
  未提供时依赖业务库的用例明确 skip（不静默 skip 权限用例）
- 全局配置库 manager 在会话级指向临时目录（不读写/污染 worktree backend/config.db）
- live 用例（需要运行中的 8002 服务）统一使用 @pytest.mark.live，默认由
  pyproject 的 addopts 排除；显式运行使用 `pytest -m live`
"""
import logging
import os
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


logger = logging.getLogger(__name__)


# 设置异步模式
pytest_plugins = ("pytest_asyncio",)


# 设置测试环境变量 - 切换到PostgreSQL
# 注意：数据库连接串不硬编码，必须由调用方通过 TEST_DATABASE_URL 环境变量提供，
# 未设置时自动回退读取 backend/.env（该文件已 gitignore，可持久化本地测试配置），
# 两者都没有时依赖数据库的用例会自动跳过
def _load_dotenv_if_exists():
    """读取 backend/.env（若存在），仅填充尚未设置的环境变量"""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv_if_exists()
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
if TEST_DATABASE_URL:
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DEBUG_MODE"] = "true"
os.environ["POSTGRES_DISABLE_SSL"] = "true"

# 导入app（在设置环境变量之后）
from app.main import app
from app.config_db import config_db_manager as _config_db_manager
from app.db_manager import db_manager
from app.utils.security import get_password_hash


def pytest_configure(config):
    """注册 live marker（仓库既有 pytest.ini 负责 asyncio/testpaths 等基础配置）"""
    config.addinivalue_line(
        "markers",
        "live: 需要运行中的后端服务（默认排除；使用 pytest -m live 显式运行）",
    )


def pytest_collection_modifyitems(config, items):
    """
    默认排除 live 用例（需要 8002 活服务的集成冒烟）

    - 默认 `pytest`：自动 deselect 带 live marker 的用例，不产生 ConnectionError 失败
    - 显式 `pytest -m live`：markexpr 含 live，交由 pytest 原生 -m 筛选（仅选 live 用例）
    """
    markexpr = (getattr(config.option, "markexpr", "") or "").strip()
    if "live" in markexpr:
        return
    selected = []
    deselected = []
    for item in items:
        if item.get_closest_marker("live"):
            deselected.append(item)
        else:
            selected.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


@pytest.fixture(scope="session", autouse=True)
def _isolated_global_config_db(tmp_path_factory):
    """会话级隔离全局配置库：指向临时目录，绝不读写 worktree 的 backend/config.db"""
    original_db_path = getattr(_config_db_manager, "db_path", Path("./config.db"))
    original_initialized = getattr(_config_db_manager, "_initialized", False)
    temp_path = tmp_path_factory.mktemp("config_db") / "config.db"

    close = getattr(_config_db_manager, "close", None)
    if close:
        close()
    _config_db_manager.db_path = temp_path
    _config_db_manager._initialized = False
    # 同步初始化（不依赖事件循环），保证任意测试文件单独运行时全局配置库也已就绪
    init_sync = getattr(_config_db_manager, "_initialize_sync", None)
    if init_sync:
        init_sync()
    else:  # pragma: no cover - 兼容旧管理器实现
        _config_db_manager._create_tables()
        _config_db_manager._init_default_data()
        _config_db_manager._initialized = True

    try:
        yield
    finally:
        close = getattr(_config_db_manager, "close", None)
        if close:
            close()
        _config_db_manager.db_path = original_db_path
        _config_db_manager._initialized = original_initialized


@pytest.fixture
def temp_db_path(tmp_path):
    """创建临时配置库路径"""
    return str(tmp_path / "test_config.db")


@pytest_asyncio.fixture
async def config_db_manager(temp_db_path):
    """创建独立的配置库管理器实例（临时文件，测试结束关闭并清理 WAL 侧车文件）"""
    manager = object.__new__(_config_db_manager.__class__)
    manager._initialized = False
    manager.db_path = Path(temp_db_path)

    await manager.initialize()

    yield manager

    close = getattr(manager, "close", None)
    if close:
        close()
    for suffix in ("", "-wal", "-shm"):
        db_file = Path(f"{temp_db_path}{suffix}")
        if db_file.exists():
            os.remove(db_file)


@pytest_asyncio.fixture
async def client():
    """创建异步HTTP客户端，并初始化业务数据库连接"""
    if not TEST_DATABASE_URL:
        pytest.skip(
            "未设置 TEST_DATABASE_URL 环境变量，示例："
            "TEST_DATABASE_URL=postgresql+asyncpg://用户:密码@localhost:5432/synthspark_test"
        )
    # 1. 初始化配置库
    await _config_db_manager.initialize()
    # 将配置库适配器同步到db_manager
    db_manager._config_adapter = _config_db_manager

    # 2. 初始化业务数据库（根据DATABASE_URL自动选择PostgreSQL或SQLite）
    database_url = os.environ.get("DATABASE_URL", "")
    try:
        await db_manager.init_biz_db(database_url)
    except Exception as e:
        logger.warning(f"[测试] 业务数据库连接失败: {e}")

    # 3. 创建HTTP客户端
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    # 4. 清理数据库连接 - 统一使用db_manager.close()
    await db_manager.close()


def _require_biz_db() -> None:
    """业务数据库未配置/未连接时明确 skip；已连接后的操作失败应直接报错而不是 skip"""
    if not db_manager.is_biz_db_ready:
        pytest.skip(
            "业务数据库未配置（未设置 TEST_DATABASE_URL 或连接失败），跳过依赖业务库的用例"
        )


@pytest_asyncio.fixture
async def account_factory(client):
    """创建业务库测试账号并登录；返回 {id, username, password, headers}；结束自动清理账号"""
    created_ids: list[str] = []

    async def _make(*, is_superuser: bool = False, prefix: str = "acct", user_type: str = "user"):
        _require_biz_db()
        username = f"{prefix}_{uuid.uuid4().hex[:10]}"
        password = "TestPass123!"
        inserted = await db_manager.db.insert(
            "users",
            {
                "username": username,
                "email": f"{username}@example.com",
                "hashed_password": get_password_hash(password),
                "is_active": True,
                "is_superuser": is_superuser,
                "user_type": user_type,
            },
        )
        assert inserted.get("success"), f"测试账号创建失败: {inserted}"
        user_id = str(inserted["data"]["id"])
        created_ids.append(user_id)
        login = await client.post(
            "/api/auth/token",
            data={"username": username, "password": password},
        )
        assert login.status_code == 200, f"测试账号登录失败: {login.text}"
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        return {
            "id": user_id,
            "username": username,
            "password": password,
            "headers": headers,
        }

    try:
        yield _make
    finally:
        if db_manager.is_biz_db_ready:
            for user_id in created_ids:
                try:
                    await db_manager.db.delete("users", user_id)
                except Exception:
                    pass


@pytest_asyncio.fixture
async def auth_user(client):
    """直接写库创建普通用户并登录（不依赖公开注册接口）；返回含 id/username/headers"""
    _require_biz_db()
    username = f"testuser_auth_{uuid.uuid4().hex[:10]}"
    password = "testpassword123"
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
    assert inserted.get("success"), f"测试用户创建失败: {inserted}"
    user_id = str(inserted["data"]["id"])
    login = await client.post(
        "/api/auth/token",
        data={"username": username, "password": password},
    )
    assert login.status_code == 200, f"测试用户登录失败: {login.text}"
    try:
        yield {
            "id": user_id,
            "username": username,
            "password": password,
            "headers": {"Authorization": f"Bearer {login.json()['access_token']}"},
        }
    finally:
        if db_manager.is_biz_db_ready:
            try:
                await db_manager.db.delete("users", user_id)
            except Exception:
                pass


@pytest_asyncio.fixture
async def auth_headers(auth_user):
    """普通用户认证头（直接写库建号 + 登录，不再依赖已需超管权限的公开注册）"""
    return auth_user["headers"]


@pytest_asyncio.fixture
async def published_post(client):
    """创建独立作者与已发布文章（不依赖模板库遗留数据）；结束级联清理"""
    _require_biz_db()
    author_name = f"post_author_{uuid.uuid4().hex[:10]}"
    inserted_user = await db_manager.db.insert(
        "users",
        {
            "username": author_name,
            "email": f"{author_name}@example.com",
            "hashed_password": "not-used-in-tests",
            "is_active": True,
            "is_superuser": False,
            "user_type": "user",
        },
    )
    assert inserted_user.get("success"), f"测试文章作者创建失败: {inserted_user}"
    author_id = str(inserted_user["data"]["id"])
    post = await db_manager.db.insert(
        "posts",
        {
            "title": f"测试文章 {author_name}",
            "slug": f"test-post-{uuid.uuid4().hex[:12]}",
            "content": "测试正文内容",
            "introduction": "测试摘要",
            "status": "published",
            "author_id": author_id,
        },
    )
    assert post.get("success"), f"测试文章创建失败: {post}"
    try:
        yield {"id": str(post["data"]["id"]), "author_id": author_id, "title": post["data"]["title"]}
    finally:
        if db_manager.is_biz_db_ready:
            try:
                await db_manager.db.delete("users", author_id)
            except Exception:
                pass
