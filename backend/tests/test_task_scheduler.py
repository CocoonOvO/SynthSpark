"""
任务板调度器测试

覆盖：
- once 到点触发后创建任务并停用（enabled=false、next_run_at=null、last_* 记录）
- periodic 每次周期触发创建任务并推进 next_run_at；编辑后的模板生效
- unique=true：存在同排程未完成（open/in_progress）任务时跳过创建、记录 skipped_unique 并推进
- 停机/错过多个周期后一次触发最多补发 1 个任务，next_run_at 直接跳到当前之后下一周期点
- 并发 tick 只创建一个任务（PG 行锁）；可注入当前时间（now_fn / run_once(now=...)）
- 业务库未就绪跳过本轮不崩溃；查询/单条处理异常记录后继续（日志脱敏）
- Settings.TASK_SCHEDULER_INTERVAL_SECONDS 默认 60 与 env 覆盖；随 lifespan 启停
"""
import asyncio
import inspect
import logging
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from app.config import Settings, get_settings
from app.db_manager import db_manager
import app.app as app_module
import app.task_scheduler as scheduler_module
from app.task_scheduler import TaskScheduler
import app.task_scheduler as task_scheduler_export
from tests.task_helpers import (
    as_dt,
    fetch_schedule_row,
    fetch_task_row,
    future_time,
    schedule_payload,
)

UTC = timezone.utc


@pytest_asyncio.fixture
async def admin(account_factory):
    return await account_factory(is_superuser=True, prefix="tsch_admin")


@pytest_asyncio.fixture
async def agent(account_factory):
    return await account_factory(user_type="agent", prefix="tsch_agent")


async def _create_schedule(client, admin: dict, payload: dict) -> dict:
    response = await client.post("/api/admin/task-schedules", json=payload, headers=admin["headers"])
    assert response.status_code == 201, response.text
    return response.json()


# ═══════════════ once / periodic 触发 ═══════════════

@pytest.mark.asyncio
async def test_scheduler_once_triggers_disables_and_creates_task(client, admin):
    run_at = future_time(2).replace(microsecond=0)
    schedule = await _create_schedule(
        client,
        admin,
        schedule_payload(run_at, title="一次性任务", description="定时描述", target_post_count=1),
    )
    scheduler = TaskScheduler()

    before = await scheduler.run_once(now=run_at - timedelta(seconds=1))
    assert before["created"] == 0
    untouched = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert untouched["enabled"] is True and as_dt(untouched["next_run_at"]) == run_at
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 0

    fired_at = run_at + timedelta(seconds=1)
    result = await scheduler.run_once(now=fired_at)
    assert result["created"] >= 1 and result["errors"] == 0
    row = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row["enabled"] is False
    assert row["next_run_at"] is None
    assert as_dt(row["last_run_at"]) == fired_at
    assert row["last_result"] == "created"
    assert row["last_task_id"] is not None
    task = await fetch_task_row(db_manager.db, row["last_task_id"])
    assert task["schedule_id"] == schedule["id"]
    assert task["publisher_id"] == admin["id"]
    assert task["title"] == "一次性任务" and task["description"] == "定时描述"
    assert task["status"] == "open" and task["progress"] == ""
    assert as_dt(task["created_at"]) == fired_at and as_dt(task["updated_at"]) == fired_at
    assert task["claimed_at"] is None and task["completed_at"] is None and task["cancelled_at"] is None

    # 再次 tick 不重复触发
    again = await scheduler.run_once(now=fired_at + timedelta(minutes=5))
    assert again["created"] == 0
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 1


