"""
配置库异步/并发优化专项测试（task-60，P1-12）

覆盖：
- WAL / busy_timeout / 外键 PRAGMA 生效、连接复用、跨连接读不阻塞/写等待
- 并发读写与并发站点配置保存（20–50 并发）无 database is locked
- 事件循环不被配置库同步操作阻塞（公开/超管/鉴权依赖/初始化路径）
- jwt_secret_key 进程内缓存：重复读取不查库、密钥变更后自动刷新且旧令牌失效
- 站点配置写入 + 审计日志同事务原子性（审计失败/保存失败/DB 触发器失败 → 双回滚；成功 → 一致）
- 审计分页 limit/offset 边界 422 与正常分页
"""
import asyncio
import sqlite3
import time
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from fastapi import status

from app.config_db import config_db_manager as global_config_db_manager
from app.config_db.auth import ConfigAdminAuth
from app.config_db.models import DEFAULT_ADMIN, SystemConfig
from app.main import app
from app.models.user import User
from app.routers import admin as admin_router
from app.routers import site_config as site_config_router
from app.routers.auth import get_current_active_superuser


def _new_manager(db_path):
    """绕过单例创建独立配置库管理器（复用现有测试夹具范式）"""
    manager = object.__new__(global_config_db_manager.__class__)
    manager._initialized = False
    manager.db_path = db_path
    return manager


def _fake_superuser() -> User:
    return User(
        id="00000000-0000-0000-0000-0000000000ff",
        username="site_cfg_tester",
        is_active=True,
        is_superuser=True,
        created_at=datetime.now(timezone.utc),
    )


async def _measure_event_loop_ticks(coro_factory, *, duration_threshold_ticks=5):
    """执行协程期间并发统计事件循环心跳，用于验证同步阻塞操作是否已放线程池"""
    ticks = 0
    done = False

    async def ticker():
        nonlocal ticks
        while not done:
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(coro_factory())
    tick_task = asyncio.create_task(ticker())
    try:
        result = await task
    finally:
        done = True
        await tick_task
    assert ticks >= duration_threshold_ticks, f"事件循环疑似被阻塞（ticks={ticks}）"
    return result


# ═══════════════ 1) WAL / busy_timeout / 连接复用 / 跨连接并发 ═══════════════

