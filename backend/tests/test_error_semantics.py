"""
统一错误语义与集中异常映射测试（task-50）

覆盖：
- 异常映射矩阵（DB 故障 503 / 唯一与 FK 冲突 409 / 数据格式 400 / 其余 500；DEBUG 详情、生产通用）
- PG 代表性读/写接口在数据库故障时返回 503（不再伪装成 404/空列表/文章消失），且日志/响应不泄露口令
- 匿名评论/点赞限流查询失败或写入失败时 fail-closed → 503（不静默放行，不落库）
- 非法/不存在资源 → 404；HTTP 唯一/FK/数据异常 → 409/400；注册并发唯一冲突 → 一个 201 + 其余 409
- DB 未初始化时公开列表保留空列表兜底（显式 RuntimeError 分支），其余业务接口 → 503
- SQLite 代表性路径（DB 故障 503 / 限流 fail-closed 503 / 非法资源 404）
"""
import asyncio
import json
import logging
import sqlite3
import threading
import uuid

import asyncpg
import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient

from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.config import get_settings
from app.db_manager import db_manager
from app.errors import (
    DatabaseUnavailableError,
    build_error_payload,
    http_exception_for,
)
from app.main import app
from app.utils.security import get_password_hash

PASSWORD = "error_sem_pass_1234"


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _unique_ip() -> str:
    h = uuid.uuid4().hex
    return f"2001:db8:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}"


def _client_with_ip(ip: str) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, client=(ip, 4321)), base_url="http://test")


async def _create_user(username: str, *, is_superuser: bool = False, password: str = PASSWORD):
    inserted = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(password),
            "is_active": True,
            "is_superuser": is_superuser,
            "user_type": "user",
        },
    )
    assert inserted.get("success"), inserted
    return inserted["data"]["id"]


