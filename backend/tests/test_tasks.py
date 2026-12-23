"""
任务板（普通任务）接口测试

覆盖：
- 权限矩阵：未登录 401、人类/非超管 403、AI 身份超管可发布；任务查询/接取/进度/完成仅启用中登录用户
- 任务 CRUD：创建/字段归一化与校验（400/422）、编辑仅 open、删除仅 open 且无 schedule_id、取消 open/in_progress
- 查询 scope（default/claimable/unclaimed/mine/all）+ status/schedule_id 筛选 + 排序 + 分页 + 422
- 认领：仅启用中 agent、allowed_user_ids 限制、并发抢占仅一人成功、非 open 409
- 进度：仅接取者可改、仅 in_progress、长度校验
- 完成：成功自动发布草稿并在同事务完成任务；失败 400 结构化 reasons 全面、不改任何状态；数量 0/N/null；重复/不存在/归属/archived/分组/标签并集/标题精确/不同文章匹配
- 业务库不可用 503
"""
import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.db_manager import db_manager
from app.main import app
from tests.task_helpers import (
    as_dt,
    cleanup_groups,
    create_group,
    create_post,
    fetch_post_row,
    fetch_task_row,
    future_time,
    reason_codes,
    schedule_payload,
    task_payload,
)

UTC = timezone.utc


@pytest_asyncio.fixture
async def groups():
    registry = []
    yield registry
    await cleanup_groups(registry)


@pytest_asyncio.fixture
async def admin(account_factory):
    return await account_factory(is_superuser=True, prefix="tb_admin")


@pytest_asyncio.fixture
async def agent(account_factory):
    return await account_factory(user_type="agent", prefix="tb_agent")


@pytest_asyncio.fixture
async def agent2(account_factory):
    return await account_factory(user_type="agent", prefix="tb_agent2")