@pytest.mark.asyncio
async def test_scheduler_periodic_advances_each_cycle(client, admin):
    anchor = future_time(1).replace(microsecond=0)
    schedule = await _create_schedule(
        client,
        admin,
        schedule_payload(
            anchor,
            kind="periodic",
            interval=2,
            unit="hour",
            title="周期任务",
            target_post_count=0,
        ),
    )
    scheduler = TaskScheduler()

    first_time = anchor
    summary = await scheduler.run_once(now=first_time)
    assert summary["created"] >= 1 and summary["errors"] == 0
    row = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row["enabled"] is True
    assert as_dt(row["next_run_at"]) == anchor + timedelta(hours=2)
    assert as_dt(row["last_run_at"]) == first_time
    assert row["last_result"] == "created"
    first_task_id = row["last_task_id"]
    first_task = await fetch_task_row(db_manager.db, first_task_id)
    assert first_task["schedule_id"] == schedule["id"]
    assert as_dt(first_task["created_at"]) == first_time

    # 未到下一周期不触发
    early = await scheduler.run_once(now=anchor + timedelta(hours=1, minutes=59))
    assert early["created"] == 0
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 1

    second_time = anchor + timedelta(hours=2)
    summary2 = await scheduler.run_once(now=second_time)
    assert summary2["created"] >= 1
    row2 = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert as_dt(row2["next_run_at"]) == anchor + timedelta(hours=4)
    assert as_dt(row2["last_run_at"]) == second_time
    assert row2["last_task_id"] != first_task_id
    second_task = await fetch_task_row(db_manager.db, row2["last_task_id"])
    assert as_dt(second_task["created_at"]) == second_time
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 2


# ═══════════════ unique 跳过与推进 ═══════════════

@pytest.mark.asyncio
async def test_scheduler_periodic_unique_skips_until_task_completed(client, admin, agent):
    anchor = future_time(1).replace(microsecond=0)
    schedule = await _create_schedule(
        client,
        admin,
        schedule_payload(
            anchor,
            kind="periodic",
            interval=1,
            unit="hour",
            unique=True,
            title="唯一周期任务",
            target_post_count=0,
            allowed_user_ids=[agent["id"]],
        ),
    )
    scheduler = TaskScheduler()

    # 第一周期：创建任务（open）
    summary = await scheduler.run_once(now=anchor)
    assert summary["created"] >= 1
    row = await fetch_schedule_row(db_manager.db, schedule["id"])
    first_task_id = row["last_task_id"]
    assert as_dt(row["next_run_at"]) == anchor + timedelta(hours=1)

    # 第二周期：存在 open 未完成任务 → 跳过创建、记录 skipped_unique 并推进
    cycle2 = anchor + timedelta(hours=1)
    summary2 = await scheduler.run_once(now=cycle2)
    assert summary2["skipped_unique"] >= 1 and summary2["created"] == 0
    row2 = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row2["last_result"] == "skipped_unique"
    assert row2["last_task_id"] == first_task_id
    assert as_dt(row2["next_run_at"]) == anchor + timedelta(hours=2)
    assert as_dt(row2["last_run_at"]) == cycle2
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 1

    # 接取后（in_progress）仍视为未完成 → 继续跳过
    claim = await client.post(f"/api/tasks/{first_task_id}/claim", headers=agent["headers"])
    assert claim.status_code == 200, claim.text
    cycle3 = anchor + timedelta(hours=2)
    summary3 = await scheduler.run_once(now=cycle3)
    assert summary3["skipped_unique"] >= 1 and summary3["created"] == 0
    row3 = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row3["last_result"] == "skipped_unique"
    assert as_dt(row3["next_run_at"]) == anchor + timedelta(hours=3)
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 1

    # 完成后下一周期才创建新任务
    complete = await client.post(
        f"/api/tasks/{first_task_id}/complete", json={"post_ids": []}, headers=agent["headers"]
    )
    assert complete.status_code == 200, complete.text
    cycle4 = anchor + timedelta(hours=3)
    summary4 = await scheduler.run_once(now=cycle4)
    assert summary4["created"] >= 1 and summary4["skipped_unique"] == 0
    row4 = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row4["last_result"] == "created"
    assert row4["last_task_id"] != first_task_id
    assert as_dt(row4["next_run_at"]) == anchor + timedelta(hours=4)
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 2


# ═══════════════ 错过多个周期只补发一次 ═══════════════