async def _login(client: AsyncClient, username: str, password: str = PASSWORD) -> dict:
    response = await client.post(
        "/api/auth/token", data={"username": username, "password": password}
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


# ═══════════════ 异常映射矩阵（单元） ═══════════════

def test_error_mapping_matrix():
    # 503：数据库不可用；生产不返回内部详情，DEBUG 返回脱敏详情
    db_err = DatabaseUnavailableError(error="host=db.internal password=topsecret refused")
    code, payload = build_error_payload(db_err, False)
    assert code == 503
    assert payload["detail"]["code"] == "DATABASE_UNAVAILABLE"
    assert "host=db.internal" not in json.dumps(payload)
    assert "topsecret" not in json.dumps(payload)

    code, payload = build_error_payload(db_err, True)
    assert code == 503
    assert "host=db.internal" in payload["detail"]["error"]
    assert "topsecret" not in json.dumps(payload)
    assert "password=***" in payload["detail"]["error"]

    # 409：唯一/FK 冲突；生产通用、DEBUG 带脱敏详情
    unique_err = asyncpg.UniqueViolationError("duplicate key password=topsecret")
    code, payload = build_error_payload(unique_err, False)
    assert code == 409 and payload["detail"]["code"] == "CONFLICT"
    assert "duplicate key" not in json.dumps(payload)
    assert "topsecret" not in json.dumps(payload)
    code, payload = build_error_payload(unique_err, True)
    assert "duplicate key" in payload["detail"]["error"]
    assert "topsecret" not in json.dumps(payload)

    assert build_error_payload(asyncpg.ForeignKeyViolationError("fk"), False)[0] == 409
    assert build_error_payload(sqlite3.IntegrityError("UNIQUE constraint failed: x"), False)[0] == 409
    assert build_error_payload(sqlite3.IntegrityError("FOREIGN KEY constraint failed"), False)[0] == 409
    assert build_error_payload(sqlite3.IntegrityError("CHECK constraint failed: x"), False)[0] == 400

    # 400：数据格式/约束
    assert build_error_payload(asyncpg.DataError("bad uuid"), False)[0] == 400
    assert build_error_payload(asyncpg.CheckViolationError("check"), False)[0] == 400

    # 503：连接/执行类数据库异常
    assert build_error_payload(ConnectionError("connection refused"), False)[0] == 503
    assert build_error_payload(asyncpg.InterfaceError("pool closed"), False)[0] == 503
    assert build_error_payload(asyncpg.PostgresError("server error"), False)[0] == 503
    assert build_error_payload(sqlite3.OperationalError("disk I/O error"), False)[0] == 503
    assert build_error_payload(RuntimeError("Database not connected"), False)[0] == 503

    # 500：其他未预期异常；生产通用字符串，DEBUG 带类型与脱敏消息
    class Boom(Exception):
        pass

    code, payload = build_error_payload(Boom("boom password=topsecret"), False)
    assert code == 500
    assert payload == {"detail": "服务器内部错误"}
    assert "topsecret" not in json.dumps(payload)
    code, payload = build_error_payload(Boom("boom password=topsecret"), True)
    assert code == 500
    assert payload["detail"]["type"] == "Boom"
    assert "boom" in payload["detail"]["error"]
    assert "topsecret" not in json.dumps(payload)

    # admin/site_config 复用：生产 500 保持 {"detail": {"message": ...}} 形状
    exc = http_exception_for(Boom("x"), False)
    assert exc.status_code == 500
    assert exc.detail == {"message": "服务器内部错误"}


# ═══════════════ PG：数据库故障 → 503（不吞成 404/空列表） ═══════════════

@pytest.mark.asyncio
async def test_pg_db_failure_returns_503_everywhere(client: AsyncClient, monkeypatch):
    adapter = db_manager.db
    secret_msg = "connection refused host=db.internal password=topsecret"

    async def broken(*args, **kwargs):
        raise ConnectionError(secret_msg)

    for method in ("_fetch", "_fetchrow", "_execute"):
        monkeypatch.setattr(adapter, method, broken)

    sample_id = str(uuid.uuid4())
    get_paths = [
        "/api/posts/",
        f"/api/posts/{sample_id}",
        "/api/posts/slug/no-such-slug",
        "/api/posts/count",
        f"/api/users/{sample_id}",
        "/api/users/by-username/no_such_user",
        "/api/groups/",
        f"/api/groups/{sample_id}",
        "/api/tags/",
        f"/api/tags/{sample_id}",
        "/api/links/",
        f"/api/comments/?post_id={sample_id}",
        f"/api/comments/{sample_id}",
        f"/api/comments/user/{sample_id}",
        f"/api/likes/{sample_id}/status",
        "/api/search/?q=abc",
        "/api/search/suggest?q=a",
        "/api/stats/summary",
    ]
    for path in get_paths:
        response = await client.get(path)
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, (path, response.status_code, response.text)
        body = response.json()
        assert "detail" in body
        assert body["detail"]["code"] == "DATABASE_UNAVAILABLE"
        assert "topsecret" not in response.text, path

    # 登录接口：DB 故障 → 503，不再伪装成用户名/密码错误（401）
    login = await client.post(
        "/api/auth/token", data={"username": "any_user", "password": "any_password"}
    )
    assert login.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, login.text
    assert "topsecret" not in login.text

    # 无认证写接口同样返回 503（而非 401/404）
    like = await client.post(f"/api/likes/{sample_id}")
    assert like.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, like.text

    # 生产模式：503 不携带内部错误文本
    monkeypatch.setattr(get_settings(), "DEBUG_MODE", False)
    prod = await client.get("/api/posts/")
    assert prod.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "detail" in prod.json()
    assert "topsecret" not in prod.text and "db.internal" not in prod.text


# ═══════════════ PG：匿名限流 fail-closed 与原子写入 ═══════════════

@pytest.mark.asyncio
async def test_anonymous_limit_failure_is_503_not_fail_open(client: AsyncClient, monkeypatch):
    uid = _uid()
    username = f"err_{uid}"
    user_id = await _create_user(username)
    post = await db_manager.db.insert(
        "posts",
        {
            "title": f"err post {uid}",
            "slug": f"err-post-{uid}",
            "content": "x",
            "status": "published",
            "author_id": user_id,
        },
    )
    post_id = post["id"]
    try:
        ip = _unique_ip()
        async with _client_with_ip(ip) as anon_client:
            # 1) 限流查询返回失败（success=False）→ 503（不 fail-open 放行）
            async def check_comment_failed(*args, **kwargs):
                return {"success": False, "allowed": False, "message": "", "retry_after": 0, "error": "db down"}

            async def check_like_failed(*args, **kwargs):
                return {"success": False, "allowed": False, "message": "", "error": "db down"}

            with monkeypatch.context() as m:
                m.setattr(db_manager.db, "check_ip_comment_limit", check_comment_failed)
                r = await anon_client.post(
                    "/api/comments",
                    json={"post_id": post_id, "content": "fail closed", "author_name": "匿名"},
                )
                assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
                assert r.json()["detail"]["code"] == "DATABASE_UNAVAILABLE"
            assert (await db_manager.db.count("comments", filters={"post_id": post_id}))["count"] == 0

            with monkeypatch.context() as m:
                m.setattr(db_manager.db, "check_ip_like_limit", check_like_failed)
                r = await anon_client.post(f"/api/likes/{post_id}")
                assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
                assert r.json()["detail"]["code"] == "DATABASE_UNAVAILABLE"
            assert (await db_manager.db.count("likes", filters={"post_id": post_id}))["count"] == 0

            # 2) 限流查询抛连接异常 → 503（同样 fail-closed）
            async def check_comment_exc(*args, **kwargs):
                raise ConnectionError("connection lost")

            with monkeypatch.context() as m:
                m.setattr(db_manager.db, "check_ip_comment_limit", check_comment_exc)
                r = await anon_client.post(
                    "/api/comments",
                    json={"post_id": post_id, "content": "exc", "author_name": "匿名"},
                )
                assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
            assert (await db_manager.db.count("comments", filters={"post_id": post_id}))["count"] == 0

            # 3) 限流通过但写入失败 → 503（事务回滚，不落库）
            async def broken_insert(*args, **kwargs):
                raise ConnectionError("insert failed")

            with monkeypatch.context() as m:
                m.setattr(db_manager.db, "insert", broken_insert)
                r = await anon_client.post(
                    "/api/comments",
                    json={"post_id": post_id, "content": "insert fail", "author_name": "匿名"},
                )
                assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
                r = await anon_client.post(f"/api/likes/{post_id}")
                assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
            assert (await db_manager.db.count("comments", filters={"post_id": post_id}))["count"] == 0
            assert (await db_manager.db.count("likes", filters={"post_id": post_id}))["count"] == 0
    finally:
        await db_manager.db.delete("users", user_id)


# ═══════════════ PG：DEBUG/生产错误体与日志脱敏 ═══════════════

@pytest.mark.asyncio
async def test_debug_vs_prod_error_detail_and_log_redaction(
    client: AsyncClient, monkeypatch, caplog
):
    async def boom_find(*args, **kwargs):
        raise ValueError("boom secret password=topsecret")

    with monkeypatch.context() as m:
        m.setattr(db_manager.db, "find", boom_find)
        # 生产模式：500 通用错误，不泄露异常详情；日志脱敏
        m.setattr(get_settings(), "DEBUG_MODE", False)
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="app.errors"):
            prod = await client.get("/api/posts/?limit=1")
        assert prod.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR, prod.text
        assert prod.json() == {"detail": "服务器内部错误"}
        assert "topsecret" not in prod.text and "boom" not in prod.text
        log_text = "\n".join(r.getMessage() for r in caplog.records)
        if log_text:
            assert "topsecret" not in log_text
            assert "password=***" in log_text

    with monkeypatch.context() as m:
        m.setattr(db_manager.db, "find", boom_find)
        m.setattr(get_settings(), "DEBUG_MODE", True)
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="app.errors"):
            dbg = await client.get("/api/posts/?limit=1")
        assert dbg.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR, dbg.text
        detail = dbg.json()["detail"]
        assert detail["message"] == "服务器内部错误"
        assert detail["type"] == "ValueError"
        assert "boom" in detail["error"]
        assert "topsecret" not in dbg.text
        assert "password=***" in detail["error"]
        log_text = "\n".join(r.getMessage() for r in caplog.records)
        assert "topsecret" not in log_text


