"""
AI 协作任务板业务逻辑

职责（路由层与调度器共用）：
- 模板校验：跨字段业务规则（400）与引用校验（分组存在、可接取用户为启用中的 agent）
- 任务查询/发布/编辑/删除/取消/接取/进度/完成状态机
- 完成提交：调用纯规则 evaluate_task_completion 计算全面 reasons；
  全部通过后在同一事务内自动发布 draft 文章并置任务 completed，失败不改任何状态
- 定时/周期排程 CRUD 与到点触发（进程内调度器通过 process_due_schedule 调用）
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException

from .adapter.base import BaseAdapter
from .db_manager import db_manager
from .models.task import (
    AssignableUser,
    AssignableUserListResponse,
    PostRequirement,
    Task,
    TaskCreate,
    TaskListResponse,
    TaskSchedule,
    TaskScheduleCreate,
    TaskScheduleListResponse,
)
from .models.user import User
from .prerender import prerender_trigger
from .utils.task_rules import (
    UNIT_HOURS,
    evaluate_task_completion,
    is_valid_uuid,
    next_periodic_run,
    periodic_period,
    to_aware_utc,
)

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_adapter(adapter: Optional[BaseAdapter] = None) -> BaseAdapter:
    return adapter if adapter is not None else db_manager.db


# ========== 模板与排程校验 ==========

def _validate_template_business_rules(payload: TaskCreate | TaskScheduleCreate) -> None:
    """模板跨字段业务规则（400）"""
    count = payload.target_post_count
    requirement_count = len(payload.post_requirements)
    if count == 0 and requirement_count > 0:
        raise HTTPException(
            status_code=400,
            detail="target_post_count 为 0 时 post_requirements 必须为空",
        )
    if isinstance(count, int) and count > 0 and requirement_count > count:
        raise HTTPException(
            status_code=400,
            detail=(
                f"post_requirements 数量（{requirement_count}）不能超过 "
                f"target_post_count（{count}）"
            ),
        )


async def _validate_template_references(
    adapter: BaseAdapter,
    payload: TaskCreate | TaskScheduleCreate,
) -> None:
    """引用校验（400）：目标分组存在；可接取用户均存在且为启用中的 agent"""
    if payload.target_group_id:
        groups = await adapter.get_many_by_ids(
            "groups", [payload.target_group_id], columns=["id"]
        )
        if payload.target_group_id not in groups:
            raise HTTPException(status_code=400, detail="指定的目标分组不存在")
    if payload.allowed_user_ids:
        users = await adapter.get_many_by_ids(
            "users", payload.allowed_user_ids, columns=["id", "user_type", "is_active"]
        )
        missing = [uid for uid in payload.allowed_user_ids if uid not in users]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"allowed_user_ids 包含不存在的用户：{', '.join(missing)}",
            )
        invalid = [
            uid
            for uid in payload.allowed_user_ids
            if users[uid].get("user_type") != "agent" or not users[uid].get("is_active")
        ]
        if invalid:
            raise HTTPException(
                status_code=400,
                detail=(
                    "allowed_user_ids 仅允许启用中的 AI 用户（user_type=agent 且 is_active）："
                    f"{', '.join(invalid)}"
                ),
            )


def _validate_schedule_rules(
    payload: TaskScheduleCreate,
    *,
    now: datetime,
    for_create: bool,
) -> datetime:
    """排程类型/周期/触发时间规则（400）；返回归一化后的 aware UTC run_at"""
    run_at = to_aware_utc(payload.run_at)
    if payload.kind == "once":
        if payload.interval is not None:
            raise HTTPException(status_code=400, detail="一次性定时任务（once）不能设置 interval")
        if payload.unit is not None:
            raise HTTPException(status_code=400, detail="一次性定时任务（once）不能设置 unit")
        if payload.unique:
            raise HTTPException(status_code=400, detail="一次性定时任务（once）不支持 unique=true")
    else:
        if payload.interval is None:
            raise HTTPException(status_code=400, detail="周期任务（periodic）必须设置 interval")
        if payload.unit is None:
            raise HTTPException(status_code=400, detail="周期任务（periodic）必须设置 unit")
        if periodic_period(payload.interval, payload.unit) < periodic_period(1, "hour"):
            raise HTTPException(status_code=400, detail="周期任务的总周期不得小于 1 小时")

    if for_create:
        if run_at <= now:
            raise HTTPException(status_code=400, detail="run_at 必须晚于当前时间")
    elif payload.kind == "once" and run_at <= now:
        # 一次性定时任务无论启用/停用/再次发布，run_at 都必须严格晚于当前时间
        raise HTTPException(
            status_code=400, detail="一次性定时任务的 run_at 必须晚于当前时间"
        )
    return run_at


# ========== 响应装配 ==========

def _display_or_username(user_row: Optional[dict]) -> Optional[str]:
    if not user_row:
        return None
    display_name = user_row.get("display_name")
    if isinstance(display_name, str) and display_name.strip():
        return display_name
    return user_row.get("username")


def _requirements_from_rows(raw_requirements: Any) -> List[PostRequirement]:
    return [
        PostRequirement(**req) for req in (raw_requirements or []) if isinstance(req, dict)
    ]


async def _hydrate_tasks(adapter: BaseAdapter, rows: List[dict]) -> List[Task]:
    """批量补全发布者/接取者姓名与分组名，避免 N+1"""
    if not rows:
        return []
    user_ids: set[str] = set()
    group_ids: set[str] = set()
    for row in rows:
        if row.get("publisher_id"):
            user_ids.add(str(row["publisher_id"]))
        if row.get("claimer_id"):
            user_ids.add(str(row["claimer_id"]))
        if row.get("target_group_id"):
            group_ids.add(str(row["target_group_id"]))
    users = (
        await adapter.get_many_by_ids(
            "users", sorted(user_ids), columns=["id", "username", "display_name"]
        )
        if user_ids
        else {}
    )
    groups = (
        await adapter.get_many_by_ids("groups", sorted(group_ids), columns=["id", "name"])
        if group_ids
        else {}
    )
    items: List[Task] = []
    for row in rows:
        publisher = users.get(str(row.get("publisher_id"))) if row.get("publisher_id") else None
        claimer = users.get(str(row.get("claimer_id"))) if row.get("claimer_id") else None
        group = groups.get(str(row.get("target_group_id"))) if row.get("target_group_id") else None
        items.append(
            Task(
                id=str(row["id"]),
                title=row["title"],
                description=row["description"],
                publisher_id=str(row["publisher_id"]),
                publisher_username=publisher.get("username") if publisher else None,
                publisher_name=_display_or_username(publisher),
                target_group_id=(
                    str(row["target_group_id"]) if row.get("target_group_id") else None
                ),
                target_group_name=group.get("name") if group else None,
                target_tags=list(row.get("target_tags") or []),
                target_post_count=row.get("target_post_count"),
                post_requirements=_requirements_from_rows(row.get("post_requirements")),
                allowed_user_ids=list(row.get("allowed_user_ids") or []),
                status=row["status"],
                progress=row.get("progress") or "",
                claimer_id=str(row["claimer_id"]) if row.get("claimer_id") else None,
                claimer_username=claimer.get("username") if claimer else None,
                claimer_name=_display_or_username(claimer),
                submitted_post_ids=list(row.get("submitted_post_ids") or []),
                schedule_id=str(row["schedule_id"]) if row.get("schedule_id") else None,
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                claimed_at=row.get("claimed_at"),
                completed_at=row.get("completed_at"),
                cancelled_at=row.get("cancelled_at"),
            )
        )
    return items


async def _hydrate_schedules(adapter: BaseAdapter, rows: List[dict]) -> List[TaskSchedule]:
    if not rows:
        return []
    user_ids = sorted({str(row["created_by"]) for row in rows if row.get("created_by")})
    users = (
        await adapter.get_many_by_ids("users", user_ids, columns=["id", "username"])
        if user_ids
        else {}
    )
    items: List[TaskSchedule] = []
    for row in rows:
        creator = users.get(str(row["created_by"])) if row.get("created_by") else None
        items.append(
            TaskSchedule(
                id=str(row["id"]),
                kind=row["kind"],
                title=row["title"],
                description=row["description"],
                target_group_id=(
                    str(row["target_group_id"]) if row.get("target_group_id") else None
                ),
                target_tags=list(row.get("target_tags") or []),
                target_post_count=row.get("target_post_count"),
                post_requirements=_requirements_from_rows(row.get("post_requirements")),
                allowed_user_ids=list(row.get("allowed_user_ids") or []),
                run_at=row["run_at"],
                interval=row.get("interval"),
                unit=row.get("unit"),
                unique=bool(row.get("unique", False)),
                enabled=bool(row.get("enabled", False)),
                next_run_at=row.get("next_run_at"),
                last_run_at=row.get("last_run_at"),
                last_task_id=str(row["last_task_id"]) if row.get("last_task_id") else None,
                last_result=row.get("last_result"),
                created_by=str(row["created_by"]),
                created_by_username=creator.get("username") if creator else None,
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        )
    return items


# ========== 通用任务接口（登录用户） ==========

async def list_tasks(
    current_user: User,
    *,
    scope: str,
    status: Optional[str],
    schedule_id: Optional[str],
    limit: int,
    offset: int,
) -> TaskListResponse:
    adapter = _get_adapter()
    is_agent = current_user.user_type == "agent" and bool(current_user.is_active)
    result = await adapter.list_tasks(
        scope=scope,
        user_id=current_user.id,
        is_agent=is_agent,
        status=status,
        schedule_id=schedule_id,
        limit=limit,
        offset=offset,
    )
    items = await _hydrate_tasks(adapter, result.get("items") or [])
    return TaskListResponse(items=items, total=int(result.get("total", 0)))


async def get_task(task_id: str) -> Task:
    adapter = _get_adapter()
    row = await adapter.get_task_row(task_id)
    if row is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    items = await _hydrate_tasks(adapter, [row])
    return items[0]


async def claim_task(current_user: User, task_id: str) -> Task:
    adapter = _get_adapter()
    if current_user.user_type != "agent" or not current_user.is_active:
        raise HTTPException(status_code=403, detail="仅启用中的 AI 用户（user_type=agent）可接取任务")
    async with adapter.transaction():
        row = await adapter.lock_task_row(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        allowed = list(row.get("allowed_user_ids") or [])
        if allowed and current_user.id not in allowed:
            raise HTTPException(status_code=403, detail="当前用户不在该任务的可接取用户范围内")
        if row.get("status") != "open":
            raise HTTPException(
                status_code=409, detail="任务当前状态不可接取（可能已被其他用户接取或已结束）"
            )
        now = _utc_now()
        updated = await adapter.update_task_fields(
            task_id,
            {
                "status": "in_progress",
                "claimer_id": current_user.id,
                "claimed_at": now,
                "updated_at": now,
            },
        )
        if updated is None:
            raise HTTPException(status_code=409, detail="任务接取冲突，请重试")
    items = await _hydrate_tasks(adapter, [updated])
    return items[0]


async def update_progress(current_user: User, task_id: str, progress: str) -> Task:
    adapter = _get_adapter()
    async with adapter.transaction():
        row = await adapter.lock_task_row(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row.get("claimer_id") != current_user.id:
            raise HTTPException(status_code=403, detail="仅任务接取者可更新进度")
        if row.get("status") != "in_progress":
            raise HTTPException(status_code=409, detail="仅进行中（in_progress）状态的任务可更新进度")
        now = _utc_now()
        updated = await adapter.update_task_fields(
            task_id, {"progress": progress, "updated_at": now}
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="任务不存在")
    items = await _hydrate_tasks(adapter, [updated])
    return items[0]


@prerender_trigger("posts")
async def complete_task(current_user: User, task_id: str, post_ids: List[str]) -> Task:
    adapter = _get_adapter()
    async with adapter.transaction():
        row = await adapter.lock_task_row(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row.get("claimer_id") != current_user.id:
            raise HTTPException(status_code=403, detail="仅任务接取者可提交完成")
        if row.get("status") != "in_progress":
            raise HTTPException(status_code=409, detail="仅进行中（in_progress）状态的任务可提交完成")

        canonical_ids = [
            str(UUID(pid.strip())) for pid in post_ids if isinstance(pid, str) and is_valid_uuid(pid)
        ]
        posts = await adapter.lock_posts_for_update(canonical_ids)
        tags_map = await adapter.get_post_tags_map(list(posts.keys()))
        reasons = evaluate_task_completion(row, post_ids, posts, tags_map)
        if reasons:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "任务完成校验未通过",
                    "code": "TASK_COMPLETION_UNMET",
                    "reasons": reasons,
                },
            )

        now = _utc_now()
        for post_id, post in posts.items():
            if post.get("status") == "draft":
                published = await adapter.publish_draft_post(post_id, current_user.id, now)
                if not published:
                    raise HTTPException(
                        status_code=409, detail="提交文章状态已发生变化，请刷新后重试"
                    )
        updated = await adapter.update_task_fields(
            task_id,
            {
                "status": "completed",
                "submitted_post_ids": list(post_ids),
                "completed_at": now,
                "updated_at": now,
            },
        )
        if updated is None:
            raise HTTPException(status_code=409, detail="任务状态已发生变化，请重试")
    items = await _hydrate_tasks(adapter, [updated])
    return items[0]


# ========== 管理接口（业务库超管） ==========

async def list_assignable_users() -> AssignableUserListResponse:
    adapter = _get_adapter()
    rows = await adapter.list_assignable_agents()
    items = [
        AssignableUser(
            id=str(row["id"]),
            username=row["username"],
            display_name=row.get("display_name"),
        )
        for row in rows
    ]
    return AssignableUserListResponse(items=items, total=len(items))


async def create_task(current_user: User, payload: TaskCreate) -> Task:
    adapter = _get_adapter()
    _validate_template_business_rules(payload)
    await _validate_template_references(adapter, payload)
    now = _utc_now()
    data = {
        "id": str(uuid4()),
        "title": payload.title,
        "description": payload.description,
        "publisher_id": current_user.id,
        "target_group_id": payload.target_group_id,
        "target_tags": list(payload.target_tags),
        "target_post_count": payload.target_post_count,
        "post_requirements": [req.model_dump() for req in payload.post_requirements],
        "allowed_user_ids": list(payload.allowed_user_ids),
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
    row = await adapter.insert_task(data)
    items = await _hydrate_tasks(adapter, [row])
    return items[0]


async def update_task(task_id: str, payload: TaskCreate) -> Task:
    adapter = _get_adapter()
    async with adapter.transaction():
        row = await adapter.lock_task_row(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row.get("status") != "open":
            raise HTTPException(status_code=409, detail="仅待接取（open）状态的任务可编辑")
        _validate_template_business_rules(payload)
        await _validate_template_references(adapter, payload)
        updated = await adapter.update_task_fields(
            task_id,
            {
                "title": payload.title,
                "description": payload.description,
                "target_group_id": payload.target_group_id,
                "target_tags": list(payload.target_tags),
                "target_post_count": payload.target_post_count,
                "post_requirements": [req.model_dump() for req in payload.post_requirements],
                "allowed_user_ids": list(payload.allowed_user_ids),
                "updated_at": _utc_now(),
            },
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="任务不存在")
    items = await _hydrate_tasks(adapter, [updated])
    return items[0]


async def delete_task(task_id: str) -> None:
    adapter = _get_adapter()
    async with adapter.transaction():
        row = await adapter.lock_task_row(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row.get("status") != "open":
            raise HTTPException(status_code=409, detail="仅待接取（open）状态的任务可删除")
        if row.get("schedule_id") is not None:
            raise HTTPException(
                status_code=409, detail="由定时/周期任务生成的任务不可删除，请使用取消接口"
            )
        deleted = await adapter.delete_task_row(task_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="任务不存在")


async def cancel_task(task_id: str) -> Task:
    adapter = _get_adapter()
    async with adapter.transaction():
        row = await adapter.lock_task_row(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row.get("status") not in ("open", "in_progress"):
            raise HTTPException(
                status_code=409, detail="仅待接取（open）或进行中（in_progress）状态的任务可取消"
            )
        now = _utc_now()
        updated = await adapter.update_task_fields(
            task_id,
            {"status": "cancelled", "cancelled_at": now, "updated_at": now},
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="任务不存在")
    items = await _hydrate_tasks(adapter, [updated])
    return items[0]


# ========== 排程管理接口（业务库超管） ==========

async def create_schedule(current_user: User, payload: TaskScheduleCreate) -> TaskSchedule:
    adapter = _get_adapter()
    _validate_template_business_rules(payload)
    await _validate_template_references(adapter, payload)
    now = _utc_now()
    run_at = _validate_schedule_rules(payload, now=now, for_create=True)
    is_periodic = payload.kind == "periodic"
    data = {
        "id": str(uuid4()),
        "kind": payload.kind,
        "title": payload.title,
        "description": payload.description,
        "target_group_id": payload.target_group_id,
        "target_tags": list(payload.target_tags),
        "target_post_count": payload.target_post_count,
        "post_requirements": [req.model_dump() for req in payload.post_requirements],
        "allowed_user_ids": list(payload.allowed_user_ids),
        "run_at": run_at,
        "interval": payload.interval if is_periodic else None,
        "unit": payload.unit if is_periodic else None,
        "unique": bool(payload.unique) if is_periodic else False,
        "enabled": bool(payload.enabled),
        "next_run_at": run_at if payload.enabled else None,
        "last_run_at": None,
        "last_task_id": None,
        "last_result": None,
        "created_by": current_user.id,
        "created_at": now,
        "updated_at": now,
    }
    row = await adapter.insert_schedule(data)
    items = await _hydrate_schedules(adapter, [row])
    return items[0]


async def list_schedules(
    *,
    kind: Optional[str],
    enabled: Optional[bool],
    status: Optional[str],
    limit: int,
    offset: int,
) -> TaskScheduleListResponse:
    adapter = _get_adapter()
    result = await adapter.list_schedules(
        kind=kind, enabled=enabled, status=status, limit=limit, offset=offset
    )
    items = await _hydrate_schedules(adapter, result.get("items") or [])
    return TaskScheduleListResponse(items=items, total=int(result.get("total", 0)))


async def get_schedule(schedule_id: str) -> TaskSchedule:
    adapter = _get_adapter()
    row = await adapter.get_schedule_row(schedule_id)
    if row is None:
        raise HTTPException(status_code=404, detail="定时任务排程不存在")
    items = await _hydrate_schedules(adapter, [row])
    return items[0]


async def update_schedule(schedule_id: str, payload: TaskScheduleCreate) -> TaskSchedule:
    adapter = _get_adapter()
    async with adapter.transaction():
        existing = await adapter.lock_schedule_row(schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="定时任务排程不存在")
        existing_is_published_once = (
            existing.get("kind") == "once" and existing.get("last_run_at") is not None
        )
        if existing_is_published_once:
            # 已发布的一次性排程：保存即按新触发时间再次发布（kind 保持 once、必须启用）
            if payload.kind != "once":
                raise HTTPException(
                    status_code=409, detail="已发布的一次性定时任务不能改为周期任务"
                )
            if not payload.enabled:
                raise HTTPException(
                    status_code=400,
                    detail="已发布的一次性定时任务保存即再次发布，必须保持启用",
                )
        elif existing.get("last_run_at") is not None and payload.kind == "once":
            # 已触发过的周期排程仍不可改为一次性（既有约束保留）
            raise HTTPException(
                status_code=409, detail="已触发过的周期任务排程不可改为一次性定时任务"
            )
        _validate_template_business_rules(payload)
        await _validate_template_references(adapter, payload)
        now = _utc_now()
        run_at = _validate_schedule_rules(payload, now=now, for_create=False)
        is_periodic = payload.kind == "periodic"
        if is_periodic:
            next_run_at = (
                next_periodic_run(run_at, payload.interval, payload.unit, now)
                if payload.enabled
                else None
            )
            interval_value: Optional[int] = payload.interval
            unit_value: Optional[str] = payload.unit
            unique_value = bool(payload.unique)
        else:
            next_run_at = run_at if payload.enabled else None
            interval_value = None
            unit_value = None
            unique_value = False
        updated = await adapter.update_schedule_fields(
            schedule_id,
            {
                "kind": payload.kind,
                "title": payload.title,
                "description": payload.description,
                "target_group_id": payload.target_group_id,
                "target_tags": list(payload.target_tags),
                "target_post_count": payload.target_post_count,
                "post_requirements": [req.model_dump() for req in payload.post_requirements],
                "allowed_user_ids": list(payload.allowed_user_ids),
                "run_at": run_at,
                "interval": interval_value,
                "unit": unit_value,
                "unique": unique_value,
                "enabled": bool(payload.enabled),
                "next_run_at": next_run_at,
                "updated_at": now,
            },
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="定时任务排程不存在")
    items = await _hydrate_schedules(adapter, [updated])
    return items[0]


async def delete_schedule(schedule_id: str) -> None:
    adapter = _get_adapter()
    async with adapter.transaction():
        existing = await adapter.lock_schedule_row(schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="定时任务排程不存在")
        if existing.get("last_task_id") is not None:
            raise HTTPException(
                status_code=409, detail="该排程已生成过任务，不可删除（可停用排程）"
            )
        referenced = await adapter.count_tasks_by_schedule(schedule_id)
        if referenced > 0:
            raise HTTPException(
                status_code=409, detail="该排程已生成过任务，不可删除（可停用排程）"
            )
        deleted = await adapter.delete_schedule_row(schedule_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="定时任务排程不存在")


# ========== 调度器：到点触发 ==========

def _task_data_from_schedule(schedule: dict, now: datetime) -> dict:
    """按排程模板生成普通任务数据（publisher_id=排程创建者，schedule_id=排程 id）"""
    return {
        "id": str(uuid4()),
        "title": schedule["title"],
        "description": schedule["description"],
        "publisher_id": schedule["created_by"],
        "target_group_id": schedule.get("target_group_id"),
        "target_tags": list(schedule.get("target_tags") or []),
        "target_post_count": schedule.get("target_post_count"),
        "post_requirements": [dict(req) for req in (schedule.get("post_requirements") or [])],
        "allowed_user_ids": list(schedule.get("allowed_user_ids") or []),
        "status": "open",
        "progress": "",
        "claimer_id": None,
        "submitted_post_ids": [],
        "schedule_id": schedule["id"],
        "created_at": now,
        "updated_at": now,
        "claimed_at": None,
        "completed_at": None,
        "cancelled_at": None,
    }


async def process_due_schedule(
    adapter: BaseAdapter, schedule_id: str, now: datetime
) -> str:
    """
    处理单个到期排程（单事务内锁定排程行，保证并发/多实例只触发一次）

    返回：not_due（未到期/已停用/不存在）| created（已创建任务）| skipped_unique（唯一性跳过）
    """
    now_utc = to_aware_utc(now)
    async with adapter.transaction():
        schedule = await adapter.lock_schedule_row(schedule_id)
        if schedule is None or not schedule.get("enabled"):
            return "not_due"
        next_run_at = schedule.get("next_run_at")
        if next_run_at is None or to_aware_utc(next_run_at) > now_utc:
            return "not_due"

        if schedule.get("kind") == "once":
            task_row = await adapter.insert_task(_task_data_from_schedule(schedule, now_utc))
            await adapter.update_schedule_fields(
                schedule["id"],
                {
                    "enabled": False,
                    "next_run_at": None,
                    "last_run_at": now_utc,
                    "last_task_id": task_row["id"],
                    "last_result": "created",
                    "updated_at": now_utc,
                },
            )
            return "created"

        interval = int(schedule.get("interval") or 0)
        unit = schedule.get("unit")
        if interval < 1 or unit not in UNIT_HOURS:
            logger.warning("[任务调度器] 排程 %s 周期配置异常，跳过本轮触发", schedule_id)
            return "not_due"
        following = next_periodic_run(schedule["run_at"], interval, unit, now_utc)
        if schedule.get("unique"):
            unfinished = await adapter.has_unfinished_task_for_schedule(schedule["id"])
            if unfinished:
                await adapter.update_schedule_fields(
                    schedule["id"],
                    {
                        "next_run_at": following,
                        "last_run_at": now_utc,
                        "last_result": "skipped_unique",
                        "updated_at": now_utc,
                    },
                )
                return "skipped_unique"
        task_row = await adapter.insert_task(_task_data_from_schedule(schedule, now_utc))
        await adapter.update_schedule_fields(
            schedule["id"],
            {
                "next_run_at": following,
                "last_run_at": now_utc,
                "last_task_id": task_row["id"],
                "last_result": "created",
                "updated_at": now_utc,
            },
        )
        return "created"
