"""
定时/周期任务排程管理接口测试

覆盖：
- 权限：未登录 401；非超管 403；AI 身份超管/人类超管可管理
- assignable-users：仅启用中的 agent，按 username 升序（禁用/人类排除）
- 排程创建：once/periodic、时区换算（带时区换算 UTC，naive 按 UTC）、
  enabled 对 next_run_at 的影响、模板校验复用（业务规则 400 / 字段非法 422）
- 排程编辑：周期任务重算下一次触发点（run_at 可过去作锚点）；一次性任务
  run_at 一律严格晚于当前时间（含停用）；已发布 once 可编辑并再次发布
  （kind 必须 once、enabled 必须 true，保留 last_* 历史）；旧任务不随排程编辑改变
- 排程删除：仅未生成过任务可删；已生成任务 409；不存在 404
- 列表筛选（kind/enabled/status=all|enabled|published|disabled）与派生状态、排序、分页与 422
- 排程生成任务字段带入、schedule_id 关联、生成任务不可删除但可取消/编辑
- 文章数量 0 回归（任务与 once/periodic 排程模板：默认 1、0–10000/null、0 时要求必须为空）
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import pytest_asyncio

from app.db_manager import db_manager
from app.task_scheduler import TaskScheduler
from tests.task_helpers import (
    as_dt,
    cleanup_groups,
    create_group,
    fetch_schedule_row,
    fetch_task_row,
    future_time,
    schedule_payload,
    task_payload,
    uid_suffix,
)

UTC = timezone.utc


@pytest_asyncio.fixture
async def groups():
    registry = []
    yield registry
    await cleanup_groups(registry)


@pytest_asyncio.fixture
async def admin(account_factory):
    return await account_factory(is_superuser=True, prefix="ts_admin")


@pytest_asyncio.fixture
async def agent(account_factory):
    return await account_factory(user_type="agent", prefix="ts_agent")


@pytest_asyncio.fixture
async def human(account_factory):
    return await account_factory(prefix="ts_human")


async def _create_schedule(client, actor: dict, payload: dict) -> dict:
    response = await client.post("/api/admin/task-schedules", json=payload, headers=actor["headers"])
    assert response.status_code == 201, response.text
    return response.json()


# ═══════════════ assignable-users ═══════════════

@pytest.mark.asyncio
async def test_assignable_users_only_active_agents_sorted(client, admin):
    adapter = db_manager.db
    base = f"tb_sort_{uid_suffix()}"
    created_ids = []

    def payload(suffix: str, **extra):
        data = {
            "username": f"{base}_{suffix}",
            "email": f"{base}_{suffix}@example.com",
            "hashed_password": "x",
            "is_active": True,
            "is_superuser": False,
            "user_type": "user",
        }
        data.update(extra)
        return data

    try:
        for suffix, extra in (
            ("c", {"user_type": "agent", "display_name": "丙助手"}),
            ("a", {"user_type": "agent"}),
            ("b", {"user_type": "agent", "is_superuser": True}),
            ("d", {"user_type": "agent", "is_active": False}),
            ("h", {}),
        ):
            inserted = await adapter.insert("users", payload(suffix, **extra))
            assert inserted.get("success"), inserted
            created_ids.append(str(inserted["data"]["id"]))

        response = await client.get("/api/admin/tasks/assignable-users", headers=admin["headers"])
        assert response.status_code == 200, response.text
        body = response.json()
        items = body["items"]
        assert body["total"] == len(items)
        assert items == sorted(items, key=lambda x: x["username"])
        ours = [item for item in items if item["username"].startswith(base)]
        assert [item["username"] for item in ours] == [f"{base}_a", f"{base}_b", f"{base}_c"]
        assert ours[0]["display_name"] is None
        assert ours[1]["display_name"] is None and ours[1]["id"] == created_ids[2]
        assert ours[2]["display_name"] == "丙助手" and ours[2]["id"] == created_ids[0]
        # 禁用 agent 与人类账号不出现
        returned_ids = {item["id"] for item in items}
        assert created_ids[3] not in returned_ids and created_ids[4] not in returned_ids
    finally:
        for user_id in created_ids:
            await adapter.delete("users", user_id)


# ═══════════════ 创建 ═══════════════

@pytest.mark.asyncio
async def test_schedule_create_once_fields_and_timezone(client, admin, agent, groups):
    adapter = db_manager.db
    group_id = await create_group(adapter, groups)
    run_at_local = (datetime.now(timezone(timedelta(hours=8))) + timedelta(hours=3)).replace(microsecond=0)
    payload = schedule_payload(
        run_at_local,
        title="  定时任务  ",
        description="定时描述",
        target_group_id=group_id,
        target_tags=[" 公共 ", "公共"],
        target_post_count=2,
        post_requirements=[{"title": " 首篇 ", "tags": [" 甲 "]}],
        allowed_user_ids=[agent["id"]],
    )
    body = await _create_schedule(client, admin, payload)
    run_at_utc = run_at_local.astimezone(UTC)
    assert body["kind"] == "once"
    assert body["title"] == "定时任务"
    assert body["description"] == "定时描述"
    assert body["target_group_id"] == group_id
    assert body["target_tags"] == ["公共"]
    assert body["target_post_count"] == 2
    assert body["post_requirements"] == [{"title": "首篇", "tags": ["甲"]}]
    assert body["allowed_user_ids"] == [agent["id"]]
    assert as_dt(body["run_at"]) == run_at_utc
    assert as_dt(body["next_run_at"]) == run_at_utc
    assert body["interval"] is None and body["unit"] is None
    assert body["unique"] is False and body["enabled"] is True
    assert body["last_run_at"] is None and body["last_task_id"] is None and body["last_result"] is None
    assert body["created_by"] == admin["id"]
    assert body["created_by_username"] == admin["username"]
    assert as_dt(body["created_at"]).tzinfo is not None

    # naive run_at 按 UTC 解释；enabled=false 时 next_run_at=null
    naive_future = (datetime.now(UTC) + timedelta(hours=2)).replace(tzinfo=None, microsecond=0)
    disabled = await _create_schedule(
        client, admin, schedule_payload(naive_future, title="停用定时任务", enabled=False)
    )
    assert as_dt(disabled["run_at"]) == naive_future.replace(tzinfo=UTC)
    assert disabled["enabled"] is False and disabled["next_run_at"] is None

    # 详情与 404
    detail = await client.get(f"/api/admin/task-schedules/{body['id']}", headers=admin["headers"])
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == body["id"]
    assert (await client.get(f"/api/admin/task-schedules/{uuid4()}", headers=admin["headers"])).status_code == 404
    assert (await client.get("/api/admin/task-schedules/not-a-uuid", headers=admin["headers"])).status_code == 404


@pytest.mark.asyncio
async def test_schedule_create_periodic_fields(client, admin):
    run_at = (datetime.now(UTC) + timedelta(hours=5)).replace(microsecond=0)
    body = await _create_schedule(
        client,
        admin,
        schedule_payload(run_at, kind="periodic", interval=2, unit="day", unique=True, title="周期日报"),
    )
    assert body["kind"] == "periodic"
    assert body["interval"] == 2 and body["unit"] == "day" and body["unique"] is True
    assert body["enabled"] is True
    assert as_dt(body["run_at"]) == run_at
    assert as_dt(body["next_run_at"]) == run_at

    disabled = await _create_schedule(
        client,
        admin,
        schedule_payload(
            run_at, kind="periodic", interval=1, unit="week", title="停用周期", enabled=False
        ),
    )
    assert disabled["enabled"] is False and disabled["next_run_at"] is None
    assert disabled["interval"] == 1 and disabled["unit"] == "week"


@pytest.mark.asyncio
async def test_schedule_create_validation_errors(client, admin, agent, human, account_factory):
    future_dt = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
    future = future_dt.isoformat()
    past_dt = (datetime.now(UTC) - timedelta(seconds=5)).replace(microsecond=0)
    past = past_dt.isoformat()
    await db_manager.db.update("users", agent["id"], {"is_active": False})

    business_cases = [
        (schedule_payload(future_dt, interval=1), "interval"),
        (schedule_payload(future_dt, unit="hour"), "unit"),
        (schedule_payload(future_dt, unique=True), "unique"),
        (schedule_payload(past_dt), "晚于当前时间"),
        (schedule_payload(past_dt, enabled=False), "晚于当前时间"),
        (schedule_payload(datetime.now(UTC)), "晚于当前时间"),
        (schedule_payload(future_dt, kind="periodic", unit="hour"), "interval"),
        (schedule_payload(future_dt, kind="periodic", interval=1), "unit"),
        (schedule_payload(future_dt, target_post_count=1, post_requirements=[{"title": "a"}, {"title": "b"}]), "post_requirements"),
        (schedule_payload(future_dt, target_post_count=0, post_requirements=[{"title": "a"}]), "post_requirements"),
        (schedule_payload(future_dt, target_group_id=str(uuid4())), "分组"),
        (schedule_payload(future_dt, allowed_user_ids=[str(uuid4())]), "不存在"),
        (schedule_payload(future_dt, allowed_user_ids=[human["id"]]), "AI 用户"),
        (schedule_payload(future_dt, allowed_user_ids=[agent["id"]]), "AI 用户"),
    ]
    for payload, keyword in business_cases:
        response = await client.post("/api/admin/task-schedules", json=payload, headers=admin["headers"])
        assert response.status_code == 400, (payload, response.text)
        detail = response.json()["detail"]
        assert isinstance(detail, str) and keyword in detail, (payload, detail)

    invalid_payloads = [
        {"kind": "once", "title": "T", "description": "D"},
        {"kind": "once", "title": "T", "description": "D", "run_at": "not-a-time"},
        {"kind": "bad", "title": "T", "description": "D", "run_at": future},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": future, "interval": 0, "unit": "hour"},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": future, "interval": 10001, "unit": "hour"},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": future, "interval": 1, "unit": "minute"},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": future, "interval": "abc", "unit": "hour"},
        schedule_payload(future_dt, title="   "),
        schedule_payload(future_dt, description=""),
        schedule_payload(future_dt, post_requirements=[{}]),
        schedule_payload(future_dt, allowed_user_ids=["bad-uuid"]),
        schedule_payload(future_dt, target_tags=[""]),
    ]
    for payload in invalid_payloads:
        response = await client.post("/api/admin/task-schedules", json=payload, headers=admin["headers"])
        assert response.status_code == 422, (payload, response.text)


# ═══════════════ 列表 ═══════════════

@pytest.mark.asyncio
async def test_schedule_list_filters_order_and_pagination(client, admin):
    run_at = future_time()
    s1 = await _create_schedule(client, admin, schedule_payload(run_at, title="筛选用 once 启"))
    s2 = await _create_schedule(client, admin, schedule_payload(run_at, title="筛选用 once 停", enabled=False))
    s3 = await _create_schedule(
        client, admin, schedule_payload(run_at, kind="periodic", interval=1, unit="hour", title="筛选用 periodic 启")
    )
    s4 = await _create_schedule(
        client,
        admin,
        schedule_payload(run_at, kind="periodic", interval=1, unit="day", title="筛选用 periodic 停", enabled=False),
    )
    ours = {s["id"] for s in (s1, s2, s3, s4)}
    by_id = {s["id"]: s for s in (s1, s2, s3, s4)}

    async def list_schedules(**params):
        response = await client.get("/api/admin/task-schedules", params=params, headers=admin["headers"])
        assert response.status_code == 200, response.text
        return response.json()

    def ours_in(body):
        return {item["id"] for item in body["items"] if item["id"] in ours}

    full = await list_schedules(limit=100)
    assert ours_in(full) == ours
    assert ours_in(await list_schedules(limit=100, kind="once")) == {s1["id"], s2["id"]}
    assert ours_in(await list_schedules(limit=100, kind="periodic")) == {s3["id"], s4["id"]}
    assert ours_in(await list_schedules(limit=100, enabled="true")) == {s1["id"], s3["id"]}
    assert ours_in(await list_schedules(limit=100, enabled="false")) == {s2["id"], s4["id"]}
    assert ours_in(await list_schedules(limit=100, kind="periodic", enabled="false")) == {s4["id"]}

    ours_rows = [item for item in full["items"] if item["id"] in ours]
    expected_order = sorted(
        [(as_dt(by_id[i]["created_at"]), i) for i in ours], reverse=True
    )
    assert [(as_dt(item["created_at"]), item["id"]) for item in ours_rows] == expected_order

    total = full["total"]
    assert total >= 4
    all_ids = [item["id"] for item in full["items"]]
    paged_ids = []
    offset = 0
    while True:
        page = await list_schedules(limit=2, offset=offset)
        assert page["total"] == total and len(page["items"]) <= 2
        if not page["items"]:
            break
        paged_ids.extend(item["id"] for item in page["items"])
        offset += 2
    assert paged_ids == all_ids
    beyond = await list_schedules(limit=5, offset=total + 10)
    assert beyond["items"] == [] and beyond["total"] == total

    for params in ({"kind": "bad"}, {"enabled": "not-bool"}, {"limit": 0}, {"limit": 101}, {"offset": -1}):
        response = await client.get("/api/admin/task-schedules", params=params, headers=admin["headers"])
        assert response.status_code == 422, (params, response.text)


# ═══════════════ 编辑 ═══════════════

@pytest.mark.asyncio
async def test_schedule_update_once_rules(client, admin):
    t1 = future_time(2).replace(microsecond=0)
    t2 = future_time(5).replace(microsecond=0)
    t3 = future_time(3).replace(microsecond=0)
    created = await _create_schedule(client, admin, schedule_payload(t1, title="一次性原"))
    assert as_dt(created["next_run_at"]) == t1

    updated = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(t2, title="一次性新", description="新描述"),
        headers=admin["headers"],
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["title"] == "一次性新" and body["description"] == "新描述"
    assert as_dt(body["run_at"]) == t2 and as_dt(body["next_run_at"]) == t2
    assert body["kind"] == "once" and body["interval"] is None and body["unit"] is None and body["unique"] is False

    # 一次性任务更新（含停用）run_at 一律必须严格晚于当前时间
    past = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0)
    disabled_past = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(past, title="停用过去时间", enabled=False),
        headers=admin["headers"],
    )
    assert disabled_past.status_code == 400, disabled_past.text
    assert "晚于当前时间" in disabled_past.json()["detail"]
    row = await fetch_schedule_row(db_manager.db, created["id"])
    assert row["enabled"] is True and row["title"] == "一次性新"
    assert as_dt(row["run_at"]) == t2

    # 停用：run_at 取未来时间即可
    disabled = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(t3, title="已停用", enabled=False),
        headers=admin["headers"],
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False and disabled.json()["next_run_at"] is None
    assert as_dt(disabled.json()["run_at"]) == t3

    # 停用态再次更新：run_at 过去仍 400；启用时同样 400
    disabled_past2 = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(past, title="改过去", enabled=False),
        headers=admin["headers"],
    )
    assert disabled_past2.status_code == 400
    rejected = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(past, title="想启用过去时间", enabled=True),
        headers=admin["headers"],
    )
    assert rejected.status_code == 400, rejected.text
    assert "晚于当前时间" in rejected.json()["detail"]
    row = await fetch_schedule_row(db_manager.db, created["id"])
    assert row["enabled"] is False and row["title"] == "已停用"

    reenabled = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(t2, title="重新启用", enabled=True),
        headers=admin["headers"],
    )
    assert reenabled.status_code == 200, reenabled.text
    assert reenabled.json()["enabled"] is True and as_dt(reenabled.json()["next_run_at"]) == t2

    assert (
        await client.put(f"/api/admin/task-schedules/{uuid4()}", json=schedule_payload(t2), headers=admin["headers"])
    ).status_code == 404
    assert (
        await client.put("/api/admin/task-schedules/not-a-uuid", json=schedule_payload(t2), headers=admin["headers"])
    ).status_code == 404


@pytest.mark.asyncio
async def test_schedule_update_periodic_recomputes_next_run(client, admin):
    run_at = future_time(3).replace(microsecond=0)
    created = await _create_schedule(
        client, admin, schedule_payload(run_at, kind="periodic", interval=1, unit="hour")
    )
    # 过去时间作为锚点：以 run_at 为锚点的首个严格晚于当前时间的周期点
    anchor = (datetime.now(UTC) - timedelta(hours=2, minutes=15)).replace(microsecond=0)
    updated = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(anchor, kind="periodic", interval=1, unit="hour", unique=True, title="周期新"),
        headers=admin["headers"],
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert as_dt(body["run_at"]) == anchor
    assert as_dt(body["next_run_at"]) == anchor + timedelta(hours=3)
    assert body["unique"] is True and body["enabled"] is True

    # 停用：next_run_at=null
    disabled = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(anchor, kind="periodic", interval=1, unit="hour", enabled=False),
        headers=admin["headers"],
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False and disabled.json()["next_run_at"] is None
    assert disabled.json()["unique"] is False

    # 启用且锚点在将来：next_run_at 即 run_at
    future_anchor = future_time(10).replace(microsecond=0)
    reopened = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(future_anchor, kind="periodic", interval=2, unit="week", enabled=True),
        headers=admin["headers"],
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["interval"] == 2 and reopened.json()["unit"] == "week"
    assert as_dt(reopened.json()["next_run_at"]) == future_anchor

    # 模板业务校验与周期规则仍生效
    bad_template = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(future_anchor, kind="periodic", interval=1, unit="hour", target_post_count=0, post_requirements=[{"title": "x"}]),
        headers=admin["headers"],
    )
    assert bad_template.status_code == 400, bad_template.text
    bad_periodic = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(future_anchor, kind="periodic", unit="hour"),
        headers=admin["headers"],
    )
    assert bad_periodic.status_code == 400, bad_periodic.text


@pytest.mark.asyncio
async def test_schedule_update_after_trigger_preserves_history(client, admin):
    t0 = future_time(1).replace(microsecond=0)
    created = await _create_schedule(
        client,
        admin,
        schedule_payload(t0, kind="periodic", interval=1, unit="hour", title="周期原", target_post_count=0),
    )
    summary = await TaskScheduler().run_once(now=t0)
    assert summary["created"] >= 1
    after_run = await fetch_schedule_row(db_manager.db, created["id"])
    first_task_id = after_run["last_task_id"]
    assert first_task_id and after_run["last_result"] == "created"
    first_task = await fetch_task_row(db_manager.db, first_task_id)
    assert first_task["title"] == "周期原" and first_task["schedule_id"] == created["id"]

    t1 = future_time(10).replace(microsecond=0)
    updated = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(
            t1, kind="periodic", interval=2, unit="hour", title="周期新", target_post_count=0
        ),
        headers=admin["headers"],
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["title"] == "周期新"
    assert as_dt(body["next_run_at"]) == t1
    assert as_dt(body["last_run_at"]) == as_dt(after_run["last_run_at"])
    assert body["last_task_id"] == first_task_id and body["last_result"] == "created"

    # 已生成的旧任务不随排程编辑改变
    old_task = await fetch_task_row(db_manager.db, first_task_id)
    assert old_task["title"] == "周期原" and old_task["schedule_id"] == created["id"]

    # 新周期点触发：模板使用编辑后的内容
    summary2 = await TaskScheduler().run_once(now=t1)
    assert summary2["created"] >= 1
    new_row = await fetch_schedule_row(db_manager.db, created["id"])
    assert new_row["last_task_id"] != first_task_id
    assert as_dt(new_row["next_run_at"]) == t1 + timedelta(hours=2)
    new_task = await fetch_task_row(db_manager.db, new_row["last_task_id"])
    assert new_task["title"] == "周期新" and new_task["schedule_id"] == created["id"]

    # 周期任务触发后可停用，停用后不再触发
    disabled = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(
            t1, kind="periodic", interval=2, unit="hour", title="周期新", target_post_count=0, enabled=False
        ),
        headers=admin["headers"],
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["next_run_at"] is None
    before_count = await db_manager.db.count_tasks_by_schedule(created["id"])
    await TaskScheduler().run_once(now=t1 + timedelta(hours=4))
    assert await db_manager.db.count_tasks_by_schedule(created["id"]) == before_count


@pytest.mark.asyncio
async def test_schedule_list_status_filters_and_derived_states(client, admin):
    base = future_time(2).replace(microsecond=0)
    # 已发布 once：触发后 enabled=false + last_run_at 非空（保持已发布）
    once_published = await _create_schedule(
        client, admin, schedule_payload(base, title="已发布 once")
    )
    # 将再次发布的 once：先触发成已发布，再编辑保存即回“启用中”
    once_republish_source = await _create_schedule(
        client,
        admin,
        schedule_payload(base + timedelta(minutes=2), title="将再次发布 once"),
    )
    # 曾触发后停用的周期任务：last_run_at 非空但 kind=periodic → 派生“已停用”，不属于 published
    periodic_triggered = await _create_schedule(
        client,
        admin,
        schedule_payload(
            base + timedelta(minutes=1),
            kind="periodic",
            interval=1,
            unit="hour",
            title="触发后停用周期",
        ),
    )
    assert (await TaskScheduler().run_once(now=base))["created"] >= 1
    trigger_periodic_at = base + timedelta(minutes=1)
    assert (await TaskScheduler().run_once(now=trigger_periodic_at))["created"] >= 1
    trigger_republish_source_at = base + timedelta(minutes=2)
    assert (await TaskScheduler().run_once(now=trigger_republish_source_at))["created"] >= 1

    disabled_periodic = await client.put(
        f"/api/admin/task-schedules/{periodic_triggered['id']}",
        json=schedule_payload(
            trigger_periodic_at,
            kind="periodic",
            interval=1,
            unit="hour",
            title="触发后停用周期",
            enabled=False,
        ),
        headers=admin["headers"],
    )
    assert disabled_periodic.status_code == 200, disabled_periodic.text
    assert disabled_periodic.json()["last_run_at"] is not None

    # 已发布 once 再次发布 → enabled=true、next_run_at=run_at、保留 last_* → 派生“启用中”
    republished_at = base + timedelta(minutes=5)
    republished = await client.put(
        f"/api/admin/task-schedules/{once_republish_source['id']}",
        json=schedule_payload(republished_at, title="再次发布 once"),
        headers=admin["headers"],
    )
    assert republished.status_code == 200, republished.text
    republished_body = republished.json()
    assert republished_body["enabled"] is True and republished_body["last_run_at"] is not None
    assert as_dt(republished_body["next_run_at"]) == republished_at

    # 取触发后的最新已发布 once 状态（创建响应为触发前快照）
    once_published_state = (
        await client.get(
            f"/api/admin/task-schedules/{once_published['id']}", headers=admin["headers"]
        )
    ).json()
    assert once_published_state["enabled"] is False
    assert once_published_state["next_run_at"] is None
    assert once_published_state["last_run_at"] is not None

    once_enabled = await _create_schedule(
        client, admin, schedule_payload(base + timedelta(hours=1), title="启用 once")
    )
    once_disabled = await _create_schedule(
        client,
        admin,
        schedule_payload(base + timedelta(hours=2), title="停用 once", enabled=False),
    )
    periodic_enabled = await _create_schedule(
        client,
        admin,
        schedule_payload(
            base + timedelta(hours=3),
            kind="periodic",
            interval=1,
            unit="hour",
            title="启用周期",
        ),
    )
    periodic_disabled = await _create_schedule(
        client,
        admin,
        schedule_payload(
            base + timedelta(hours=4),
            kind="periodic",
            interval=1,
            unit="day",
            title="停用周期",
            enabled=False,
        ),
    )
    schedules = {
        once_published["id"]: once_published_state,
        once_republish_source["id"]: republished_body,
        periodic_triggered["id"]: disabled_periodic.json(),
        once_enabled["id"]: once_enabled,
        once_disabled["id"]: once_disabled,
        periodic_enabled["id"]: periodic_enabled,
        periodic_disabled["id"]: periodic_disabled,
    }
    our_ids = set(schedules)

    def derived(item: dict) -> str:
        if item["kind"] == "periodic":
            return "enabled" if item["enabled"] else "disabled"
        if item["enabled"]:
            return "enabled"
        return "published" if item["last_run_at"] is not None else "disabled"

    assert {sid: derived(item) for sid, item in schedules.items()} == {
        once_published["id"]: "published",
        once_republish_source["id"]: "enabled",
        periodic_triggered["id"]: "disabled",
        once_enabled["id"]: "enabled",
        once_disabled["id"]: "disabled",
        periodic_enabled["id"]: "enabled",
        periodic_disabled["id"]: "disabled",
    }

    async def query(**params):
        response = await client.get(
            "/api/admin/task-schedules",
            params={"limit": 100, **params},
            headers=admin["headers"],
        )
        assert response.status_code == 200, (params, response.text)
        return response.json()

    def ours(body: dict) -> set:
        return {item["id"] for item in body["items"] if item["id"] in our_ids}

    full = await query()
    assert ours(full) == our_ids
    assert ours(await query(status="all")) == our_ids
    # 响应不新增 status 字段（派生只读语义）
    schedule_fields = {
        "id", "kind", "title", "description", "target_group_id", "target_tags",
        "target_post_count", "post_requirements", "allowed_user_ids", "run_at",
        "interval", "unit", "unique", "enabled", "next_run_at", "last_run_at",
        "last_task_id", "last_result", "created_by", "created_by_username",
        "created_at", "updated_at",
    }
    sample = next(item for item in full["items"] if item["id"] == once_enabled["id"])
    assert set(sample.keys()) == schedule_fields and "status" not in sample

    expected_enabled = {
        once_republish_source["id"], once_enabled["id"], periodic_enabled["id"]
    }
    expected_published = {once_published["id"]}
    expected_disabled = {
        periodic_triggered["id"], once_disabled["id"], periodic_disabled["id"]
    }
    assert ours(await query(status="enabled")) == expected_enabled
    assert ours(await query(status="published")) == expected_published
    assert ours(await query(status="disabled")) == expected_disabled

    # 与 kind/enabled 取交集
    assert ours(await query(kind="once", status="enabled")) == {
        once_republish_source["id"], once_enabled["id"]
    }
    assert ours(await query(kind="once", status="published")) == expected_published
    assert ours(await query(kind="once", status="disabled")) == {once_disabled["id"]}
    assert ours(await query(kind="periodic", status="enabled")) == {periodic_enabled["id"]}
    assert ours(await query(kind="periodic", status="disabled")) == {
        periodic_triggered["id"], periodic_disabled["id"]
    }
    assert ours(await query(enabled="false", status="disabled")) == expected_disabled
    assert ours(await query(enabled="true", status="enabled")) == expected_enabled
    assert ours(await query(enabled="false", status="published")) == expected_published

    # 不适用组合合法但为空（不报错）
    periodic_published = await query(kind="periodic", status="published")
    assert periodic_published["items"] == [] and periodic_published["total"] == 0
    enabled_published = await query(enabled="true", status="published")
    assert enabled_published["items"] == [] and enabled_published["total"] == 0
    once_enabled_published = await query(kind="once", enabled="true", status="published")
    assert once_enabled_published["items"] == [] and once_enabled_published["total"] == 0

    # 排序保持 created_at 倒序（同时间 id 倒序）
    ours_rows = [item for item in full["items"] if item["id"] in our_ids]
    assert [(as_dt(item["created_at"]), item["id"]) for item in ours_rows] == sorted(
        [(as_dt(item["created_at"]), item["id"]) for item in schedules.values()],
        reverse=True,
    )

    # status + 分页：total 为同口径总数，不受 limit/offset 影响
    all_disabled = await query(status="disabled")
    disabled_total = all_disabled["total"]
    assert disabled_total >= len(expected_disabled) and disabled_total == len(all_disabled["items"])
    all_disabled_ids = [item["id"] for item in all_disabled["items"]]
    paged_ids = []
    offset = 0
    while True:
        page = await client.get(
            "/api/admin/task-schedules",
            params={"status": "disabled", "limit": 1, "offset": offset},
            headers=admin["headers"],
        )
        assert page.status_code == 200 and page.json()["total"] == disabled_total
        if not page.json()["items"]:
            break
        paged_ids.extend(item["id"] for item in page.json()["items"])
        offset += 1
    assert paged_ids == all_disabled_ids
    beyond = await query(status="disabled", limit=5, offset=disabled_total + 10)
    assert beyond["items"] == [] and beyond["total"] == disabled_total

    # 非法 status 值 → 422
    for bad_status in ("bad", "allx", ""):
        response = await client.get(
            "/api/admin/task-schedules",
            params={"status": bad_status},
            headers=admin["headers"],
        )
        assert response.status_code == 422, (bad_status, response.text)


@pytest.mark.asyncio
async def test_published_once_republish_preserves_history_and_retriggers(
    client, admin, agent, groups
):
    adapter = db_manager.db
    group_id = await create_group(adapter, groups)
    t0 = future_time(1).replace(microsecond=0)
    created = await _create_schedule(
        client,
        admin,
        schedule_payload(
            t0,
            title="旧模板",
            description="旧描述",
            target_group_id=group_id,
            target_tags=["旧标签"],
            target_post_count=0,
            allowed_user_ids=[agent["id"]],
        ),
    )
    assert (await TaskScheduler().run_once(now=t0))["created"] >= 1
    published = (
        await client.get(f"/api/admin/task-schedules/{created['id']}", headers=admin["headers"])
    ).json()
    assert published["enabled"] is False and published["next_run_at"] is None
    assert as_dt(published["last_run_at"]) == t0
    assert published["last_result"] == "created"
    first_task_id = published["last_task_id"]
    assert first_task_id
    first_task = await fetch_task_row(adapter, first_task_id)
    assert first_task["title"] == "旧模板" and first_task["schedule_id"] == created["id"]

    # 已发布 once 编辑：保存即再次发布（kind 仍 once、enabled=true → 回“启用中”）
    t1 = future_time(4).replace(microsecond=0)
    updated = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(
            t1,
            title="新模板",
            description="新描述",
            target_group_id=group_id,
            target_tags=["新标签"],
            target_post_count=0,
            allowed_user_ids=[],
        ),
        headers=admin["headers"],
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["kind"] == "once" and body["enabled"] is True
    assert as_dt(body["run_at"]) == t1 and as_dt(body["next_run_at"]) == t1
    assert body["title"] == "新模板" and body["description"] == "新描述"
    assert body["target_group_id"] == group_id
    assert body["target_tags"] == ["新标签"] and body["allowed_user_ids"] == []
    assert body["target_post_count"] == 0
    # 保留上次触发/任务历史与创建信息
    assert as_dt(body["last_run_at"]) == t0
    assert body["last_task_id"] == first_task_id and body["last_result"] == "created"
    assert body["created_at"] == published["created_at"]
    assert body["created_by"] == published["created_by"]
    assert as_dt(body["updated_at"]).tzinfo is not None
    # 已生成的旧任务不随排程编辑改变
    first_after = await fetch_task_row(adapter, first_task_id)
    assert first_after["title"] == "旧模板" and first_after["schedule_id"] == created["id"]

    enabled_list = await client.get(
        "/api/admin/task-schedules",
        params={"status": "enabled", "limit": 100},
        headers=admin["headers"],
    )
    assert any(item["id"] == created["id"] for item in enabled_list.json()["items"])
    published_list = await client.get(
        "/api/admin/task-schedules",
        params={"status": "published", "limit": 100},
        headers=admin["headers"],
    )
    assert all(item["id"] != created["id"] for item in published_list.json()["items"])
    # 已生成过任务的排程仍不可删除
    assert (
        await client.delete(f"/api/admin/task-schedules/{created['id']}", headers=admin["headers"])
    ).status_code == 409

    # 到点再次触发：新任务按新模板创建，排程回“已发布”
    summary2 = await TaskScheduler().run_once(now=t1)
    assert summary2["created"] >= 1 and summary2["errors"] == 0
    row2 = await fetch_schedule_row(adapter, created["id"])
    assert row2["enabled"] is False and row2["next_run_at"] is None
    assert as_dt(row2["last_run_at"]) == t1 and row2["last_result"] == "created"
    assert row2["last_task_id"] != first_task_id
    second_task = await fetch_task_row(adapter, row2["last_task_id"])
    assert second_task["title"] == "新模板" and second_task["description"] == "新描述"
    assert second_task["target_group_id"] == group_id
    assert second_task["target_tags"] == ["新标签"] and second_task["allowed_user_ids"] == []
    assert second_task["target_post_count"] == 0
    assert second_task["schedule_id"] == created["id"]
    assert second_task["publisher_id"] == admin["id"]
    assert as_dt(second_task["created_at"]) == t1
    assert await adapter.count_tasks_by_schedule(created["id"]) == 2


@pytest.mark.asyncio
async def test_published_once_update_constraints(client, admin):
    adapter = db_manager.db
    t0 = future_time(1).replace(microsecond=0)
    created = await _create_schedule(client, admin, schedule_payload(t0, title="已发布原"))
    assert (await TaskScheduler().run_once(now=t0))["created"] >= 1
    before = await fetch_schedule_row(adapter, created["id"])
    future = future_time(5).replace(microsecond=0)
    past = datetime.now(UTC) - timedelta(minutes=5)
    naive_past = past.replace(tzinfo=None)

    # kind 必须保持 once，否则 409（即使同时 enabled=false 也先 409）
    for payload in (
        schedule_payload(future, kind="periodic", interval=1, unit="hour", title="改周期"),
        schedule_payload(
            future, kind="periodic", interval=1, unit="hour", title="改周期停用", enabled=False
        ),
    ):
        response = await client.put(
            f"/api/admin/task-schedules/{created['id']}", json=payload, headers=admin["headers"]
        )
        assert response.status_code == 409, (payload, response.text)
        assert "已发布的一次性定时任务不能改为周期任务" in response.json()["detail"]

    # enabled 必须保持 true，否则 400
    disabled_attempt = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(future, title="想停用", enabled=False),
        headers=admin["headers"],
    )
    assert disabled_attempt.status_code == 400, disabled_attempt.text
    assert "必须保持启用" in disabled_attempt.json()["detail"]

    # run_at 必须严格晚于当前时间（aware/naive/当下）
    for bad_run_at in (past, naive_past, datetime.now(UTC)):
        response = await client.put(
            f"/api/admin/task-schedules/{created['id']}",
            json=schedule_payload(bad_run_at, title="过去时间"),
            headers=admin["headers"],
        )
        assert response.status_code == 400, (bad_run_at, response.text)
        assert "晚于当前时间" in response.json()["detail"]

    # 失败尝试零变更
    after = await fetch_schedule_row(adapter, created["id"])
    assert after["kind"] == "once" and after["enabled"] is False
    assert after["next_run_at"] is None and after["title"] == "已发布原"
    assert after["last_run_at"] == before["last_run_at"]
    assert after["last_task_id"] == before["last_task_id"]
    assert after["last_result"] == "created"
    assert after["updated_at"] == before["updated_at"]

    # 已触发过的周期排程仍不可改为一次性（既有约束保留）
    t_periodic = future_time(2).replace(microsecond=0)
    periodic = await _create_schedule(
        client,
        admin,
        schedule_payload(
            t_periodic, kind="periodic", interval=1, unit="hour", title="周期触发"
        ),
    )
    assert (await TaskScheduler().run_once(now=t_periodic))["created"] >= 1
    converted = await client.put(
        f"/api/admin/task-schedules/{periodic['id']}",
        json=schedule_payload(future, title="转一次性"),
        headers=admin["headers"],
    )
    assert converted.status_code == 409, converted.text
    periodic_row = await fetch_schedule_row(adapter, periodic["id"])
    assert periodic_row["kind"] == "periodic" and periodic_row["title"] == "周期触发"


@pytest.mark.asyncio
async def test_once_run_at_must_be_future_on_all_paths_and_periodic_keeps_anchor(client, admin):
    past = datetime.now(UTC) - timedelta(hours=1)
    naive_past = past.replace(tzinfo=None)

    # 创建：启用/停用、aware/naive 过去与当下均 400（naive 按 UTC）
    for run_at in (past, naive_past, datetime.now(UTC), datetime.now(UTC).replace(tzinfo=None)):
        for enabled in (True, False):
            response = await client.post(
                "/api/admin/task-schedules",
                json=schedule_payload(run_at, title="过去一次", enabled=enabled),
                headers=admin["headers"],
            )
            assert response.status_code == 400, (run_at, enabled, response.text)
            assert "晚于当前时间" in response.json()["detail"]

    # naive 未来按 UTC 解释
    naive_future = (datetime.now(UTC) + timedelta(hours=2)).replace(tzinfo=None, microsecond=0)
    naive_created = await _create_schedule(
        client, admin, schedule_payload(naive_future, title="naive 未来")
    )
    assert as_dt(naive_created["run_at"]) == naive_future.replace(tzinfo=UTC)

    # 未触发 once：编辑启用/停用 run_at 过去均 400，状态零变更
    t0 = future_time(5).replace(microsecond=0)
    created = await _create_schedule(client, admin, schedule_payload(t0, title="未触发"))
    for enabled in (True, False):
        response = await client.put(
            f"/api/admin/task-schedules/{created['id']}",
            json=schedule_payload(past, enabled=enabled, title="改过去"),
            headers=admin["headers"],
        )
        assert response.status_code == 400, (enabled, response.text)
        assert "晚于当前时间" in response.json()["detail"]
    row = await fetch_schedule_row(db_manager.db, created["id"])
    assert row["enabled"] is True and as_dt(row["run_at"]) == t0 and row["title"] == "未触发"

    # 停用（未来 run_at）合法；停用态想用过期 run_at 启用仍 400
    t_future = future_time(6).replace(microsecond=0)
    disabled = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(t_future, enabled=False, title="停用但未来"),
        headers=admin["headers"],
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False and disabled.json()["next_run_at"] is None
    blocked = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(past, enabled=True, title="过去启用"),
        headers=admin["headers"],
    )
    assert blocked.status_code == 400 and "晚于当前时间" in blocked.json()["detail"]

    # 周期任务保持现状：创建须晚于当前；更新允许过去锚点（启用重算、停用可保留过去）
    periodic_past_create = await client.post(
        "/api/admin/task-schedules",
        json=schedule_payload(past, kind="periodic", interval=1, unit="hour"),
        headers=admin["headers"],
    )
    assert periodic_past_create.status_code == 400
    anchor = future_time(7).replace(microsecond=0)
    periodic = await _create_schedule(
        client,
        admin,
        schedule_payload(
            anchor, kind="periodic", interval=1, unit="hour", title="周期锚点"
        ),
    )
    past_anchor = (datetime.now(UTC) - timedelta(hours=2, minutes=15)).replace(microsecond=0)
    updated = await client.put(
        f"/api/admin/task-schedules/{periodic['id']}",
        json=schedule_payload(
            past_anchor, kind="periodic", interval=1, unit="hour", title="过去锚点"
        ),
        headers=admin["headers"],
    )
    assert updated.status_code == 200, updated.text
    assert as_dt(updated.json()["run_at"]) == past_anchor
    assert as_dt(updated.json()["next_run_at"]) == past_anchor + timedelta(hours=3)
    disabled_periodic = await client.put(
        f"/api/admin/task-schedules/{periodic['id']}",
        json=schedule_payload(
            past_anchor,
            kind="periodic",
            interval=1,
            unit="hour",
            enabled=False,
        ),
        headers=admin["headers"],
    )
    assert disabled_periodic.status_code == 200, disabled_periodic.text
    assert disabled_periodic.json()["enabled"] is False
    assert disabled_periodic.json()["next_run_at"] is None


@pytest.mark.asyncio
async def test_quantity_zero_regression_tasks_and_schedules(client, admin):
    # 任务模板：默认 1；0 允许（要求必须为空）；null 不限制；0–10000 边界
    default_task = await client.post(
        "/api/admin/tasks", json=task_payload(title="数量默认"), headers=admin["headers"]
    )
    assert default_task.status_code == 201, default_task.text
    assert default_task.json()["target_post_count"] == 1

    zero_task = await client.post(
        "/api/admin/tasks",
        json=task_payload(title="零篇", target_post_count=0, post_requirements=[]),
        headers=admin["headers"],
    )
    assert zero_task.status_code == 201, zero_task.text
    assert zero_task.json()["target_post_count"] == 0

    zero_bad = await client.post(
        "/api/admin/tasks",
        json=task_payload(
            title="零篇带要求", target_post_count=0, post_requirements=[{"title": "x"}]
        ),
        headers=admin["headers"],
    )
    assert zero_bad.status_code == 400, zero_bad.text

    null_task = await client.post(
        "/api/admin/tasks",
        json=task_payload(
            title="不限制",
            target_post_count=None,
            post_requirements=[{"title": "x"}, {"tags": ["y"]}],
        ),
        headers=admin["headers"],
    )
    assert null_task.status_code == 201, null_task.text
    assert null_task.json()["target_post_count"] is None

    max_task = await client.post(
        "/api/admin/tasks",
        json=task_payload(title="上限", target_post_count=10000),
        headers=admin["headers"],
    )
    assert max_task.status_code == 201 and max_task.json()["target_post_count"] == 10000
    for bad_count in (-1, 10001):
        response = await client.post(
            "/api/admin/tasks",
            json=task_payload(target_post_count=bad_count),
            headers=admin["headers"],
        )
        assert response.status_code == 422, (bad_count, response.text)

    # 任务编辑：改 0 可；0 + 非空要求 400
    task_id = default_task.json()["id"]
    updated_zero = await client.put(
        f"/api/admin/tasks/{task_id}",
        json=task_payload(title="改零篇", target_post_count=0),
        headers=admin["headers"],
    )
    assert updated_zero.status_code == 200 and updated_zero.json()["target_post_count"] == 0
    updated_zero_bad = await client.put(
        f"/api/admin/tasks/{task_id}",
        json=task_payload(
            title="改零篇带要求", target_post_count=0, post_requirements=[{"title": "x"}]
        ),
        headers=admin["headers"],
    )
    assert updated_zero_bad.status_code == 400, updated_zero_bad.text

    # 排程模板（once / periodic）：同样默认 1、0 允许、0+要求 400、null 允许、边界 422
    for kind, extra in (("once", {}), ("periodic", {"interval": 1, "unit": "hour"})):
        default_schedule = await _create_schedule(
            client,
            admin,
            schedule_payload(
                future_time(2), kind=kind, title=f"默认 {kind}", **extra
            ),
        )
        assert default_schedule["target_post_count"] == 1

        zero_schedule = await _create_schedule(
            client,
            admin,
            schedule_payload(
                future_time(2),
                kind=kind,
                title=f"零篇 {kind}",
                target_post_count=0,
                post_requirements=[],
                **extra,
            ),
        )
        assert zero_schedule["target_post_count"] == 0

        zero_schedule_bad = await client.post(
            "/api/admin/task-schedules",
            json=schedule_payload(
                future_time(2),
                kind=kind,
                title=f"零篇带要求 {kind}",
                target_post_count=0,
                post_requirements=[{"title": "x"}],
                **extra,
            ),
            headers=admin["headers"],
        )
        assert zero_schedule_bad.status_code == 400, (kind, zero_schedule_bad.text)

        null_schedule = await _create_schedule(
            client,
            admin,
            schedule_payload(
                future_time(2),
                kind=kind,
                title=f"不限制 {kind}",
                target_post_count=None,
                post_requirements=[{"tags": ["y"]}],
                **extra,
            ),
        )
        assert null_schedule["target_post_count"] is None

        for bad_count in (-1, 10001):
            response = await client.post(
                "/api/admin/task-schedules",
                json=schedule_payload(
                    future_time(2), kind=kind, target_post_count=bad_count, **extra
                ),
                headers=admin["headers"],
            )
            assert response.status_code == 422, (kind, bad_count, response.text)

        updated_schedule_zero = await client.put(
            f"/api/admin/task-schedules/{default_schedule['id']}",
            json=schedule_payload(
                future_time(3),
                kind=kind,
                title=f"改零篇 {kind}",
                target_post_count=0,
                post_requirements=[],
                **extra,
            ),
            headers=admin["headers"],
        )
        assert updated_schedule_zero.status_code == 200, updated_schedule_zero.text
        assert updated_schedule_zero.json()["target_post_count"] == 0

        updated_schedule_bad = await client.put(
            f"/api/admin/task-schedules/{default_schedule['id']}",
            json=schedule_payload(
                future_time(3),
                kind=kind,
                title=f"改零篇带要求 {kind}",
                target_post_count=0,
                post_requirements=[{"title": "x"}],
                **extra,
            ),
            headers=admin["headers"],
        )
        assert updated_schedule_bad.status_code == 400, (kind, updated_schedule_bad.text)


# ═══════════════ 删除 ═══════════════

@pytest.mark.asyncio
async def test_schedule_delete_rules(client, admin):
    once = await _create_schedule(client, admin, schedule_payload(future_time(), title="可删 once"))
    deleted = await client.delete(f"/api/admin/task-schedules/{once['id']}", headers=admin["headers"])
    assert deleted.status_code == 204 and deleted.content == b""
    assert (await client.get(f"/api/admin/task-schedules/{once['id']}", headers=admin["headers"])).status_code == 404
    assert (await client.delete(f"/api/admin/task-schedules/{once['id']}", headers=admin["headers"])).status_code == 404

    periodic = await _create_schedule(
        client, admin, schedule_payload(future_time(), kind="periodic", interval=1, unit="hour", title="可删周期")
    )
    assert (await client.delete(f"/api/admin/task-schedules/{periodic['id']}", headers=admin["headers"])).status_code == 204

    # 已生成任务：once / periodic 均不可删，停用后仍不可删
    run_at = future_time(1).replace(microsecond=0)
    triggered_once = await _create_schedule(client, admin, schedule_payload(run_at, title="已触发 once"))
    triggered_periodic = await _create_schedule(
        client, admin, schedule_payload(run_at, kind="periodic", interval=1, unit="hour", title="已触发周期")
    )
    summary = await TaskScheduler().run_once(now=run_at)
    assert summary["created"] >= 2
    for schedule in (triggered_once, triggered_periodic):
        blocked = await client.delete(f"/api/admin/task-schedules/{schedule['id']}", headers=admin["headers"])
        assert blocked.status_code == 409, blocked.text
        assert "停用" in blocked.json()["detail"]
    # 停用已触发的周期排程后仍不可删（保留历史关联）
    disabled = await client.put(
        f"/api/admin/task-schedules/{triggered_periodic['id']}",
        json=schedule_payload(
            run_at, kind="periodic", interval=1, unit="hour", title="已触发周期", enabled=False
        ),
        headers=admin["headers"],
    )
    assert disabled.status_code == 200, disabled.text
    still_blocked = await client.delete(
        f"/api/admin/task-schedules/{triggered_periodic['id']}", headers=admin["headers"]
    )
    assert still_blocked.status_code == 409

    assert (await client.delete(f"/api/admin/task-schedules/{uuid4()}", headers=admin["headers"])).status_code == 404
    assert (await client.delete("/api/admin/task-schedules/not-a-uuid", headers=admin["headers"])).status_code == 404


# ═══════════════ 类型切换 / 生成任务 ═══════════════

@pytest.mark.asyncio
async def test_schedule_kind_switch_and_generated_task_fields(client, admin, agent, groups):
    adapter = db_manager.db
    group_id = await create_group(adapter, groups)
    t0 = future_time(1).replace(microsecond=0)
    t1 = future_time(6).replace(microsecond=0)
    t2 = future_time(8).replace(microsecond=0)
    created = await _create_schedule(client, admin, schedule_payload(t0, title="切换排程"))

    # once → periodic → once（未触发可自由切换）
    to_periodic = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(t1, kind="periodic", interval=1, unit="day", title="切换排程"),
        headers=admin["headers"],
    )
    assert to_periodic.status_code == 200, to_periodic.text
    assert to_periodic.json()["interval"] == 1 and to_periodic.json()["unit"] == "day"
    assert as_dt(to_periodic.json()["next_run_at"]) == t1

    to_once = await client.put(
        f"/api/admin/task-schedules/{created['id']}",
        json=schedule_payload(
            t2,
            title="生成任务模板",
            description="模板描述",
            target_group_id=group_id,
            target_tags=["公共", "甲"],
            target_post_count=2,
            post_requirements=[{"title": "首篇", "tags": ["乙"]}],
            allowed_user_ids=[agent["id"]],
        ),
        headers=admin["headers"],
    )
    assert to_once.status_code == 200, to_once.text
    body = to_once.json()
    assert body["kind"] == "once" and body["interval"] is None and body["unit"] is None
    assert body["unique"] is False and as_dt(body["next_run_at"]) == t2

    summary = await TaskScheduler().run_once(now=t2)
    assert summary["created"] >= 1
    schedule_row = await fetch_schedule_row(adapter, created["id"])
    task_id = schedule_row["last_task_id"]
    assert task_id and schedule_row["last_result"] == "created"
    task = await fetch_task_row(adapter, task_id)
    assert task["schedule_id"] == created["id"]
    assert task["publisher_id"] == admin["id"]
    assert task["title"] == "生成任务模板" and task["description"] == "模板描述"
    assert task["target_group_id"] == group_id
    assert task["target_tags"] == ["公共", "甲"]
    assert task["target_post_count"] == 2
    assert task["post_requirements"] == [{"title": "首篇", "tags": ["乙"]}]
    assert task["allowed_user_ids"] == [agent["id"]]
    assert task["status"] == "open" and task["progress"] == ""
    assert as_dt(task["created_at"]) == t2 and as_dt(task["updated_at"]) == t2

    # 任务详情/筛选可见 schedule_id
    detail = await client.get(f"/api/tasks/{task_id}", headers=admin["headers"])
    assert detail.status_code == 200, detail.text
    assert detail.json()["schedule_id"] == created["id"]
    assert detail.json()["target_group_name"]
    filtered = await client.get(
        "/api/tasks", params={"scope": "all", "schedule_id": created["id"]}, headers=admin["headers"]
    )
    assert [t["id"] for t in filtered.json()["items"]] == [task_id]

    # 生成的 open 任务仍可被管理员编辑/取消，但不可删除
    editable = await client.put(
        f"/api/admin/tasks/{task_id}",
        json=task_payload(title="编辑生成任务", target_post_count=0),
        headers=admin["headers"],
    )
    assert editable.status_code == 200, editable.text
    assert editable.json()["schedule_id"] == created["id"]
    assert (await client.delete(f"/api/admin/tasks/{task_id}", headers=admin["headers"])).status_code == 409
    cancelled = await client.post(f"/api/admin/tasks/{task_id}/cancel", headers=admin["headers"])
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert (await client.delete(f"/api/admin/task-schedules/{created['id']}", headers=admin["headers"])).status_code == 409