# ═══════════════ PG：404 / 409 / 400 与注册并发唯一冲突 ═══════════════

@pytest.mark.asyncio
async def test_not_found_and_http_conflict_mapping(client: AsyncClient, monkeypatch):
    uid = _uid()
    missing_uuid = str(uuid.uuid4())
    # 非法/不存在资源 → 404
    assert (await client.get("/api/posts/non-existent-id")).status_code == 404
    assert (await client.get(f"/api/posts/{missing_uuid}")).status_code == 404
    assert (await client.get("/api/posts/slug/no-such-slug")).status_code == 404
    assert (await client.get(f"/api/tags/{missing_uuid}")).status_code == 404
    assert (await client.get(f"/api/groups/{missing_uuid}")).status_code == 404
    assert (await client.get(f"/api/comments/{missing_uuid}")).status_code == 404
    assert (await client.get(f"/api/users/{missing_uuid}")).status_code == 404
    assert (await client.get("/api/users/by-username/no_such_user_zzz")).status_code == 404
    assert (await client.get(f"/api/comments/user/{missing_uuid}")).status_code == 404
    assert (await client.get("/api/comments/user/not-a-uuid")).status_code == 404
    assert (await client.post(f"/api/likes/{missing_uuid}")).status_code == 404
    assert (await client.delete(f"/api/likes/{missing_uuid}")).status_code == 400
    assert (
        await client.delete(f"/api/likes/{missing_uuid}", headers={"X-Anonymous-Token": "tok"})
    ).status_code == 404

    username = f"conflict_{uid}"
    user_id = await _create_user(username)
    headers = await _login(client, username)
    try:
        # 唯一/FK 冲突 → 409；数据格式异常 → 400；生产不泄露内部细节
        async def raise_unique(*args, **kwargs):
            raise asyncpg.UniqueViolationError("duplicate key secret=topsecret")

        async def raise_fk(*args, **kwargs):
            raise asyncpg.ForeignKeyViolationError("fk violation")

        async def raise_data(*args, **kwargs):
            raise asyncpg.DataError("invalid input syntax secret=topsecret")

        with monkeypatch.context() as m:
            m.setattr(db_manager.db, "insert", raise_unique)
            r = await client.post("/api/tags/", json={"name": f"t_{uid}"}, headers=headers)
            assert r.status_code == status.HTTP_409_CONFLICT, r.text
            assert r.json()["detail"]["code"] == "CONFLICT"
            assert "topsecret" not in r.text

        with monkeypatch.context() as m:
            m.setattr(db_manager.db, "insert", raise_fk)
            r = await client.post("/api/tags/", json={"name": f"t_{uid}"}, headers=headers)
            assert r.status_code == status.HTTP_409_CONFLICT, r.text
            assert r.json()["detail"]["code"] == "FOREIGN_KEY_CONFLICT"

        with monkeypatch.context() as m:
            m.setattr(get_settings(), "DEBUG_MODE", False)
            m.setattr(db_manager.db, "insert", raise_unique)
            r = await client.post("/api/tags/", json={"name": f"t_{uid}"}, headers=headers)
            assert r.status_code == status.HTTP_409_CONFLICT, r.text
            assert "error" not in r.json()["detail"]
            assert "topsecret" not in r.text

        with monkeypatch.context() as m:
            m.setattr(db_manager.db, "insert", raise_data)
            r = await client.post("/api/tags/", json={"name": f"t_{uid}"}, headers=headers)
            assert r.status_code == status.HTTP_400_BAD_REQUEST, r.text
            assert r.json()["detail"]["code"] == "INVALID_PARAMETER"
    finally:
        await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_register_concurrent_duplicate_returns_409(client: AsyncClient, monkeypatch):
    uid = _uid()
    admin_username = f"regadmin_{uid}"
    admin_id = await _create_user(admin_username, is_superuser=True)
    headers = await _login(client, admin_username)
    target_username = f"race_{uid}"
    payload = {
        "username": target_username,
        "email": f"{target_username}@example.com",
        "password": "RacePass123!",
    }
    barrier = threading.Barrier(2, timeout=10)

    def barrier_hash(password: str) -> str:
        # 让两个并发注册请求都通过“先查重”后再一起写入，确定性触发唯一约束竞争
        barrier.wait()
        return "x" * 60

    try:
        with monkeypatch.context() as m:
            m.setattr("app.routers.auth.hash_password", barrier_hash)
            responses = await asyncio.gather(
                client.post("/api/auth/register", json=payload, headers=headers),
                client.post("/api/auth/register", json=payload, headers=headers),
            )
        codes = sorted(r.status_code for r in responses)
        assert codes == [status.HTTP_201_CREATED, status.HTTP_409_CONFLICT], [
            (r.status_code, r.text) for r in responses
        ]
        conflict = next(r for r in responses if r.status_code == status.HTTP_409_CONFLICT)
        assert conflict.json()["detail"] in ("用户名已存在", "邮箱已被注册")
        found = await db_manager.db.find("users", filters={"username": target_username}, limit=5)
        assert len(found.get("data", [])) == 1
    finally:
        found = await db_manager.db.find("users", filters={"username": target_username}, limit=5)
        for row in found.get("data", []):
            await db_manager.db.delete("users", row["id"])
        await db_manager.db.delete("users", admin_id)