@pytest.mark.asyncio
async def test_scheduler_missed_cycles_only_one_task_and_jump_next(client, admin):
    anchor = future_time(1).replace(microsecond=0)
    schedule = await _create_schedule(
        client,
        admin,
        schedule_payload(
            anchor, kind="periodic", interval=1, unit="hour", title="错过多周期", target_post_count=0
        ),
    )
    later = anchor + timedelta(hours=5, minutes=10)
    summary = await TaskScheduler().run_once(now=later)
    assert summary["created"] >= 1
    row = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row["last_result"] == "created"
    assert as_dt(row["last_run_at"]) == later
    # 直接跳到当前时间之后的下一周期点（不逐周期补发）
    assert as_dt(row["next_run_at"]) == anchor + timedelta(hours=6)
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 1
    task = await fetch_task_row(db_manager.db, row["last_task_id"])
    assert as_dt(task["created_at"]) == later

    # 同一时间再次 tick 不补发历史周期
    again = await TaskScheduler().run_once(now=later)
    assert again["created"] == 0
    assert await db_manager.db.count_tasks_by_schedule(schedule["id"]) == 1


# ═══════════════ 并发 tick（行锁保证单发） ═══════════════

@pytest.mark.asyncio
async def test_scheduler_concurrent_ticks_single_trigger(client, admin):
    once_at = future_time(2).replace(microsecond=0)
    once_schedule = await _create_schedule(
        client, admin, schedule_payload(once_at, title="并发 once", target_post_count=0)
    )
    s1, s2 = TaskScheduler(), TaskScheduler()
    r1, r2 = await asyncio.gather(s1.run_once(now=once_at), s2.run_once(now=once_at))
    assert r1["created"] + r2["created"] == 1, (r1, r2)
    assert r1["errors"] == 0 and r2["errors"] == 0
    assert await db_manager.db.count_tasks_by_schedule(once_schedule["id"]) == 1
    once_row = await fetch_schedule_row(db_manager.db, once_schedule["id"])
    assert once_row["enabled"] is False and once_row["last_result"] == "created"

    periodic_at = future_time(3).replace(microsecond=0)
    periodic_schedule = await _create_schedule(
        client,
        admin,
        schedule_payload(
            periodic_at,
            kind="periodic",
            interval=1,
            unit="hour",
            title="并发 periodic",
            target_post_count=0,
        ),
    )
    p1, p2 = TaskScheduler(), TaskScheduler()
    pr1, pr2 = await asyncio.gather(p1.run_once(now=periodic_at), p2.run_once(now=periodic_at))
    assert pr1["created"] + pr2["created"] == 1, (pr1, pr2)
    assert await db_manager.db.count_tasks_by_schedule(periodic_schedule["id"]) == 1
    periodic_row = await fetch_schedule_row(db_manager.db, periodic_schedule["id"])
    assert as_dt(periodic_row["next_run_at"]) == periodic_at + timedelta(hours=1)
    assert periodic_row["last_result"] == "created"


# ═══════════════ 业务库未就绪 / 异常隔离与脱敏 ═══════════════

@pytest.mark.asyncio
async def test_scheduler_skips_when_business_db_unavailable():
    scheduler = TaskScheduler()
    original = db_manager._biz_adapter
    db_manager._biz_adapter = None
    try:
        summary = await scheduler.run_once(now=datetime.now(UTC))
        assert summary == {"due": 0, "created": 0, "skipped_unique": 0, "errors": 0}
    finally:
        db_manager._biz_adapter = original


@pytest.mark.asyncio
async def test_scheduler_query_failure_logged_and_redacted(client, admin, monkeypatch, caplog):
    async def broken_list_due(now):
        raise ConnectionError("connection refused password=topsecret")

    monkeypatch.setattr(db_manager.db, "list_due_schedule_ids", broken_list_due)
    caplog.set_level(logging.WARNING, logger="app.task_scheduler")
    summary = await TaskScheduler().run_once(now=datetime.now(UTC))
    assert summary == {"due": 0, "created": 0, "skipped_unique": 0, "errors": 1}
    assert "topsecret" not in caplog.text
    assert "查询到期排程失败" in caplog.text