@pytest.mark.asyncio
async def test_config_db_wal_busy_timeout_and_connection_reuse(tmp_path):
    manager = _new_manager(tmp_path / "wal.db")
    await manager.initialize()
    try:
        with manager._get_conn() as conn1:
            journal = conn1.execute("PRAGMA journal_mode").fetchone()[0]
            busy = conn1.execute("PRAGMA busy_timeout").fetchone()[0]
            fk = conn1.execute("PRAGMA foreign_keys").fetchone()[0]
            conn1_id = id(conn1)
        with manager._get_conn() as conn2:
            conn2_id = id(conn2)

        assert str(journal).lower() == "wal"
        assert int(busy) >= 5000
        assert int(fk) == 1
        # 持久连接复用：多次 _get_conn 使用同一连接对象
        assert conn1_id == conn2_id
        assert manager._conn is not None

        # 外部独立连接也能看到 WAL 模式
        raw = sqlite3.connect(str(tmp_path / "wal.db"))
        try:
            assert str(raw.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        finally:
            raw.close()

        # WAL + busy_timeout：另一连接持有写锁时，读不阻塞；写等待锁释放后成功
        ext = sqlite3.connect(str(tmp_path / "wal.db"), timeout=10.0)
        try:
            ext.execute("BEGIN IMMEDIATE")
            ext.execute("UPDATE system_configs SET description = description WHERE key = 'jwt_secret_key'")
            # 读在 WAL 下不被写锁阻塞
            read_value = await asyncio.wait_for(
                asyncio.to_thread(manager.get_site_config), timeout=1.0
            )
            assert read_value is None

            write_task = asyncio.create_task(
                asyncio.to_thread(manager.set_site_config, {"walWrite": True})
            )
            await asyncio.sleep(0.15)
            ext.commit()
            await asyncio.wait_for(write_task, timeout=5.0)
            assert manager.get_site_config() == {"walWrite": True}
        finally:
            try:
                ext.rollback()
            except sqlite3.Error:
                pass
            ext.close()
    finally:
        manager.close()


@pytest.mark.asyncio
async def test_config_db_concurrent_writes_no_database_locked(tmp_path):
    manager = _new_manager(tmp_path / "concurrent.db")
    await manager.initialize()
    try:
        # 40 并发原子站点配置保存（写 + 审计）
        async def save(i: int):
            await asyncio.to_thread(
                manager.set_site_config_with_audit,
                {"site": {"name": f"site_{i}"}, "seq": i},
                admin_id=f"00000000-0000-0000-0000-{i:012d}",
                admin_username=f"boss_{i}",
                action="update",
                old_value=None,
                new_value={"seq": i},
                ip_address="127.0.0.1",
                user_agent="pytest",
            )

        results = await asyncio.gather(*[save(i) for i in range(40)], return_exceptions=True)
        errors = [r for r in results if isinstance(r, Exception)]
        assert errors == [], errors
        assert manager.count_site_config_audit_logs() == 40
        assert manager.get_site_config()["seq"] in range(40)

        # 并发混合读写（50 个任务）不出现 database is locked / 异常
        async def mixed(i: int):
            await asyncio.to_thread(manager.get_site_config)
            await asyncio.to_thread(manager.get_system_config, "jwt_secret_key")
            await asyncio.to_thread(manager.get_site_config_audit_logs, 10, 0)
            if i % 5 == 0:
                await asyncio.to_thread(manager.set_site_config, {"mixed": i})
                await asyncio.to_thread(
                    manager.add_site_config_audit_log,
                    admin_id=f"u-{i}",
                    admin_username=f"mix_{i}",
                    action="update",
                    new_value={"mixed": i},
                )

        mixed_results = await asyncio.gather(
            *[mixed(i) for i in range(50)], return_exceptions=True
        )
        errors = [r for r in mixed_results if isinstance(r, Exception)]
        assert errors == [], errors
        assert manager.count_site_config_audit_logs() == 50
    finally:
        manager.close()


# ═══════════════ 2) 事件循环不被配置库同步操作阻塞 ═══════════════

@pytest.mark.asyncio
async def test_config_db_initialize_does_not_block_event_loop(tmp_path):
    manager = _new_manager(tmp_path / "init_async.db")
    original_create = manager._create_tables

    def slow_create():
        time.sleep(0.25)
        original_create()

    manager._create_tables = slow_create
    try:
        await _measure_event_loop_ticks(lambda: manager.initialize())
        assert manager._initialized is True
        assert (tmp_path / "init_async.db").exists()
    finally:
        manager.close()


@pytest.mark.asyncio
async def test_site_config_public_and_admin_routes_do_not_block_event_loop(
    tmp_path, monkeypatch
):
    manager = _new_manager(tmp_path / "http_nonblock.db")
    await manager.initialize()
    try:
        monkeypatch.setattr(site_config_router, "config_db_manager", manager)
        monkeypatch.setattr(admin_router, "config_db_manager", manager)

        def slow_get_site_config():
            time.sleep(0.3)
            return {"site": {"name": "slow"}}

        monkeypatch.setattr(manager, "get_site_config", slow_get_site_config)

        def slow_has_db_config():
            time.sleep(0.3)
            return False

        monkeypatch.setattr(manager, "has_database_config", slow_has_db_config)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 公开 GET：配置库慢读放线程池，事件循环仍可调度
            resp = await _measure_event_loop_ticks(
                lambda: client.get("/api/site-config"), duration_threshold_ticks=5
            )
            assert resp.status_code == 200
            assert resp.json() == {"site": {"name": "slow"}}

            # 超管 setup-status：配置库慢调用放线程池
            resp2 = await _measure_event_loop_ticks(
                lambda: client.get("/api/admin/setup-status"), duration_threshold_ticks=5
            )
            assert resp2.status_code == 200
    finally:
        manager.close()


@pytest.mark.asyncio
async def test_get_current_admin_dependency_does_not_block_event_loop(
    tmp_path, monkeypatch
):
    from app.config_db import auth as config_auth_module

    manager = _new_manager(tmp_path / "auth_nonblock.db")
    await manager.initialize()
    try:
        monkeypatch.setattr(admin_router, "config_db_manager", manager)
        monkeypatch.setattr(config_auth_module, "config_db_manager", manager)
        auth = ConfigAdminAuth()
        token = auth.create_access_token(admin_id=1, username=DEFAULT_ADMIN["username"])

        original_get_admin = manager.get_admin_by_id

        def slow_get_admin(admin_id):
            time.sleep(0.3)
            return original_get_admin(admin_id)

        monkeypatch.setattr(manager, "get_admin_by_id", slow_get_admin)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {token}"}
            resp = await _measure_event_loop_ticks(
                lambda: client.get("/api/admin/me", headers=headers),
                duration_threshold_ticks=5,
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["username"] == DEFAULT_ADMIN["username"]
    finally:
        manager.close()


# ═══════════════ 3) jwt_secret_key 缓存与变更刷新 ═══════════════

@pytest.mark.asyncio
async def test_jwt_secret_cache_and_refresh(tmp_path, monkeypatch):
    from app.config_db import auth as config_auth_module

    manager = _new_manager(tmp_path / "jwt_cache.db")
    await manager.initialize()
    try:
        monkeypatch.setattr(config_auth_module, "config_db_manager", manager)
        auth = ConfigAdminAuth()
        initial_secret = manager.get_system_config_value("jwt_secret_key", "")

        calls = {"value": 0, "config": 0}
        original_value = manager.get_system_config_value
        original_get = manager.get_system_config

        def counted_value(*args, **kwargs):
            calls["value"] += 1
            return original_value(*args, **kwargs)

        def counted_get(*args, **kwargs):
            calls["config"] += 1
            return original_get(*args, **kwargs)

        monkeypatch.setattr(manager, "get_system_config_value", counted_value)
        monkeypatch.setattr(manager, "get_system_config", counted_get)

        secret1 = auth._get_secret_key()
        secret2 = auth._get_secret_key()
        assert secret1 == secret2
        assert secret1 == f"config_admin:{initial_secret}"
        # 首次读取查库 1 次，第二次命中缓存
        assert calls["value"] == 1

        # 签发/校验令牌复用缓存，不再读库
        token = auth.create_access_token(admin_id=1, username=DEFAULT_ADMIN["username"])
        payload = auth.decode_token(token)
        assert payload is not None and payload["sub"] == "1"
        assert calls["value"] == 1

        # 密钥变更（set_system_config）→ 缓存自动失效并刷新；旧令牌失效
        cfg = manager.get_system_config("jwt_secret_key")
        cfg.value = "new-secret-value"
        manager.set_system_config(cfg)
        secret3 = auth._get_secret_key()
        assert secret3 == "config_admin:new-secret-value"
        assert secret3 != secret1
        assert calls["value"] == 2
        assert auth.decode_token(token) is None
        token2 = auth.create_access_token(admin_id=1, username=DEFAULT_ADMIN["username"])
        assert auth.decode_token(token2)["sub"] == "1"

        # 密钥被清空 → 重新生成并持久化，缓存刷新
        cfg = manager.get_system_config("jwt_secret_key")
        cfg.value = ""
        manager.set_system_config(cfg)
        secret4 = auth._get_secret_key()
        assert secret4 not in ("config_admin:", secret3)
        assert manager.get_system_config_value("jwt_secret_key", "")
        assert auth._get_secret_key() == secret4

        # 预热后重复读取不再查库
        before = calls["value"]
        auth.warm_secret_cache()
        assert calls["value"] == before
    finally:
        manager.close()


@pytest.mark.asyncio
async def test_admin_requests_use_cached_secret(tmp_path, monkeypatch):
    from app.config_db import auth as config_auth_module

    manager = _new_manager(tmp_path / "jwt_http.db")
    await manager.initialize()
    try:
        monkeypatch.setattr(admin_router, "config_db_manager", manager)
        monkeypatch.setattr(config_auth_module, "config_db_manager", manager)

        calls = {"value": 0, "admin_get": 0}
        original_value = manager.get_system_config_value
        original_get_admin = manager.get_admin_by_id

        def counted_value(*args, **kwargs):
            calls["value"] += 1
            return original_value(*args, **kwargs)

        def counted_get_admin(admin_id):
            calls["admin_get"] += 1
            return original_get_admin(admin_id)

        monkeypatch.setattr(manager, "get_system_config_value", counted_value)
        monkeypatch.setattr(manager, "get_admin_by_id", counted_get_admin)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            login = await client.post(
                "/api/admin/login",
                json={
                    "username": DEFAULT_ADMIN["username"],
                    "password": DEFAULT_ADMIN["password"],
                },
            )
            assert login.status_code == 200, login.text
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 登录时已加载/缓存密钥；后续每个受保护请求不再读 jwt_secret_key
            calls["value"] = 0
            for _ in range(2):
                me = await client.get("/api/admin/me", headers=headers)
                assert me.status_code == 200, me.text
            assert calls["value"] == 0
            assert calls["admin_get"] == 2
    finally:
        manager.close()


# ═══════════════ 4) 站点配置写 + 审计原子性 ═══════════════

@pytest_asyncio.fixture
async def site_config_env(tmp_path, monkeypatch):
    """临时配置库 + 覆盖超管依赖的站点配置 HTTP 客户端"""
    manager = _new_manager(tmp_path / "site_atomic.db")
    await manager.initialize()
    monkeypatch.setattr(site_config_router, "config_db_manager", manager)
    app.dependency_overrides[get_current_active_superuser] = _fake_superuser
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield manager, client
    app.dependency_overrides.pop(get_current_active_superuser, None)
    manager.close()


def _audit_log(manager):
    logs = manager.get_site_config_audit_logs(limit=100, offset=0)
    return logs


@pytest.mark.asyncio
async def test_site_config_write_and_audit_atomic_success(site_config_env):
    manager, client = site_config_env
    first = {"site": {"name": "站点 A"}, "navbar": [{"label": "首页", "url": "/"}]}
    r1 = await client.put("/api/admin/site-config", json=first)
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"success": True, "message": "站点配置已保存"}
    assert manager.get_site_config() == first
    logs = _audit_log(manager)
    assert len(logs) == 1
    assert logs[0]["action"] == "update"
    assert logs[0]["admin_username"] == "site_cfg_tester"
    assert logs[0]["admin_id"] == "00000000-0000-0000-0000-0000000000ff"
    assert logs[0]["old_value"] is None
    assert logs[0]["new_value"] == first

    second = {"site": {"name": "站点 B"}}
    r2 = await client.put("/api/admin/site-config", json=second)
    assert r2.status_code == 200, r2.text
    logs = _audit_log(manager)
    assert len(logs) == 2
    assert logs[0]["new_value"] == second
    assert logs[0]["old_value"] == first
    # 公开读取与审计一致
    public = await client.get("/api/site-config")
    assert public.status_code == 200 and public.json() == second


@pytest.mark.asyncio
async def test_site_config_audit_failure_rolls_back_config(site_config_env, monkeypatch):
    manager, client = site_config_env
    original = {"site": {"name": "原始配置"}}
    assert (await client.put("/api/admin/site-config", json=original)).status_code == 200
    before_logs = manager.count_site_config_audit_logs()

    def failing_audit(*args, **kwargs):
        raise sqlite3.OperationalError("audit insert failed")

    # 审计写入失败 → 站点配置保存必须一起回滚
    with monkeypatch.context() as m:
        m.setattr(manager, "add_site_config_audit_log", failing_audit)
        r = await client.put("/api/admin/site-config", json={"site": {"name": "不应保存"}})
        assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
        assert r.json()["detail"]["code"] == "DATABASE_UNAVAILABLE"
    assert manager.get_site_config() == original
    assert manager.count_site_config_audit_logs() == before_logs
    public = await client.get("/api/site-config")
    assert public.json() == original

    # 非数据库异常同样整体回滚（RuntimeError → 500）
    def runtime_failing_audit(*args, **kwargs):
        raise RuntimeError("audit boom")

    with monkeypatch.context() as m:
        m.setattr(manager, "add_site_config_audit_log", runtime_failing_audit)
        r = await client.put("/api/admin/site-config", json={"site": {"name": "也不应保存"}})
        assert r.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR, r.text
    assert manager.get_site_config() == original
    assert manager.count_site_config_audit_logs() == before_logs


@pytest.mark.asyncio
async def test_site_config_save_failure_writes_no_audit(site_config_env, monkeypatch):
    manager, client = site_config_env
    original = {"site": {"name": "原始配置"}}
    assert (await client.put("/api/admin/site-config", json=original)).status_code == 200
    before_logs = manager.count_site_config_audit_logs()

    def failing_save(*args, **kwargs):
        raise sqlite3.OperationalError("save failed")

    with monkeypatch.context() as m:
        m.setattr(manager, "set_site_config", failing_save)
        r = await client.put("/api/admin/site-config", json={"site": {"name": "不应保存"}})
        assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
    assert manager.get_site_config() == original
    assert manager.count_site_config_audit_logs() == before_logs
    assert _audit_log(manager)[0]["new_value"] == original


@pytest.mark.asyncio
async def test_site_config_atomic_at_db_level_with_trigger(site_config_env):
    """DB 层触发器拒写审计行 → 同一事务里的站点配置写入被回滚（证明同一连接/事务）"""
    manager, client = site_config_env
    original = {"site": {"name": "原始配置"}}
    assert (await client.put("/api/admin/site-config", json=original)).status_code == 200
    before_logs = manager.count_site_config_audit_logs()

    with manager._get_conn() as conn:
        conn.execute(
            """
            CREATE TRIGGER trg_block_site_audit
            BEFORE INSERT ON site_config_audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit blocked by trigger');
            END
            """
        )
    try:
        r = await client.put("/api/admin/site-config", json={"site": {"name": "不应落库"}})
        assert r.status_code in (
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_409_CONFLICT,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            status.HTTP_503_SERVICE_UNAVAILABLE,
        ), r.text
        assert manager.get_site_config() == original
        assert manager.count_site_config_audit_logs() == before_logs
        public = await client.get("/api/site-config")
        assert public.json() == original
    finally:
        with manager._get_conn() as conn:
            conn.execute("DROP TRIGGER IF EXISTS trg_block_site_audit")

    # 移除触发器后恢复正常：保存与审计同时成功
    ok_config = {"site": {"name": "恢复后保存"}}
    r_ok = await client.put("/api/admin/site-config", json=ok_config)
    assert r_ok.status_code == 200, r_ok.text
    assert manager.get_site_config() == ok_config
    assert manager.count_site_config_audit_logs() == before_logs + 1


@pytest.mark.asyncio
async def test_concurrent_site_config_puts_no_locked_and_audit_consistent(
    site_config_env,
):
    manager, client = site_config_env
    n = 20

    async def put_one(i: int):
        return await client.put(
            "/api/admin/site-config",
            json={"site": {"name": f"并发站点_{i}"}, "seq": i},
        )

    responses = await asyncio.gather(*[put_one(i) for i in range(n)])
    assert all(r.status_code == 200 for r in responses), [
        (r.status_code, r.text) for r in responses if r.status_code != 200
    ]
    assert manager.count_site_config_audit_logs() == n
    saved = manager.get_site_config()
    assert saved["seq"] in range(n)
    assert saved["site"]["name"] == f"并发站点_{saved['seq']}"
    logs = manager.get_site_config_audit_logs(limit=100, offset=0)
    assert len(logs) == n
    # 审计里的 new_value 与某次请求一致；排序倒序
    assert all(log["new_value"]["site"]["name"].startswith("并发站点_") for log in logs)


# ═══════════════ 5) 审计分页边界与正常分页 ═══════════════

@pytest.mark.asyncio
async def test_site_config_audit_pagination_bounds_and_paging(site_config_env):
    manager, client = site_config_env
    for i in range(7):
        manager.add_site_config_audit_log(
            admin_id=f"00000000-0000-0000-0000-{i:012d}",
            admin_username=f"boss_{i}",
            action="update",
            old_value={"i": i - 1},
            new_value={"i": i},
            ip_address="127.0.0.1",
        )

    url = "/api/admin/site-config/audit-logs"
    # 越界/非法参数 → 422
    for params in (
        {"limit": 0},
        {"limit": 101},
        {"limit": -1},
        {"offset": -1},
        {"offset": -5},
        {"limit": "abc"},
    ):
        r = await client.get(url, params=params)
        assert r.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, (params, r.text)

    # 正常分页：total 恒为总条数，logs 为当页内容（倒序）
    page1 = await client.get(url, params={"limit": 3, "offset": 0})
    assert page1.status_code == 200
    b1 = page1.json()
    assert b1["total"] == 7
    assert [log["admin_username"] for log in b1["logs"]] == ["boss_6", "boss_5", "boss_4"]

    page2 = await client.get(url, params={"limit": 3, "offset": 3})
    b2 = page2.json()
    assert b2["total"] == 7
    assert [log["admin_username"] for log in b2["logs"]] == ["boss_3", "boss_2", "boss_1"]

    page3 = await client.get(url, params={"limit": 3, "offset": 6})
    b3 = page3.json()
    assert b3["total"] == 7
    assert [log["admin_username"] for log in b3["logs"]] == ["boss_0"]

    tail = await client.get(url, params={"limit": 100, "offset": 0})
    assert tail.status_code == 200 and len(tail.json()["logs"]) == 7