# ═══════════════ DB 未初始化：列表空兜底 vs 业务接口 503 ═══════════════

@pytest.mark.asyncio
async def test_db_not_initialized_empty_list_fallback(client: AsyncClient):
    original = db_manager._biz_adapter
    db_manager._biz_adapter = None
    try:
        for path in ("/api/groups/", "/api/tags/", "/api/links/"):
            r = await client.get(path)
            assert r.status_code == status.HTTP_200_OK and r.json() == [], (path, r.text)
        r = await client.get("/api/comments/", params={"post_id": "x"})
        assert r.status_code == status.HTTP_200_OK and r.json() == {"total": 0, "comments": []}
        r = await client.get("/api/comments/user/some-user-id")
        assert r.status_code == status.HTTP_200_OK and r.json() == []
        # 文章列表没有空列表兜底：DB 未初始化 → 503
        r = await client.get("/api/posts/")
        assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    finally:
        db_manager._biz_adapter = original


# ═══════════════ SQLite 代表性错误语义 ═══════════════

@pytest.mark.asyncio
async def test_sqlite_error_semantics_representative(client: AsyncClient, tmp_path):
    sqlite_adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'err.db'}")
    await sqlite_adapter.connect()
    await sqlite_adapter.init_schema()
    original = db_manager._biz_adapter
    db_manager._biz_adapter = sqlite_adapter
    try:
        uid = _uid()
        user = await sqlite_adapter.insert(
            "users",
            {
                "username": f"sq_err_{uid}",
                "hashed_password": "x",
                "is_active": True,
            },
        )
        post = await sqlite_adapter.insert(
            "posts",
            {
                "title": f"sq err {uid}",
                "slug": f"sq-err-{uid}",
                "content": "x",
                "status": "published",
                "author_id": user["id"],
            },
        )
        post_id = post["id"]

        # 非法/不存在资源 → 404
        missing = str(uuid.uuid4())
        assert (await client.get(f"/api/posts/{missing}")).status_code == 404
        assert (await client.get(f"/api/tags/{missing}")).status_code == 404
        assert (await client.get(f"/api/comments/{missing}")).status_code == 404
        assert (await client.post(f"/api/likes/{missing}")).status_code == 404

        # 数据库故障 → 503（不伪装成 404/空列表）
        async def broken(*args, **kwargs):
            raise ConnectionError("sqlite connection lost password=topsecret")

        with pytest.MonkeyPatch.context() as m:
            m.setattr(sqlite_adapter, "_fetchrow", broken)
            m.setattr(sqlite_adapter, "_fetch", broken)
            r = await client.get("/api/posts/")
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
            assert r.json()["detail"]["code"] == "DATABASE_UNAVAILABLE"
            assert "topsecret" not in r.text
            r = await client.get(f"/api/posts/{post_id}")
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
            r = await client.get("/api/groups/")
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
            r = await client.get("/api/links/")
            assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text

        # 匿名评论限流查询失败 → 503（fail-closed，不落库）
        async def check_failed(*args, **kwargs):
            return {"success": False, "allowed": False, "message": "", "retry_after": 0, "error": "db down"}

        ip = _unique_ip()
        async with _client_with_ip(ip) as anon_client:
            with pytest.MonkeyPatch.context() as m:
                m.setattr(sqlite_adapter, "check_ip_comment_limit", check_failed)
                r = await anon_client.post(
                    "/api/comments",
                    json={"post_id": post_id, "content": "fail closed sqlite", "author_name": "匿名"},
                )
                assert r.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, r.text
        assert (await sqlite_adapter.count("comments", filters={"post_id": post_id}))["count"] == 0
    finally:
        db_manager._biz_adapter = original
        await sqlite_adapter.disconnect()

