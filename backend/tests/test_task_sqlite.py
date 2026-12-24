"""
任务板 SQLite 业务库方言测试

覆盖：
- SQLite schema 初始化包含 tasks / task_schedules 与索引；旧库（缺这两张表）幂等补建
- DatabaseInitializer.full_init 对 SQLite 完整建库建表（含任务板表）
- 切到 SQLite 业务库后经 HTTP 走通核心流程：权限、列表 scope、接取/并发、进度、
  完成校验（失败零变更 + 草稿自动发布）、排程 CRUD、调度器 once/periodic/unique
- SQLite 下业务库不可用返回 503
"""
import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.config_db import DatabaseConfig, DatabaseType
from app.db_initializer import REQUIRED_TABLES, DatabaseInitializer
from app.db_manager import db_manager
from app.main import app
from app.task_scheduler import TaskScheduler
from app.utils.security import hash_password
from tests.task_helpers import (
    as_dt,
    cleanup_groups,
    create_group,
    create_post,
    fetch_post_row,
    fetch_schedule_row,
    fetch_task_row,
    future_time,
    reason_codes,
    schedule_payload,
    task_payload,
)

UTC = timezone.utc
PASSWORD = "sqlite-task-pass-123"


def _dsn(path) -> str:
    return f"sqlite+aiosqlite:///{path}"