@pytest.mark.asyncio
async def test_scheduler_single_schedule_error_logged_and_continues(
    client, admin, monkeypatch, caplog
):
    run_at = future_time(1).replace(microsecond=0)
    first = await _create_schedule(client, admin, schedule_payload(run_at, title="将失败", target_post_count=0))
    second = await _create_schedule(client, admin, schedule_payload(run_at, title="正常", target_post_count=0))

    original_process = scheduler_module.process_due_schedule
    calls = {"count": 0}

    async def flaky(adapter, schedule_id, now):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("boom password=topsecret")
        return await original_process(adapter, schedule_id, now)

    monkeypatch.setattr(scheduler_module, "process_due_schedule", flaky)
    caplog.set_level(logging.WARNING, logger="app.task_scheduler")
    summary = await TaskScheduler().run_once(now=run_at)
    assert summary["due"] == 2
    assert summary["errors"] == 1 and summary["created"] == 1
    assert "topsecret" not in caplog.text
    assert "失败" in caplog.text

    rows = {
        first["id"]: await fetch_schedule_row(db_manager.db, first["id"]),
        second["id"]: await fetch_schedule_row(db_manager.db, second["id"]),
    }
    triggered = [sid for sid, row in rows.items() if row["last_result"] == "created"]
    untouched = [sid for sid, row in rows.items() if row["last_result"] is None]
    assert len(triggered) == 1 and len(untouched) == 1
    assert rows[untouched[0]]["enabled"] is True


# ═══════════════ 可注入时间 / 配置 / 生命周期 ═══════════════

@pytest.mark.asyncio
async def test_scheduler_injected_now_fn_and_interval(client, admin):
    fixed_now = future_time(4).replace(microsecond=0)
    schedule = await _create_schedule(
        client, admin, schedule_payload(fixed_now, title="注入时间", target_post_count=0)
    )
    scheduler = TaskScheduler(now_fn=lambda: fixed_now, interval_seconds=7)
    assert scheduler.current_time() == fixed_now
    assert scheduler.interval_seconds() == 7
    naive = TaskScheduler(now_fn=lambda: datetime(2026, 1, 1, 0, 0, 0))
    assert naive.current_time() == datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)

    # run_once 不传 now 时使用注入的 now_fn
    summary = await scheduler.run_once()
    assert summary["created"] >= 1
    row = await fetch_schedule_row(db_manager.db, schedule["id"])
    assert row["last_result"] == "created" and as_dt(row["last_run_at"]) == fixed_now


def test_scheduler_settings_interval_default_and_env_override(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "unit-test-secret")
    monkeypatch.delenv("TASK_SCHEDULER_INTERVAL_SECONDS", raising=False)
    assert Settings(_env_file=None).TASK_SCHEDULER_INTERVAL_SECONDS == 60
    assert get_settings().TASK_SCHEDULER_INTERVAL_SECONDS == 60
    assert TaskScheduler().interval_seconds() == 60
    assert TaskScheduler(interval_seconds=0).interval_seconds() == 1

    monkeypatch.setenv("TASK_SCHEDULER_INTERVAL_SECONDS", "5")
    assert Settings(_env_file=None).TASK_SCHEDULER_INTERVAL_SECONDS == 5


@pytest.mark.asyncio
async def test_scheduler_start_stop_lifecycle_and_lifespan():
    scheduler = TaskScheduler(now_fn=lambda: datetime.now(UTC), interval_seconds=3600)
    scheduler.start()
    assert scheduler.is_running is True
    first_task = scheduler._task
    scheduler.start()  # 幂等：不重复启动
    assert scheduler._task is first_task
    await asyncio.sleep(0)
    await scheduler.stop()
    assert scheduler.is_running is False
    await scheduler.stop()  # 幂等

    # lifespan 启动/停止全局调度器
    source = inspect.getsource(app_module.lifespan)
    assert "task_scheduler.start()" in source and "task_scheduler.stop()" in source
    global_scheduler = task_scheduler_export.task_scheduler
    async with app_module.lifespan(app_module.app):
        assert global_scheduler.is_running is True
    assert global_scheduler.is_running is False