# ═══════════════ 事务块内业务异常原样传播（PG/SQLite 对齐） ═══════════════

@pytest.mark.asyncio
async def test_pg_transaction_body_exceptions_propagate_and_rollback(client: AsyncClient, monkeypatch):
    """PG 事务：块内 RuntimeError/ValueError 原样传播（回滚生效，HTTP 路径 500）；连接/BEGIN/COMMIT 失败仍 503"""
    db = db_manager.db
    uid = _uid()
    username = f"txtest_{uid}"
    user_id = await _create_user(username)
    headers = await _login(client, username)
    try:
        # 1) 适配器层：RuntimeError / ValueError 原样抛出，不被包装成 DatabaseUnavailableError，且回滚
        for exc_cls in (RuntimeError, ValueError):
            slug = f"tx-{uid}-{uuid.uuid4().hex[:6]}"
            with pytest.raises(exc_cls) as excinfo:
                async with db.transaction():
                    await db.insert(
                        "posts",
                        {
                            "title": f"tx {slug}",
                            "slug": slug,
                            "content": "x",
                            "status": "draft",
                            "author_id": user_id,
                        },
                    )
                    raise exc_cls("business invariant")
            assert type(excinfo.value) is exc_cls
            assert not isinstance(excinfo.value, DatabaseUnavailableError)
            assert (await db.find("posts", filters={"slug": slug}))["data"] == []

        # 块内连接类异常同样原样抛出（由全局错误映射决定 503），且回滚
        slug = f"tx-conn-{uid}-{uuid.uuid4().hex[:6]}"
        with pytest.raises(ConnectionError) as conn_exc:
            async with db.transaction():
                await db.insert(
                    "posts",
                    {
                        "title": f"tx {slug}",
                        "slug": slug,
                        "content": "x",
                        "status": "draft",
                        "author_id": user_id,
                    },
                )
                raise ConnectionError("injected body connection error")
        assert type(conn_exc.value) is ConnectionError
        assert (await db.find("posts", filters={"slug": slug}))["data"] == []

        # 2) HTTP 路径：事务块内 RuntimeError / ValueError → 500（不是 503），且文章/标签都回滚
        for exc_cls in (RuntimeError, ValueError):
            tag_name = f"txtag_{uid}_{uuid.uuid4().hex[:4]}"
            title = f"tx http {exc_cls.__name__} {uid}"
            with monkeypatch.context() as m:
                async def boom(*args, _exc=exc_cls, **kwargs):
                    raise _exc("business invariant inside request")

                m.setattr(db, "add_post_tag", boom)
                r = await client.post(
                    "/api/posts/",
                    json={
                        "title": title,
                        "content": "x",
                        "status": "draft",
                        "tags": [tag_name],
                    },
                    headers=headers,
                )
                assert r.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR, r.text
                detail = r.json()["detail"]
                assert detail["type"] == exc_cls.__name__
                assert detail["message"] == "服务器内部错误"
            assert (await db.find("posts", filters={"title": title}))["data"] == []
            assert (await db.find("tags", filters={"name": tag_name}))["data"] == []

        # 3) 获取连接 / BEGIN / COMMIT 自身失败 → 包装为 DatabaseUnavailableError(503)
        class BrokenPoolAcquire:
            async def acquire(self):
                raise ConnectionError("pool acquire failed")

        with monkeypatch.context() as m:
            m.setattr(db, "_pool", BrokenPoolAcquire())
            with pytest.raises(DatabaseUnavailableError) as excinfo:
                async with db.transaction():
                    pass
            assert excinfo.value.status_code == 503

        class BrokenTxStart:
            async def start(self):
                raise ConnectionError("begin failed")

            async def rollback(self):
                pass

            async def commit(self):
                pass

        class BrokenConnStart:
            def transaction(self):
                return BrokenTxStart()

        class BrokenPoolStart:
            async def acquire(self):
                return BrokenConnStart()

            async def release(self, conn):
                pass

        with monkeypatch.context() as m:
            m.setattr(db, "_pool", BrokenPoolStart())
            with pytest.raises(DatabaseUnavailableError) as excinfo:
                async with db.transaction():
                    pass
            assert excinfo.value.status_code == 503

        class BrokenTxCommit:
            async def start(self):
                pass

            async def rollback(self):
                pass

            async def commit(self):
                raise ConnectionError("commit failed")

        class BrokenConnCommit:
            def transaction(self):
                return BrokenTxCommit()

        class BrokenPoolCommit:
            async def acquire(self):
                return BrokenConnCommit()

            async def release(self, conn):
                pass

        with monkeypatch.context() as m:
            m.setattr(db, "_pool", BrokenPoolCommit())
            with pytest.raises(DatabaseUnavailableError) as excinfo:
                async with db.transaction():
                    pass
            assert excinfo.value.status_code == 503
    finally:
        await db.delete("users", user_id)


@pytest.mark.asyncio
async def test_sqlite_transaction_body_exceptions_propagate(tmp_path):
    """SQLite 事务：块内 RuntimeError/ValueError 原样传播并回滚（与 PG 对齐）"""
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'tx_body.db'}")
    await adapter.connect()
    try:
        await adapter.init_schema()
        user = await adapter.insert("users", {"username": "sq_tx_user", "hashed_password": "x"})
        for exc_cls in (RuntimeError, ValueError):
            slug = f"sq-tx-{uuid.uuid4().hex[:8]}"
            with pytest.raises(exc_cls) as excinfo:
                async with adapter.transaction():
                    await adapter.insert(
                        "posts",
                        {
                            "title": f"sq tx {slug}",
                            "slug": slug,
                            "content": "x",
                            "status": "draft",
                            "author_id": user["id"],
                        },
                    )
                    raise exc_cls("business invariant")
            assert type(excinfo.value) is exc_cls
            assert not isinstance(excinfo.value, DatabaseUnavailableError)
            assert (await adapter.find("posts", filters={"slug": slug}))["data"] == []
    finally:
        await adapter.disconnect()