@pytest.mark.asyncio
async def test_sqlite_task_board_schema_and_legacy_upgrade(tmp_path):
    adapter = SQLiteBizAdapter(_dsn(tmp_path / "schema.db"))
    await adapter.connect()
    try:
        await adapter.init_schema()
        await adapter.init_schema()  # 幂等
        tables = {row["name"] for row in await adapter._fetch("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"tasks", "task_schedules"} <= tables
        indexes = {row["name"] for row in await adapter._fetch("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {
            "idx_tasks_status",
            "idx_tasks_schedule_id",
            "idx_tasks_claimer_id",
            "idx_tasks_publisher_id",
            "idx_tasks_created_at",
            "idx_task_schedules_enabled_next",
            "idx_task_schedules_kind",
            "idx_task_schedules_created_at",
        } <= indexes
        assert {"tasks", "task_schedules"} <= set(REQUIRED_TABLES)

        # 模拟旧库：任务板表不存在时再次初始化即可补建，其余数据保留
        admin = (await adapter.insert("users", {"username": "legacy_admin", "hashed_password": "x", "user_type": "user", "is_superuser": True}))["data"]
        post = (await adapter.insert("posts", {"title": "旧文章", "slug": "legacy-post", "content": "x", "status": "published", "author_id": admin["id"]}))["data"]
        await adapter._execute("DROP TABLE tasks")
        await adapter._execute("DROP TABLE task_schedules")
        await adapter.init_schema()
        tables2 = {row["name"] for row in await adapter._fetch("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"tasks", "task_schedules"} <= tables2
        assert (await adapter.get("posts", post["id"]))["data"]["title"] == "旧文章"

        now = datetime.now(UTC)
        created = await adapter.insert_task(
            {
                "id": str(uuid4()),
                "title": "SQLite 任务",
                "description": "描述",
                "publisher_id": admin["id"],
                "target_group_id": None,
                "target_tags": ["甲", "乙"],
                "target_post_count": 2,
                "post_requirements": [{"title": "首篇", "tags": ["甲"]}],
                "allowed_user_ids": [],
                "status": "open",
                "progress": "",
                "claimer_id": None,
                "submitted_post_ids": [],
                "schedule_id": None,
                "created_at": now,
                "updated_at": now,
                "claimed_at": None,
                "completed_at": None,
                "cancelled_at": None,
            }
        )
        assert created["target_tags"] == ["甲", "乙"]
        assert created["post_requirements"] == [{"title": "首篇", "tags": ["甲"]}]
        assert created["created_at"] == now
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_sqlite_database_initializer_creates_task_board_tables(tmp_path):
    db_path = tmp_path / "init_biz.db"
    config = DatabaseConfig(name="sqlite_init_task", db_type=DatabaseType.SQLITE, database=str(db_path))
    initializer = DatabaseInitializer(config)
    result = await initializer.full_init()
    assert result["success"] is True and result["ready"] is True, result
    tables_status = await initializer.check_tables_exist()
    assert tables_status.get("tasks") is True and tables_status.get("task_schedules") is True
    conn = sqlite3.connect(db_path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert {"tasks", "task_schedules"} <= tables


@pytest_asyncio.fixture
async def sqlite_env(client, tmp_path):
    """把全局业务库适配器临时切换为独立 SQLite 文件库"""
    sqlite_adapter = SQLiteBizAdapter(_dsn(tmp_path / "api.db"))
    await sqlite_adapter.connect()
    await sqlite_adapter.init_schema()
    original = db_manager._biz_adapter
    db_manager._biz_adapter = sqlite_adapter
    registry: list[str] = []
    try:
        yield sqlite_adapter, registry
    finally:
        await cleanup_groups(registry)
        db_manager._biz_adapter = original
        await sqlite_adapter.disconnect()


async def _make_account(client: AsyncClient, adapter: SQLiteBizAdapter, username: str, **extra) -> dict:
    data = {
        "username": username,
        "email": f"{username}@example.com",
        "hashed_password": await asyncio.to_thread(hash_password, PASSWORD),
        "is_active": True,
        "is_superuser": False,
        "user_type": "user",
    }
    data.update(extra)
    created = await adapter.insert("users", data)
    assert created.get("success"), created
    login = await client.post("/api/auth/token", data={"username": username, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return {
        "id": str(created["data"]["id"]),
        "username": username,
        "headers": {"Authorization": f"Bearer {login.json()['access_token']}"},
    }


@pytest.mark.asyncio
async def test_sqlite_api_flow_task_lifecycle_and_scheduler(client: AsyncClient, sqlite_env):
    adapter, groups = sqlite_env
    admin = await _make_account(client, adapter, "sq_admin", is_superuser=True)
    agent = await _make_account(client, adapter, "sq_agent", user_type="agent", display_name="SQLite助手")
    agent2 = await _make_account(client, adapter, "sq_agent2", user_type="agent")
    human = await _make_account(client, adapter, "sq_human")
    group_id = await create_group(adapter, groups)
    other_group = await create_group(adapter, groups)

    # 发布任务
    payload = task_payload(
        title="SQLite 任务",
        target_group_id=group_id,
        target_tags=["公共"],
        target_post_count=1,
        post_requirements=[{"title": "SQLite 首篇", "tags": ["甲"]}],
        allowed_user_ids=[agent["id"]],
    )
    created = await client.post("/api/admin/tasks", json=payload, headers=admin["headers"])
    assert created.status_code == 201, created.text
    task = created.json()
    assert task["target_group_id"] == group_id

    # 查询 scope（SQLite JSON 数组匹配）
    claimable_agent = await client.get("/api/tasks", params={"scope": "claimable"}, headers=agent["headers"])
    assert [t["id"] for t in claimable_agent.json()["items"]] == [task["id"]]
    claimable_agent2 = await client.get("/api/tasks", params={"scope": "claimable"}, headers=agent2["headers"])
    assert claimable_agent2.json()["total"] == 0
    unclaimed_human = await client.get("/api/tasks", params={"scope": "unclaimed"}, headers=human["headers"])
    assert [t["id"] for t in unclaimed_human.json()["items"]] == [task["id"]]

    # 角色限制与接取
    assert (await client.post(f"/api/tasks/{task['id']}/claim", headers=human["headers"])).status_code == 403
    assert (await client.post(f"/api/tasks/{task['id']}/claim", headers=agent2["headers"])).status_code == 403
    claimed = await client.post(f"/api/tasks/{task['id']}/claim", headers=agent["headers"])
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["status"] == "in_progress"
    assert claimed.json()["claimer_name"] == "SQLite助手"
    assert (await client.post(f"/api/tasks/{task['id']}/claim", headers=agent["headers"])).status_code == 409

    # 进度
    progress = await client.patch(
        f"/api/tasks/{task['id']}/progress", json={"progress": "SQLite 进度"}, headers=agent["headers"]
    )
    assert progress.status_code == 200 and progress.json()["progress"] == "SQLite 进度"
    assert (
        await client.patch(f"/api/tasks/{task['id']}/progress", json={"progress": "x"}, headers=agent2["headers"])
    ).status_code == 403

    # 完成失败：分组不符 + 缺公共标签 + 单篇要求未满足（失败零变更）
    bad_post = await create_post(
        adapter, author_id=agent["id"], title="SQLite 首篇", status="draft", group_id=other_group, tags=["甲"]
    )
    rejected = await client.post(
        f"/api/tasks/{task['id']}/complete", json={"post_ids": [bad_post]}, headers=agent["headers"]
    )
    assert rejected.status_code == 400, rejected.text
    assert reason_codes(rejected.json()) == [
        "GROUP_MISMATCH",
        "MISSING_GLOBAL_TAG",
        "REQUIREMENT_UNMATCHED",
    ]
    assert (await fetch_post_row(adapter, bad_post))["status"] == "draft"

    # 完成成功：草稿自动发布、任务置 completed
    good_post = await create_post(
        adapter, author_id=agent["id"], title=" SQLite 首篇 ", status="draft", group_id=group_id, tags=["公共", "甲"]
    )
    done = await client.post(
        f"/api/tasks/{task['id']}/complete", json={"post_ids": [good_post]}, headers=agent["headers"]
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["status"] == "completed" and body["submitted_post_ids"] == [good_post]
    assert body["progress"] == "SQLite 进度"
    good_after = await fetch_post_row(adapter, good_post)
    assert good_after["status"] == "published" and good_after["published_at"] is not None
    assert (await fetch_post_row(adapter, bad_post))["status"] == "draft"

    # 并发接取：仅一个成功
    concurrent_task = await client.post(
        "/api/admin/tasks", json=task_payload(title="SQLite 并发任务"), headers=admin["headers"]
    )
    concurrent_id = concurrent_task.json()["id"]
    transport_a = ASGITransport(app=app)
    transport_b = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport_a, base_url="http://test") as ac1,
        AsyncClient(transport=transport_b, base_url="http://test") as ac2,
    ):
        r1, r2 = await asyncio.gather(
            ac1.post(f"/api/tasks/{concurrent_id}/claim", headers=agent["headers"]),
            ac2.post(f"/api/tasks/{concurrent_id}/claim", headers=agent2["headers"]),
        )
    assert sorted(r.status_code for r in (r1, r2)) == [200, 409], (r1.text, r2.text)
    row = await fetch_task_row(adapter, concurrent_id)
    assert row["status"] == "in_progress" and row["claimer_id"] in (agent["id"], agent2["id"])

    # 排程 once + 调度器触发（SQLite 时间文本比较）
    run_at = future_time(2).replace(microsecond=0)
    schedule_resp = await client.post(
        "/api/admin/task-schedules",
        json=schedule_payload(
            run_at,
            title="SQLite 定时任务",
            target_post_count=0,
            allowed_user_ids=[agent["id"]],
        ),
        headers=admin["headers"],
    )
    assert schedule_resp.status_code == 201, schedule_resp.text
    schedule = schedule_resp.json()
    assert as_dt(schedule["next_run_at"]) == run_at
    early = await TaskScheduler().run_once(now=run_at - timedelta(seconds=1))
    assert early["created"] == 0
    fired = await TaskScheduler().run_once(now=run_at)
    assert fired["created"] >= 1 and fired["errors"] == 0
    schedule_row = await fetch_schedule_row(adapter, schedule["id"])
    assert schedule_row["enabled"] is False and schedule_row["next_run_at"] is None
    assert schedule_row["last_result"] == "created"
    generated = await fetch_task_row(adapter, schedule_row["last_task_id"])
    assert generated["schedule_id"] == schedule["id"] and generated["title"] == "SQLite 定时任务"

    # 已生成任务的排程不可删；生成任务不可删但可取消
    assert (await client.delete(f"/api/admin/task-schedules/{schedule['id']}", headers=admin["headers"])).status_code == 409
    assert (await client.delete(f"/api/admin/tasks/{generated['id']}", headers=admin["headers"])).status_code == 409
    cancelled = await client.post(f"/api/admin/tasks/{generated['id']}/cancel", headers=admin["headers"])
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"

    # 排程 periodic + unique：未完成时跳过并推进；完成后再创建
    anchor = future_time(3).replace(microsecond=0)
    periodic_resp = await client.post(
        "/api/admin/task-schedules",
        json=schedule_payload(
            anchor,
            kind="periodic",
            interval=1,
            unit="hour",
            unique=True,
            title="SQLite 周期任务",
            target_post_count=0,
            allowed_user_ids=[agent["id"]],
        ),
        headers=admin["headers"],
    )
    assert periodic_resp.status_code == 201, periodic_resp.text
    periodic = periodic_resp.json()
    summary = await TaskScheduler().run_once(now=anchor)
    assert summary["created"] >= 1
    p_row = await fetch_schedule_row(adapter, periodic["id"])
    first_id = p_row["last_task_id"]
    assert as_dt(p_row["next_run_at"]) == anchor + timedelta(hours=1)

    skipped = await TaskScheduler().run_once(now=anchor + timedelta(hours=1))
    assert skipped["skipped_unique"] >= 1 and skipped["created"] == 0
    p_row2 = await fetch_schedule_row(adapter, periodic["id"])
    assert p_row2["last_result"] == "skipped_unique" and p_row2["last_task_id"] == first_id
    assert as_dt(p_row2["next_run_at"]) == anchor + timedelta(hours=2)

    # 接取并完成该周期任务（0 篇）→ 下一周期再创建
    assert (await client.post(f"/api/tasks/{first_id}/claim", headers=agent["headers"])).status_code == 200
    done_periodic = await client.post(
        f"/api/tasks/{first_id}/complete", json={"post_ids": []}, headers=agent["headers"]
    )
    assert done_periodic.status_code == 200, done_periodic.text
    created_again = await TaskScheduler().run_once(now=anchor + timedelta(hours=2))
    assert created_again["created"] >= 1
    p_row3 = await fetch_schedule_row(adapter, periodic["id"])
    assert p_row3["last_result"] == "created" and p_row3["last_task_id"] != first_id
    assert as_dt(p_row3["next_run_at"]) == anchor + timedelta(hours=3)

    # 排程列表筛选与更新（周期可随时编辑，next_run_at 重算）
    listed = await client.get(
        "/api/admin/task-schedules", params={"kind": "periodic", "enabled": "true"}, headers=admin["headers"]
    )
    assert any(item["id"] == periodic["id"] for item in listed.json()["items"])
    new_anchor = future_time(6).replace(microsecond=0)
    updated = await client.put(
        f"/api/admin/task-schedules/{periodic['id']}",
        json=schedule_payload(
            new_anchor, kind="periodic", interval=2, unit="hour", title="SQLite 周期任务 2", target_post_count=0
        ),
        headers=admin["headers"],
    )
    assert updated.status_code == 200, updated.text
    assert as_dt(updated.json()["next_run_at"]) == new_anchor
    assert updated.json()["last_result"] == "created"

    # SQLite 下业务库不可用 → 503
    db_manager._biz_adapter = None
    try:
        unavailable = await client.get("/api/tasks", headers=agent["headers"])
        assert unavailable.status_code == 503, unavailable.text
        assert unavailable.json()["detail"]["code"] == "DATABASE_UNAVAILABLE"
    finally:
        db_manager._biz_adapter = adapter


@pytest.mark.asyncio
async def test_sqlite_assignable_users_and_update_delete(client: AsyncClient, sqlite_env):
    adapter, _ = sqlite_env
    admin = await _make_account(client, adapter, "sq2_admin", is_superuser=True)
    agent = await _make_account(client, adapter, "sq2_agent", user_type="agent")
    human = await _make_account(client, adapter, "sq2_human")

    users = await client.get("/api/admin/tasks/assignable-users", headers=admin["headers"])
    assert users.status_code == 200, users.text
    names = [item["username"] for item in users.json()["items"]]
    assert names == sorted(names)
    assert "sq2_agent" in names and "sq2_human" not in names

    # 创建/编辑/删除普通任务与排程基础规则
    task = (
        await client.post(
            "/api/admin/tasks",
            json=task_payload(title="可编辑", allowed_user_ids=[agent["id"]]),
            headers=admin["headers"],
        )
    ).json()
    updated = await client.put(
        f"/api/admin/tasks/{task['id']}",
        json=task_payload(title="已编辑", allowed_user_ids=[agent["id"]]),
        headers=admin["headers"],
    )
    assert updated.status_code == 200 and updated.json()["title"] == "已编辑", updated.text
    deleted = await client.delete(f"/api/admin/tasks/{task['id']}", headers=admin["headers"])
    assert deleted.status_code == 204 and deleted.content == b""

    run_at = future_time(1).replace(microsecond=0)
    schedule = (
        await client.post(
            "/api/admin/task-schedules", json=schedule_payload(run_at), headers=admin["headers"]
        )
    ).json()
    disabled = await client.put(
        f"/api/admin/task-schedules/{schedule['id']}",
        json=schedule_payload(run_at, enabled=False),
        headers=admin["headers"],
    )
    assert disabled.status_code == 200 and disabled.json()["next_run_at"] is None
    removed = await client.delete(f"/api/admin/task-schedules/{schedule['id']}", headers=admin["headers"])
    assert removed.status_code == 204 and removed.content == b""
    assert (await client.get(f"/api/admin/task-schedules/{schedule['id']}", headers=admin["headers"])).status_code == 404


@pytest.mark.asyncio
async def test_sqlite_schedule_status_filters_and_published_once_republish(
    client: AsyncClient, sqlite_env
):
    """SQLite 方言：status 过滤（与 kind/enabled 交集）与已发布 once 再次发布"""
    adapter, _ = sqlite_env
    admin = await _make_account(client, adapter, "sq3_admin", is_superuser=True)
    base = future_time(2).replace(microsecond=0)

    async def create(payload: dict) -> dict:
        response = await client.post(
            "/api/admin/task-schedules", json=payload, headers=admin["headers"]
        )
        assert response.status_code == 201, response.text
        return response.json()

    async def query(**params) -> dict:
        response = await client.get(
            "/api/admin/task-schedules",
            params={"limit": 100, **params},
            headers=admin["headers"],
        )
        assert response.status_code == 200, (params, response.text)
        return response.json()

    once_published = await create(schedule_payload(base, title="SQLite 待发布 once"))
    assert (await TaskScheduler().run_once(now=base))["created"] >= 1
    published_row = await fetch_schedule_row(adapter, once_published["id"])
    assert published_row["enabled"] is False and published_row["last_run_at"] is not None
    first_task_id = published_row["last_task_id"]

    # 已发布 once 更新约束（SQLite 路径）
    past = datetime.now(UTC) - timedelta(minutes=5)
    kind_rejected = await client.put(
        f"/api/admin/task-schedules/{once_published['id']}",
        json=schedule_payload(
            future_time(5), kind="periodic", interval=1, unit="hour", title="改周期"
        ),
        headers=admin["headers"],
    )
    assert kind_rejected.status_code == 409, kind_rejected.text
    assert "已发布的一次性定时任务不能改为周期任务" in kind_rejected.json()["detail"]
    enabled_rejected = await client.put(
        f"/api/admin/task-schedules/{once_published['id']}",
        json=schedule_payload(future_time(5), title="想停用", enabled=False),
        headers=admin["headers"],
    )
    assert enabled_rejected.status_code == 400, enabled_rejected.text
    assert "必须保持启用" in enabled_rejected.json()["detail"]
    run_at_rejected = await client.put(
        f"/api/admin/task-schedules/{once_published['id']}",
        json=schedule_payload(past, title="过去时间"),
        headers=admin["headers"],
    )
    assert run_at_rejected.status_code == 400, run_at_rejected.text
    assert "晚于当前时间" in run_at_rejected.json()["detail"]

    # 再次发布：enabled=true/next_run_at=run_at，保留 last_run_at/last_task_id/last_result
    republish_at = base + timedelta(hours=1)
    republished = await client.put(
        f"/api/admin/task-schedules/{once_published['id']}",
        json=schedule_payload(republish_at, title="SQLite 再次发布"),
        headers=admin["headers"],
    )
    assert republished.status_code == 200, republished.text
    republished_body = republished.json()
    assert republished_body["enabled"] is True
    assert as_dt(republished_body["run_at"]) == republish_at
    assert as_dt(republished_body["next_run_at"]) == republish_at
    assert as_dt(republished_body["last_run_at"]) == base
    assert republished_body["last_task_id"] == first_task_id
    assert republished_body["last_result"] == "created"
    assert once_published["id"] not in {
        item["id"] for item in (await query(status="published"))["items"]
    }
    assert once_published["id"] in {
        item["id"] for item in (await query(status="enabled"))["items"]
    }

    # 到点再次触发：新任务按新模板创建，排程回“已发布”
    assert (await TaskScheduler().run_once(now=republish_at))["created"] >= 1
    row2 = await fetch_schedule_row(adapter, once_published["id"])
    assert row2["enabled"] is False and row2["next_run_at"] is None
    assert as_dt(row2["last_run_at"]) == republish_at
    assert row2["last_task_id"] != first_task_id and row2["last_result"] == "created"
    second_task = await fetch_task_row(adapter, row2["last_task_id"])
    assert second_task["title"] == "SQLite 再次发布"
    assert second_task["schedule_id"] == once_published["id"]
    assert first_task_id == (await fetch_task_row(adapter, first_task_id))["id"]
    assert await adapter.count_tasks_by_schedule(once_published["id"]) == 2

    # 其他状态样本（启用中的排程触发时间都安排在本次调度之后，避免被一并触发）
    once_enabled = await create(
        schedule_payload(base + timedelta(hours=10), title="SQLite 启用 once")
    )
    once_disabled = await create(
        schedule_payload(base + timedelta(hours=3), title="SQLite 停用 once", enabled=False)
    )
    periodic_enabled = await create(
        schedule_payload(
            base + timedelta(hours=11),
            kind="periodic",
            interval=1,
            unit="hour",
            title="SQLite 启用周期",
        )
    )
    periodic_disabled = await create(
        schedule_payload(
            base + timedelta(hours=5),
            kind="periodic",
            interval=1,
            unit="day",
            title="SQLite 停用周期",
            enabled=False,
        )
    )
    periodic_triggered = await create(
        schedule_payload(
            base + timedelta(hours=6),
            kind="periodic",
            interval=1,
            unit="hour",
            title="SQLite 触发后停用周期",
        )
    )
    assert (await TaskScheduler().run_once(now=base + timedelta(hours=6)))["created"] >= 1
    disabled_periodic = await client.put(
        f"/api/admin/task-schedules/{periodic_triggered['id']}",
        json=schedule_payload(
            base + timedelta(hours=6),
            kind="periodic",
            interval=1,
            unit="hour",
            title="SQLite 触发后停用周期",
            enabled=False,
        ),
        headers=admin["headers"],
    )
    assert disabled_periodic.status_code == 200, disabled_periodic.text
    assert disabled_periodic.json()["last_run_at"] is not None

    def ids(body: dict) -> set:
        return {item["id"] for item in body["items"]}

    expected_all = {
        once_published["id"],
        once_enabled["id"],
        once_disabled["id"],
        periodic_enabled["id"],
        periodic_disabled["id"],
        periodic_triggered["id"],
    }
    assert ids(await query()) == expected_all
    assert ids(await query(status="all")) == expected_all
    assert ids(await query(status="enabled")) == {once_enabled["id"], periodic_enabled["id"]}
    assert ids(await query(status="published")) == {once_published["id"]}
    assert ids(await query(status="disabled")) == {
        once_disabled["id"],
        periodic_disabled["id"],
        periodic_triggered["id"],
    }
    assert ids(await query(kind="once", status="published")) == {once_published["id"]}
    assert ids(await query(kind="once", status="enabled")) == {once_enabled["id"]}
    assert ids(await query(kind="once", status="disabled")) == {once_disabled["id"]}
    assert ids(await query(kind="periodic", status="enabled")) == {periodic_enabled["id"]}
    assert ids(await query(kind="periodic", status="disabled")) == {
        periodic_disabled["id"],
        periodic_triggered["id"],
    }
    periodic_published = await query(kind="periodic", status="published")
    assert periodic_published["items"] == [] and periodic_published["total"] == 0
    enabled_published = await query(enabled="true", status="published")
    assert enabled_published["items"] == [] and enabled_published["total"] == 0

    disabled_all = await query(status="disabled")
    assert disabled_all["total"] == len(disabled_all["items"]) == 3
    pages = [
        await query(status="disabled", limit=1, offset=offset) for offset in range(4)
    ]
    assert all(page["total"] == 3 for page in pages)
    assert [page["items"][0]["id"] for page in pages[:3]] == [
        item["id"] for item in disabled_all["items"]
    ]
    assert pages[3]["items"] == []

    for bad_status in ("bad", "allx"):
        response = await client.get(
            "/api/admin/task-schedules",
            params={"status": bad_status},
            headers=admin["headers"],
        )
        assert response.status_code == 422