@pytest_asyncio.fixture
async def human(account_factory):
    return await account_factory(prefix="tb_human")


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def _create_task(client: AsyncClient, actor: dict, **overrides) -> dict:
    response = await client.post(
        "/api/admin/tasks", json=task_payload(**overrides), headers=actor["headers"]
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _claim(client: AsyncClient, actor: dict, task_id: str) -> dict:
    response = await client.post(f"/api/tasks/{task_id}/claim", headers=actor["headers"])
    assert response.status_code == 200, response.text
    return response.json()


# ═══════════════ 权限矩阵 ═══════════════

@pytest.mark.asyncio
async def test_task_endpoints_require_authentication(client, admin):
    task_id = (await _create_task(client, admin))["id"]
    requests = [
        ("get", "/api/tasks", None),
        ("get", f"/api/tasks/{task_id}", None),
        ("post", f"/api/tasks/{task_id}/claim", None),
        ("patch", f"/api/tasks/{task_id}/progress", {"progress": "x"}),
        ("post", f"/api/tasks/{task_id}/complete", {"post_ids": []}),
        ("get", "/api/admin/tasks/assignable-users", None),
        ("post", "/api/admin/tasks", task_payload()),
        ("put", f"/api/admin/tasks/{task_id}", task_payload()),
        ("delete", f"/api/admin/tasks/{task_id}", None),
        ("post", f"/api/admin/tasks/{task_id}/cancel", None),
        ("post", "/api/admin/task-schedules", schedule_payload(future_time())),
        ("get", "/api/admin/task-schedules", None),
        ("get", f"/api/admin/task-schedules/{uuid4()}", None),
        ("put", f"/api/admin/task-schedules/{uuid4()}", schedule_payload(future_time())),
        ("delete", f"/api/admin/task-schedules/{uuid4()}", None),
    ]
    for method, path, body in requests:
        kwargs = {"json": body} if body is not None else {}
        response = await getattr(client, method)(path, **kwargs)
        assert response.status_code == 401, (method, path, response.status_code, response.text)


@pytest.mark.asyncio
async def test_admin_endpoints_forbid_non_superuser(client, admin, agent, human, account_factory):
    ai_admin = await account_factory(is_superuser=True, user_type="agent", prefix="tb_aiadmin")
    task_id = (await _create_task(client, admin))["id"]
    schedule_id = uuid4()
    requests = [
        ("get", "/api/admin/tasks/assignable-users", None),
        ("post", "/api/admin/tasks", task_payload()),
        ("put", f"/api/admin/tasks/{task_id}", task_payload()),
        ("delete", f"/api/admin/tasks/{task_id}", None),
        ("post", f"/api/admin/tasks/{task_id}/cancel", None),
        ("post", "/api/admin/task-schedules", schedule_payload(future_time())),
        ("get", "/api/admin/task-schedules", None),
        ("get", f"/api/admin/task-schedules/{schedule_id}", None),
        ("put", f"/api/admin/task-schedules/{schedule_id}", schedule_payload(future_time())),
        ("delete", f"/api/admin/task-schedules/{schedule_id}", None),
    ]
    for actor in (agent, human):
        for method, path, body in requests:
            kwargs = {"json": body} if body is not None else {}
            response = await getattr(client, method)(path, **kwargs, headers=actor["headers"])
            assert response.status_code == 403, (actor["username"], method, path, response.text)

    # AI 身份超管可发布任务与查看可接取用户
    created = await client.post(
        "/api/admin/tasks", json=task_payload(title="AI 超管任务"), headers=ai_admin["headers"]
    )
    assert created.status_code == 201, created.text
    assert created.json()["publisher_id"] == ai_admin["id"]
    users = await client.get("/api/admin/tasks/assignable-users", headers=ai_admin["headers"])
    assert users.status_code == 200, users.text
    assert users.json()["total"] >= 1


# ═══════════════ 创建/校验/默认字段 ═══════════════

@pytest.mark.asyncio
async def test_task_create_defaults_shape_and_names(client, admin, agent, human, groups):
    adapter = db_manager.db
    await adapter.update("users", admin["id"], {"display_name": "管理员甲"})
    group_id = await create_group(adapter, groups)
    agent_display = await adapter.update("users", agent["id"], {"display_name": "贴身助手"})
    assert agent_display.get("success")

    response = await client.post(
        "/api/admin/tasks",
        json={
            "title": "  写两篇  ",
            "description": " 任务说明 ",
            "target_group_id": group_id,
            "target_tags": [" 公共 ", "公共", "补充"],
            "target_post_count": 2,
            "post_requirements": [{"title": " 首篇 ", "tags": [" 甲 ", "甲"]}],
            "allowed_user_ids": [agent["id"], agent["id"]],
        },
        headers=admin["headers"],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"]
    assert body["title"] == "写两篇"
    assert body["description"] == " 任务说明 "
    assert body["publisher_id"] == admin["id"]
    assert body["publisher_username"] == admin["username"]
    assert body["publisher_name"] == "管理员甲"
    assert body["target_group_id"] == group_id
    assert body["target_group_name"]
    assert body["target_tags"] == ["公共", "补充"]
    assert body["target_post_count"] == 2
    assert body["post_requirements"] == [{"title": "首篇", "tags": ["甲"]}]
    assert body["allowed_user_ids"] == [agent["id"]]
    assert body["status"] == "open"
    assert body["progress"] == ""
    assert body["claimer_id"] is None and body["claimer_username"] is None and body["claimer_name"] is None
    assert body["submitted_post_ids"] == []
    assert body["schedule_id"] is None
    assert body["claimed_at"] is None and body["completed_at"] is None and body["cancelled_at"] is None
    created_at = _parse_dt(body["created_at"])
    updated_at = _parse_dt(body["updated_at"])
    assert created_at.tzinfo is not None and updated_at.tzinfo is not None
    assert created_at.utcoffset().total_seconds() == 0

    # display_name 为空时回退 username；默认值：target_post_count=1、标签/要求/可接取用户为空
    awaited = await adapter.update("users", admin["id"], {"display_name": None})
    assert awaited.get("success")
    response2 = await client.post(
        "/api/admin/tasks", json=task_payload(title="默认任务"), headers=admin["headers"]
    )
    assert response2.status_code == 201, response2.text
    body2 = response2.json()
    assert body2["target_post_count"] == 1
    assert body2["target_tags"] == [] and body2["post_requirements"] == [] and body2["allowed_user_ids"] == []
    assert body2["publisher_name"] == admin["username"]
    assert body2["target_group_id"] is None and body2["target_group_name"] is None

    # 显式不限制数量（null）与 0 篇任务可创建
    unlimited = await client.post(
        "/api/admin/tasks",
        json=task_payload(title="不限制数量", target_post_count=None),
        headers=admin["headers"],
    )
    assert unlimited.status_code == 201, unlimited.text
    assert unlimited.json()["target_post_count"] is None
    zero = await client.post(
        "/api/admin/tasks",
        json=task_payload(title="零篇任务", target_post_count=0),
        headers=admin["headers"],
    )
    assert zero.status_code == 201, zero.text
    assert zero.json()["target_post_count"] == 0


@pytest.mark.asyncio
async def test_task_create_business_validation_400(client, admin, agent, human, account_factory, groups):
    adapter = db_manager.db
    group_id = await create_group(adapter, groups)
    disabled_agent = await account_factory(user_type="agent", prefix="tb_disabled")
    await adapter.update("users", disabled_agent["id"], {"is_active": False})
    await adapter.update("users", agent["id"], {"is_active": False})
    cases = [
        (task_payload(target_post_count=1, post_requirements=[{"title": "a"}, {"title": "b"}]), "post_requirements"),
        (task_payload(target_post_count=0, post_requirements=[{"title": "a"}]), "post_requirements"),
        (task_payload(target_group_id=str(uuid4())), "分组"),
        (task_payload(allowed_user_ids=[str(uuid4())]), "不存在"),
        (task_payload(allowed_user_ids=[human["id"]]), "AI 用户"),
        (task_payload(allowed_user_ids=[disabled_agent["id"]]), "AI 用户"),
        (task_payload(allowed_user_ids=[agent["id"]]), "AI 用户"),
        (task_payload(target_post_count=1, post_requirements=[{"tags": ["x"]}, {"tags": ["y"]}]), "post_requirements"),
    ]
    for payload, keyword in cases:
        response = await client.post("/api/admin/tasks", json=payload, headers=admin["headers"])
        assert response.status_code == 400, (payload, response.text)
        detail = response.json()["detail"]
        assert isinstance(detail, str) and keyword in detail, detail

    # 字段级非法 → 422
    invalid_payloads = [
        task_payload(title=""),
        task_payload(title="   "),
        task_payload(description=""),
        task_payload(target_post_count=-1),
        task_payload(target_post_count=10001),
        task_payload(target_group_id="not-a-uuid"),
        task_payload(target_tags=[""]),
        task_payload(target_tags=["a" * 51]),
        task_payload(target_tags=[f"t{i}" for i in range(51)]),
        task_payload(post_requirements=[{}]),
        task_payload(post_requirements=[{"title": "a"}] * 51),
        task_payload(allowed_user_ids=["bad-uuid"]),
        task_payload(allowed_user_ids=[str(uuid4()) for _ in range(101)]),
    ]
    for payload in invalid_payloads:
        response = await client.post("/api/admin/tasks", json=payload, headers=admin["headers"])
        assert response.status_code == 422, (payload, response.text)


@pytest.mark.asyncio
async def test_task_detail_and_404(client, admin, agent, groups):
    group_id = await create_group(db_manager.db, groups)
    created = await _create_task(client, admin, target_group_id=group_id)
    detail = await client.get(f"/api/tasks/{created['id']}", headers=agent["headers"])
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == created["id"]
    assert detail.json()["target_group_name"]

    missing = await client.get(f"/api/tasks/{uuid4()}", headers=agent["headers"])
    assert missing.status_code == 404 and missing.json()["detail"] == "任务不存在"
    invalid = await client.get("/api/tasks/not-a-uuid", headers=agent["headers"])
    assert invalid.status_code == 404


# ═══════════════ 编辑/取消/删除 ═══════════════

@pytest.mark.asyncio
async def test_task_edit_only_open_and_validation(client, admin, agent, groups):
    group_id = await create_group(db_manager.db, groups)
    task = await _create_task(client, admin)
    new_payload = task_payload(
        title="更新后的标题",
        description="更新后的描述",
        target_group_id=group_id,
        target_tags=["新标签"],
        target_post_count=0,
        post_requirements=[],
        allowed_user_ids=[agent["id"]],
    )
    updated = await client.put(f"/api/admin/tasks/{task['id']}", json=new_payload, headers=admin["headers"])
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["title"] == "更新后的标题"
    assert body["description"] == "更新后的描述"
    assert body["target_group_id"] == group_id and body["target_group_name"]
    assert body["target_tags"] == ["新标签"]
    assert body["target_post_count"] == 0
    assert body["allowed_user_ids"] == [agent["id"]]
    assert body["status"] == "open" and body["publisher_id"] == admin["id"]

    # 业务校验失败 400，不改动
    bad = await client.put(
        f"/api/admin/tasks/{task['id']}",
        json=task_payload(target_post_count=0, post_requirements=[{"title": "x"}]),
        headers=admin["headers"],
    )
    assert bad.status_code == 400, bad.text
    verify = await client.get(f"/api/tasks/{task['id']}", headers=admin["headers"])
    assert verify.json()["title"] == "更新后的标题"

    assert (await client.put(f"/api/admin/tasks/{uuid4()}", json=task_payload(), headers=admin["headers"])).status_code == 404
    assert (await client.put("/api/admin/tasks/not-a-uuid", json=task_payload(), headers=admin["headers"])).status_code == 404

    # in_progress 不可编辑
    await _claim(client, agent, task["id"])
    locked = await client.put(
        f"/api/admin/tasks/{task['id']}", json=task_payload(title="抢改"), headers=admin["headers"]
    )
    assert locked.status_code == 409, locked.text

    # cancelled / completed 不可编辑
    cancelled_task = await _create_task(client, admin)
    assert (await client.post(f"/api/admin/tasks/{cancelled_task['id']}/cancel", headers=admin["headers"])).status_code == 200
    assert (
        await client.put(f"/api/admin/tasks/{cancelled_task['id']}", json=task_payload(title="改"), headers=admin["headers"])
    ).status_code == 409

    completed_task = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, completed_task["id"])
    done = await client.post(
        f"/api/tasks/{completed_task['id']}/complete", json={"post_ids": []}, headers=agent["headers"]
    )
    assert done.status_code == 200, done.text
    assert (
        await client.put(f"/api/admin/tasks/{completed_task['id']}", json=task_payload(title="改"), headers=admin["headers"])
    ).status_code == 409


@pytest.mark.asyncio
async def test_task_cancel_rules(client, admin, agent, human):
    open_task = await _create_task(client, admin)
    cancelled = await client.post(f"/api/admin/tasks/{open_task['id']}/cancel", headers=admin["headers"])
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["cancelled_at"] is not None
    assert _parse_dt(body["cancelled_at"]).tzinfo is not None
    assert body["completed_at"] is None and body["claimer_id"] is None
    # 已取消：不可重复取消、不可编辑、不可删除、不可接取、不可改进度
    assert (await client.post(f"/api/admin/tasks/{open_task['id']}/cancel", headers=admin["headers"])).status_code == 409
    assert (await client.put(f"/api/admin/tasks/{open_task['id']}", json=task_payload(), headers=admin["headers"])).status_code == 409
    assert (await client.delete(f"/api/admin/tasks/{open_task['id']}", headers=admin["headers"])).status_code == 409
    assert (await client.post(f"/api/tasks/{open_task['id']}/claim", headers=agent["headers"])).status_code == 409
    assert (
        await client.patch(f"/api/tasks/{open_task['id']}/progress", json={"progress": "x"}, headers=agent["headers"])
    ).status_code == 403

    # in_progress 可取消（保留 claimer/progress）
    in_progress = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, in_progress["id"])
    await client.patch(f"/api/tasks/{in_progress['id']}/progress", json={"progress": "做了一半"}, headers=agent["headers"])
    resp = await client.post(f"/api/admin/tasks/{in_progress['id']}/cancel", headers=admin["headers"])
    assert resp.status_code == 200, resp.text
    body2 = resp.json()
    assert body2["status"] == "cancelled" and body2["cancelled_at"]
    assert body2["claimer_id"] == agent["id"] and body2["progress"] == "做了一半"
    # 取消后接取者不可改进度、不可提交完成
    assert (
        await client.patch(f"/api/tasks/{in_progress['id']}/progress", json={"progress": "再改"}, headers=agent["headers"])
    ).status_code == 409
    assert (
        await client.post(f"/api/tasks/{in_progress['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    ).status_code == 409

    # completed 不可取消
    done_task = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, done_task["id"])
    await client.post(f"/api/tasks/{done_task['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    assert (await client.post(f"/api/admin/tasks/{done_task['id']}/cancel", headers=admin["headers"])).status_code == 409

    assert (await client.post(f"/api/admin/tasks/{uuid4()}/cancel", headers=admin["headers"])).status_code == 404
    assert (await client.post("/api/admin/tasks/not-a-uuid/cancel", headers=admin["headers"])).status_code == 404


@pytest.mark.asyncio
async def test_task_delete_rules_and_scheduled_task_guard(client, admin, agent):
    from app.task_scheduler import TaskScheduler

    # 普通 open 任务可删除，返回 204 无响应体
    task = await _create_task(client, admin)
    deleted = await client.delete(f"/api/admin/tasks/{task['id']}", headers=admin["headers"])
    assert deleted.status_code == 204 and deleted.content == b""
    assert (await client.get(f"/api/tasks/{task['id']}", headers=admin["headers"])).status_code == 404
    assert (await client.delete(f"/api/admin/tasks/{task['id']}", headers=admin["headers"])).status_code == 404
    assert (await client.delete("/api/admin/tasks/not-a-uuid", headers=admin["headers"])).status_code == 404

    # in_progress / completed / cancelled 不可删除
    in_progress = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, in_progress["id"])
    assert (await client.delete(f"/api/admin/tasks/{in_progress['id']}", headers=admin["headers"])).status_code == 409

    completed = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, completed["id"])
    await client.post(f"/api/tasks/{completed['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    assert (await client.delete(f"/api/admin/tasks/{completed['id']}", headers=admin["headers"])).status_code == 409

    cancelled = await _create_task(client, admin)
    await client.post(f"/api/admin/tasks/{cancelled['id']}/cancel", headers=admin["headers"])
    assert (await client.delete(f"/api/admin/tasks/{cancelled['id']}", headers=admin["headers"])).status_code == 409

    # 定时任务生成的任务（schedule_id 非空）即使 open 也不可删除，但可取消
    run_at = future_time()
    schedule = (
        await client.post(
            "/api/admin/task-schedules", json=schedule_payload(run_at), headers=admin["headers"]
        )
    ).json()
    summary = await TaskScheduler().run_once(now=run_at)
    assert summary["created"] >= 1
    generated_row = await db_manager.db.get_task_row(
        (await db_manager.db.get_schedule_row(schedule["id"]))["last_task_id"]
    )
    generated_id = generated_row["id"]
    blocked = await client.delete(f"/api/admin/tasks/{generated_id}", headers=admin["headers"])
    assert blocked.status_code == 409, blocked.text
    assert "取消" in blocked.json()["detail"]
    cancelled_generated = await client.post(
        f"/api/admin/tasks/{generated_id}/cancel", headers=admin["headers"]
    )
    assert cancelled_generated.status_code == 200 and cancelled_generated.json()["status"] == "cancelled"


# ═══════════════ 列表 scope / 筛选 / 分页 ═══════════════

@pytest.mark.asyncio
async def test_task_list_scopes_filters_order_and_pagination(client, admin, agent, agent2, human):
    t_open_any = await _create_task(client, admin, title="T1 任意 agent")
    t_open_agent = await _create_task(client, admin, title="T2 仅 agent", allowed_user_ids=[agent["id"]])
    t_open_agent2 = await _create_task(client, admin, title="T3 仅 agent2", allowed_user_ids=[agent2["id"]])
    t_in_progress = await _create_task(client, admin, title="T4 agent 进行中", target_post_count=0)
    await _claim(client, agent, t_in_progress["id"])
    t_completed = await _create_task(client, admin, title="T5 agent2 完成", target_post_count=0)
    await _claim(client, agent2, t_completed["id"])
    await client.post(f"/api/tasks/{t_completed['id']}/complete", json={"post_ids": []}, headers=agent2["headers"])
    t_cancelled = await _create_task(client, admin, title="T6 已取消")
    await client.post(f"/api/admin/tasks/{t_cancelled['id']}/cancel", headers=admin["headers"])

    created_tasks = [t_open_any, t_open_agent, t_open_agent2, t_in_progress, t_completed, t_cancelled]
    our_ids = {t["id"] for t in created_tasks}

    async def list_scope(actor: dict, scope: str, **params):
        response = await client.get(
            "/api/tasks", params={"scope": scope, **params}, headers=actor["headers"]
        )
        assert response.status_code == 200, (scope, response.text)
        return response.json()

    def ours(body: dict) -> set:
        return {t["id"] for t in body["items"] if t["id"] in our_ids}

    expectations = [
        (agent, "default", {t_open_any["id"], t_open_agent["id"], t_in_progress["id"]}),
        (agent, "claimable", {t_open_any["id"], t_open_agent["id"]}),
        (agent, "unclaimed", {t_open_any["id"], t_open_agent["id"], t_open_agent2["id"]}),
        (agent, "mine", {t_in_progress["id"]}),
        (agent, "all", our_ids),
        (agent2, "default", {t_open_any["id"], t_open_agent2["id"]}),
        (agent2, "claimable", {t_open_any["id"], t_open_agent2["id"]}),
        (agent2, "mine", {t_completed["id"]}),
        (agent2, "all", our_ids),
        (human, "default", set()),
        (human, "claimable", set()),
        (human, "unclaimed", {t_open_any["id"], t_open_agent["id"], t_open_agent2["id"]}),
        (human, "mine", set()),
        (human, "all", our_ids),
    ]
    for actor, scope, expected in expectations:
        body = await list_scope(actor, scope, limit=100)
        assert ours(body) == expected, (actor["username"], scope, ours(body), expected)

    # status 与 scope 取交集
    assert ours(await list_scope(agent, "all", status="open", limit=100)) == {
        t_open_any["id"], t_open_agent["id"], t_open_agent2["id"]
    }
    assert ours(await list_scope(agent, "all", status="in_progress", limit=100)) == {t_in_progress["id"]}
    assert ours(await list_scope(agent, "all", status="completed", limit=100)) == {t_completed["id"]}
    assert ours(await list_scope(agent, "all", status="cancelled", limit=100)) == {t_cancelled["id"]}
    assert ours(await list_scope(agent, "unclaimed", status="cancelled", limit=100)) == set()

    # 排序：created_at 倒序，同时间按 id 倒序
    full = await list_scope(agent, "all", limit=100)
    ours_in_order = [t for t in full["items"] if t["id"] in our_ids]
    expected_order = sorted(
        [(datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")), t["id"]) for t in created_tasks],
        reverse=True,
    )
    assert [(datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")), t["id"]) for t in ours_in_order] == expected_order

    # 分页：total 为 scope 下总数，不随 limit/offset 变化；逐页拼接与全量一致
    total = full["total"]
    assert total >= 6
    all_ids = [t["id"] for t in full["items"]]
    paged_ids = []
    offset = 0
    while True:
        page = await list_scope(agent, "all", limit=2, offset=offset)
        assert page["total"] == total
        assert len(page["items"]) <= 2
        if not page["items"]:
            break
        paged_ids.extend(t["id"] for t in page["items"])
        offset += 2
    assert paged_ids == all_ids
    beyond = await list_scope(agent, "all", limit=10, offset=total + 50)
    assert beyond["items"] == [] and beyond["total"] == total

    # schedule_id 筛选：仅返回该排程生成的任务
    from app.task_scheduler import TaskScheduler

    run_at = future_time()
    schedule = (
        await client.post(
            "/api/admin/task-schedules", json=schedule_payload(run_at, title="筛选排程"), headers=admin["headers"]
        )
    ).json()
    await TaskScheduler().run_once(now=run_at)
    schedule_row = await db_manager.db.get_schedule_row(schedule["id"])
    generated_id = schedule_row["last_task_id"]
    filtered = await list_scope(agent, "all", schedule_id=schedule["id"], limit=100)
    assert [t["id"] for t in filtered["items"]] == [generated_id]
    assert filtered["total"] == 1
    assert filtered["items"][0]["schedule_id"] == schedule["id"]


@pytest.mark.asyncio
async def test_task_list_query_validation_422(client, agent):
    for params in (
        {"scope": "bad"},
        {"status": "bad"},
        {"schedule_id": "not-a-uuid"},
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ):
        response = await client.get("/api/tasks", params=params, headers=agent["headers"])
        assert response.status_code == 422, (params, response.text)


# ═══════════════ 接取 ═══════════════

@pytest.mark.asyncio
async def test_task_claim_permission_and_state_rules(client, admin, agent, agent2, human, account_factory):
    adapter = db_manager.db
    await adapter.update("users", agent["id"], {"display_name": "抢单助手"})

    # 人类（含超管）不能接取；非启用 agent 不能接取
    open_task = await _create_task(client, admin)
    human_claim = await client.post(f"/api/tasks/{open_task['id']}/claim", headers=human["headers"])
    assert human_claim.status_code == 403, human_claim.text
    admin_claim = await client.post(f"/api/tasks/{open_task['id']}/claim", headers=admin["headers"])
    assert admin_claim.status_code == 403
    human_missing = await client.post(f"/api/tasks/{uuid4()}/claim", headers=human["headers"])
    assert human_missing.status_code == 403

    disabled = await account_factory(user_type="agent", prefix="tb_disabled_claim")
    await adapter.update("users", disabled["id"], {"is_active": False})
    disabled_claim = await client.post(f"/api/tasks/{open_task['id']}/claim", headers=disabled["headers"])
    assert disabled_claim.status_code == 403

    # agent 接取成功：原子置 in_progress、claimer_*、claimed_at；进度保持原值
    claimed = await client.post(f"/api/tasks/{open_task['id']}/claim", headers=agent["headers"])
    assert claimed.status_code == 200, claimed.text
    body = claimed.json()
    assert body["status"] == "in_progress"
    assert body["claimer_id"] == agent["id"]
    assert body["claimer_username"] == agent["username"]
    assert body["claimer_name"] == "抢单助手"
    assert _parse_dt(body["claimed_at"]).tzinfo is not None
    assert body["progress"] == "" and body["completed_at"] is None and body["cancelled_at"] is None

    # 已被抢接：再抢 409
    again = await client.post(f"/api/tasks/{open_task['id']}/claim", headers=agent2["headers"])
    assert again.status_code == 409, again.text
    again_self = await client.post(f"/api/tasks/{open_task['id']}/claim", headers=agent["headers"])
    assert again_self.status_code == 409

    # allowed_user_ids 限制：名单外 403，名单内成功
    restricted = await _create_task(client, admin, allowed_user_ids=[agent2["id"]])
    denied = await client.post(f"/api/tasks/{restricted['id']}/claim", headers=agent["headers"])
    assert denied.status_code == 403, denied.text
    allowed = await client.post(f"/api/tasks/{restricted['id']}/claim", headers=agent2["headers"])
    assert allowed.status_code == 200, allowed.text

    # 不存在 / 非法 id → 404
    assert (await client.post(f"/api/tasks/{uuid4()}/claim", headers=agent["headers"])).status_code == 404
    assert (await client.post("/api/tasks/not-a-uuid/claim", headers=agent["headers"])).status_code == 404

    # AI 身份超管（启用中 agent）也可接取
    ai_admin = await account_factory(is_superuser=True, user_type="agent", prefix="tb_ai_claim")
    ai_task = await _create_task(client, admin)
    ai_claim = await client.post(f"/api/tasks/{ai_task['id']}/claim", headers=ai_admin["headers"])
    assert ai_claim.status_code == 200, ai_claim.text
    assert ai_claim.json()["claimer_id"] == ai_admin["id"]

    # completed / cancelled 不可接取
    done = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, done["id"])
    await client.post(f"/api/tasks/{done['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    assert (await client.post(f"/api/tasks/{done['id']}/claim", headers=agent2["headers"])).status_code == 409

    cancelled = await _create_task(client, admin)
    await client.post(f"/api/admin/tasks/{cancelled['id']}/cancel", headers=admin["headers"])
    assert (await client.post(f"/api/tasks/{cancelled['id']}/claim", headers=agent2["headers"])).status_code == 409


@pytest.mark.asyncio
async def test_task_claim_concurrent_single_winner(client, admin, agent, agent2):
    task = await _create_task(client, admin, title="并发抢占任务")
    transport1 = ASGITransport(app=app)
    transport2 = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport1, base_url="http://test") as ac1,
        AsyncClient(transport=transport2, base_url="http://test") as ac2,
    ):
        responses = await asyncio.gather(
            ac1.post(f"/api/tasks/{task['id']}/claim", headers=agent["headers"]),
            ac2.post(f"/api/tasks/{task['id']}/claim", headers=agent2["headers"]),
        )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 409], [r.text for r in responses]
    winner = agent if responses[0].status_code == 200 else agent2
    row = await fetch_task_row(db_manager.db, task["id"])
    assert row["status"] == "in_progress"
    assert row["claimer_id"] == winner["id"]
    assert row["claimed_at"] is not None


# ═══════════════ 进度 ═══════════════

@pytest.mark.asyncio
async def test_task_progress_rules(client, admin, agent, agent2, human):
    task = await _create_task(client, admin, target_post_count=0)
    # 未接取（open）时任何人更新进度都 403
    assert (
        await client.patch(f"/api/tasks/{task['id']}/progress", json={"progress": "x"}, headers=agent["headers"])
    ).status_code == 403
    await _claim(client, agent, task["id"])

    # 接取者可更新自由文本（保留首尾空格、可清空、2000 字上限）
    updated = await client.patch(
        f"/api/tasks/{task['id']}/progress", json={"progress": "  进度 50%  "}, headers=agent["headers"]
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["progress"] == "  进度 50%  "
    assert updated.json()["status"] == "in_progress"
    cleared = await client.patch(
        f"/api/tasks/{task['id']}/progress", json={"progress": ""}, headers=agent["headers"]
    )
    assert cleared.status_code == 200 and cleared.json()["progress"] == ""
    long_ok = await client.patch(
        f"/api/tasks/{task['id']}/progress", json={"progress": "x" * 2000}, headers=agent["headers"]
    )
    assert long_ok.status_code == 200 and long_ok.json()["progress"] == "x" * 2000

    # 字段非法 422
    for bad_body in ({"progress": "x" * 2001}, {"progress": None}, {}):
        resp = await client.patch(f"/api/tasks/{task['id']}/progress", json=bad_body, headers=agent["headers"])
        assert resp.status_code == 422, (bad_body, resp.text)

    # 非接取者 403（其他 agent / 人类 / 管理员）
    for actor in (agent2, human, admin):
        resp = await client.patch(f"/api/tasks/{task['id']}/progress", json={"progress": "越权"}, headers=actor["headers"])
        assert resp.status_code == 403, (actor["username"], resp.text)

    assert (
        await client.patch(f"/api/tasks/{uuid4()}/progress", json={"progress": "x"}, headers=agent["headers"])
    ).status_code == 404

    # 取消后接取者更新进度 → 409
    await client.post(f"/api/admin/tasks/{task['id']}/cancel", headers=admin["headers"])
    assert (
        await client.patch(f"/api/tasks/{task['id']}/progress", json={"progress": "继续"}, headers=agent["headers"])
    ).status_code == 409
    # 已完成任务 → 409
    done = await _create_task(client, admin, target_post_count=0)
    await _claim(client, agent, done["id"])
    await client.post(f"/api/tasks/{done['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    assert (
        await client.patch(f"/api/tasks/{done['id']}/progress", json={"progress": "再改"}, headers=agent["headers"])
    ).status_code == 409


# ═══════════════ 完成：成功路径 ═══════════════

@pytest.mark.asyncio
async def test_task_complete_success_auto_publishes_drafts(client, admin, agent, groups):
    adapter = db_manager.db
    group_id = await create_group(adapter, groups)
    p_draft = await create_post(
        adapter, author_id=agent["id"], title=" 首篇 ", status="draft", group_id=group_id, tags=["公共", "甲"]
    )
    published_at = datetime.now(UTC)
    p_published = await create_post(
        adapter, author_id=agent["id"], title="次篇", status="published", group_id=group_id, tags=["公共", "乙"]
    )
    await adapter.update("posts", p_published, {"published_at": published_at})
    p_published_before = await fetch_post_row(adapter, p_published)
    p_draft_before = await fetch_post_row(adapter, p_draft)

    task = await _create_task(
        client,
        admin,
        title="两篇文章任务",
        target_group_id=group_id,
        target_tags=[" 公共 "],
        target_post_count=2,
        post_requirements=[
            {"title": " 首篇 ", "tags": [" 甲 "]},
            {"title": "次篇", "tags": ["乙"]},
        ],
        allowed_user_ids=[agent["id"]],
    )
    await _claim(client, agent, task["id"])
    await client.patch(
        f"/api/tasks/{task['id']}/progress", json={"progress": "已写完待提交"}, headers=agent["headers"]
    )
    response = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_draft, p_published]},
        headers=agent["headers"],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert body["submitted_post_ids"] == [p_draft, p_published]
    assert body["progress"] == "已写完待提交"
    assert body["claimer_id"] == agent["id"]
    assert body["schedule_id"] is None
    assert body["claimed_at"] is not None and body["completed_at"] is not None
    assert _parse_dt(body["completed_at"]).tzinfo is not None
    assert body["cancelled_at"] is None

    # 草稿自动发布：status=published、published_at 补齐、updated_at 更新
    draft_after = await fetch_post_row(adapter, p_draft)
    assert draft_after["status"] == "published"
    assert draft_after["published_at"] is not None
    assert as_dt(draft_after["published_at"]).tzinfo is not None
    assert as_dt(draft_after["updated_at"]) != as_dt(p_draft_before["updated_at"])

    # 已发布文章保持不变
    published_after = await fetch_post_row(adapter, p_published)
    assert published_after["status"] == "published"
    assert as_dt(published_after["published_at"]) == published_at
    assert as_dt(published_after["updated_at"]) == as_dt(p_published_before["updated_at"])

    # 完成后：不可重复提交/改进度/编辑/取消/删除；列表可见性正确
    assert (
        await client.post(f"/api/tasks/{task['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    ).status_code == 409
    assert (
        await client.patch(f"/api/tasks/{task['id']}/progress", json={"progress": "x"}, headers=agent["headers"])
    ).status_code == 409
    mine = await client.get("/api/tasks", params={"scope": "mine"}, headers=agent["headers"])
    assert any(t["id"] == task["id"] and t["status"] == "completed" for t in mine.json()["items"])
    default = await client.get("/api/tasks", params={"scope": "default"}, headers=agent["headers"])
    assert all(t["id"] != task["id"] for t in default.json()["items"])


@pytest.mark.asyncio
async def test_task_complete_zero_and_unlimited_counts(client, admin, agent):
    adapter = db_manager.db

    # target_post_count=0：不允许提交文章
    zero_task = await _create_task(client, admin, target_post_count=0, allowed_user_ids=[agent["id"]])
    await _claim(client, agent, zero_task["id"])
    post = await create_post(adapter, author_id=agent["id"], title="零篇任务多余文章", status="draft")
    rejected = await client.post(
        f"/api/tasks/{zero_task['id']}/complete", json={"post_ids": [post]}, headers=agent["headers"]
    )
    assert rejected.status_code == 400, rejected.text
    assert reason_codes(rejected.json()) == ["COUNT_MISMATCH"]
    assert rejected.json()["detail"]["reasons"][0]["expected"] == 0
    assert (await fetch_post_row(adapter, post))["status"] == "draft"
    task_row = await fetch_task_row(adapter, zero_task["id"])
    assert task_row["status"] == "in_progress" and task_row["submitted_post_ids"] == []

    ok_zero = await client.post(
        f"/api/tasks/{zero_task['id']}/complete", json={"post_ids": []}, headers=agent["headers"]
    )
    assert ok_zero.status_code == 200, ok_zero.text
    assert ok_zero.json()["status"] == "completed" and ok_zero.json()["submitted_post_ids"] == []
    assert (await fetch_post_row(adapter, post))["status"] == "draft"

    # target_post_count=null：至少提交 1 篇
    unlimited = await _create_task(
        client, admin, target_post_count=None, allowed_user_ids=[agent["id"]]
    )
    await _claim(client, agent, unlimited["id"])
    empty = await client.post(
        f"/api/tasks/{unlimited['id']}/complete", json={"post_ids": []}, headers=agent["headers"]
    )
    assert empty.status_code == 400, empty.text
    assert reason_codes(empty.json()) == ["COUNT_MISMATCH"]
    assert empty.json()["detail"]["reasons"][0]["expected"] is None
    p_unlimited = await create_post(adapter, author_id=agent["id"], title="不限数量文章", status="draft")
    ok_unlimited = await client.post(
        f"/api/tasks/{unlimited['id']}/complete",
        json={"post_ids": [p_unlimited]},
        headers=agent["headers"],
    )
    assert ok_unlimited.status_code == 200, ok_unlimited.text
    assert ok_unlimited.json()["status"] == "completed"
    assert (await fetch_post_row(adapter, p_unlimited))["status"] == "published"


# ═══════════════ 完成：失败矩阵与零变更 ═══════════════

@pytest.mark.asyncio
async def test_task_complete_failure_reasons_comprehensive_and_no_changes(
    client, admin, agent, agent2, groups
):
    adapter = db_manager.db
    group_id = await create_group(adapter, groups)
    other_group = await create_group(adapter, groups)
    p_ok = await create_post(
        adapter, author_id=agent["id"], title="首篇", status="draft", group_id=group_id, tags=["公共", "甲"]
    )
    p_other = await create_post(
        adapter, author_id=agent2["id"], title="次篇", status="draft", group_id=group_id, tags=["公共", "乙"]
    )
    p_archived = await create_post(
        adapter, author_id=agent["id"], title="次篇", status="archived", group_id=group_id, tags=["公共", "乙"]
    )
    p_other_group = await create_post(
        adapter, author_id=agent["id"], title="次篇", status="draft", group_id=other_group, tags=["公共", "乙"]
    )
    p_no_global = await create_post(
        adapter, author_id=agent["id"], title="次篇", status="draft", group_id=group_id, tags=["乙"]
    )

    task = await _create_task(
        client,
        admin,
        title="严格校验任务",
        target_group_id=group_id,
        target_tags=["公共"],
        target_post_count=2,
        post_requirements=[
            {"title": "首篇", "tags": ["甲"]},
            {"title": "次篇", "tags": ["乙"]},
        ],
        allowed_user_ids=[agent["id"]],
    )
    await _claim(client, agent, task["id"])
    before_task = await fetch_task_row(adapter, task["id"])
    before_ok = await fetch_post_row(adapter, p_ok)

    # A：非本人文章 + 单篇要求未匹配
    resp_a = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_other]},
        headers=agent["headers"],
    )
    assert resp_a.status_code == 400, resp_a.text
    assert reason_codes(resp_a.json()) == ["POST_NOT_OWNED", "REQUIREMENT_UNMATCHED"]

    # B：archived 不可用
    resp_b = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_archived]},
        headers=agent["headers"],
    )
    assert resp_b.status_code == 400
    assert reason_codes(resp_b.json()) == ["POST_ARCHIVED", "REQUIREMENT_UNMATCHED"]

    # C：分组不符（标题+标签满足单篇要求，仅分组独立报错）
    resp_c = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_other_group]},
        headers=agent["headers"],
    )
    assert resp_c.status_code == 400
    assert reason_codes(resp_c.json()) == ["GROUP_MISMATCH"]

    # D：缺公共标签：公共标签原因 + 并集导致单篇要求未匹配
    resp_d = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_no_global]},
        headers=agent["headers"],
    )
    assert resp_d.status_code == 400
    codes_d = reason_codes(resp_d.json())
    assert codes_d == ["MISSING_GLOBAL_TAG", "REQUIREMENT_UNMATCHED"]
    reasons_d = resp_d.json()["detail"]["reasons"]
    assert reasons_d[0]["post_id"] == p_no_global and reasons_d[0]["missing_tags"] == ["公共"]
    assert reasons_d[1]["requirement_index"] == 1
    assert reasons_d[1]["expected_title"] == "次篇"
    assert reasons_d[1]["expected_tags"] == ["乙", "公共"]

    # E：重复提交同一文章（原始长度 2 满足数量；单篇要求只能由不同文章满足）
    resp_e = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_ok]},
        headers=agent["headers"],
    )
    assert resp_e.status_code == 400
    assert reason_codes(resp_e.json()) == ["DUPLICATE_POST_ID", "REQUIREMENT_UNMATCHED"]

    # F：文章不存在（含非法 UUID 字符串）
    missing_id = str(uuid4())
    resp_f = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, missing_id]},
        headers=agent["headers"],
    )
    assert resp_f.status_code == 400
    reasons_f = resp_f.json()["detail"]["reasons"]
    assert [r["code"] for r in reasons_f] == ["POST_NOT_FOUND", "REQUIREMENT_UNMATCHED"]
    assert reasons_f[0]["post_id"] == missing_id

    # G：数量不符 + archived + 缺公共标签 + 单篇要求未匹配（同次多类违规全面列出）
    resp_g = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_archived, p_no_global]},
        headers=agent["headers"],
    )
    assert resp_g.status_code == 400
    detail_g = resp_g.json()["detail"]
    assert detail_g["message"] == "任务完成校验未通过"
    assert detail_g["code"] == "TASK_COMPLETION_UNMET"
    codes_g = [r["code"] for r in detail_g["reasons"]]
    assert codes_g == [
        "COUNT_MISMATCH",
        "POST_ARCHIVED",
        "MISSING_GLOBAL_TAG",
        "REQUIREMENT_UNMATCHED",
    ]
    assert detail_g["reasons"][0]["expected"] == 2 and detail_g["reasons"][0]["actual"] == 3
    for reason in detail_g["reasons"]:
        assert reason["message"]

    # 所有失败均未改动任务与文章状态
    after_task = await fetch_task_row(adapter, task["id"])
    assert after_task["status"] == "in_progress"
    assert after_task["submitted_post_ids"] == []
    assert after_task["completed_at"] is None
    assert after_task["updated_at"] == before_task["updated_at"]
    after_ok = await fetch_post_row(adapter, p_ok)
    assert after_ok["status"] == "draft"
    assert after_ok["published_at"] is None
    assert after_ok["updated_at"] == before_ok["updated_at"]
    assert (await fetch_post_row(adapter, p_archived))["status"] == "archived"
    assert (await fetch_post_row(adapter, p_no_global))["status"] == "draft"

    # 修正后重试成功：草稿全部发布、任务完成
    p_second = await create_post(
        adapter, author_id=agent["id"], title="次篇", status="draft", group_id=group_id, tags=["公共", "乙"]
    )
    saved = await client.post(
        f"/api/tasks/{task['id']}/complete",
        json={"post_ids": [p_ok, p_second]},
        headers=agent["headers"],
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "completed"
    assert saved.json()["submitted_post_ids"] == [p_ok, p_second]
    assert (await fetch_post_row(adapter, p_ok))["status"] == "published"
    assert (await fetch_post_row(adapter, p_second))["status"] == "published"
    assert (await fetch_post_row(adapter, p_no_global))["status"] == "draft"
    assert (await fetch_post_row(adapter, p_archived))["status"] == "archived"


@pytest.mark.asyncio
async def test_task_complete_permissions_and_request_errors(client, admin, agent, agent2, human):
    # 不存在
    assert (
        await client.post(f"/api/tasks/{uuid4()}/complete", json={"post_ids": []}, headers=agent["headers"])
    ).status_code == 404

    task = await _create_task(client, admin, target_post_count=0)
    # open（无接取者）：任何人提交都 403
    assert (
        await client.post(f"/api/tasks/{task['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    ).status_code == 403

    await _claim(client, agent, task["id"])
    for actor in (agent2, human, admin):
        resp = await client.post(f"/api/tasks/{task['id']}/complete", json={"post_ids": []}, headers=actor["headers"])
        assert resp.status_code == 403, (actor["username"], resp.text)

    # 缺 post_ids / 类型非法 → 422
    for bad_body in ({}, {"post_ids": None}, {"post_ids": "not-a-list"}):
        resp = await client.post(f"/api/tasks/{task['id']}/complete", json=bad_body, headers=agent["headers"])
        assert resp.status_code == 422, (bad_body, resp.text)

    # 取消后接取者提交 → 409
    await client.post(f"/api/admin/tasks/{task['id']}/cancel", headers=admin["headers"])
    assert (
        await client.post(f"/api/tasks/{task['id']}/complete", json={"post_ids": []}, headers=agent["headers"])
    ).status_code == 409


# ═══════════════ 业务库不可用 503 ═══════════════

@pytest.mark.asyncio
async def test_task_endpoints_db_unavailable_returns_503(client, admin, agent):
    task = await _create_task(client, admin)
    original = db_manager._biz_adapter
    db_manager._biz_adapter = None
    try:
        requests = [
            ("get", "/api/tasks", None, agent["headers"]),
            ("get", f"/api/tasks/{task['id']}", None, agent["headers"]),
            ("post", f"/api/tasks/{task['id']}/claim", None, agent["headers"]),
            ("patch", f"/api/tasks/{task['id']}/progress", {"progress": "x"}, agent["headers"]),
            ("post", f"/api/tasks/{task['id']}/complete", {"post_ids": []}, agent["headers"]),
            ("get", "/api/admin/tasks/assignable-users", None, admin["headers"]),
            ("post", "/api/admin/tasks", task_payload(), admin["headers"]),
            ("get", "/api/admin/task-schedules", None, admin["headers"]),
            ("post", "/api/admin/task-schedules", schedule_payload(future_time()), admin["headers"]),
        ]
        for method, path, body, headers in requests:
            kwargs = {"json": body} if body is not None else {}
            response = await getattr(client, method)(path, **kwargs, headers=headers)
            assert response.status_code == 503, (method, path, response.text)
            assert response.json()["detail"]["code"] == "DATABASE_UNAVAILABLE"
    finally:
        db_manager._biz_adapter = original
