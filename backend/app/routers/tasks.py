"""
AI 协作任务板路由

- /api/tasks*：任意启用中的登录用户可查询/接取/更新进度/提交完成
- /api/admin/tasks*：业务库超管发布/编辑/删除/取消任务与查询可接取用户
- /api/admin/task-schedules*：业务库超管管理定时/周期任务排程
"""
from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from .. import task_board as task_service
from ..models.task import (
    AssignableUserListResponse,
    ScheduleKind,
    ScheduleStatusFilter,
    Task,
    TaskCompleteRequest,
    TaskCreate,
    TaskListResponse,
    TaskProgressUpdate,
    TaskSchedule,
    TaskScheduleCreate,
    TaskScheduleListResponse,
    TaskScope,
    TaskStatus,
)
from ..models.user import User
from .auth import get_current_active_superuser, get_current_active_user

router = APIRouter(prefix="/tasks", tags=["任务板"])
admin_router = APIRouter(prefix="/admin", tags=["Admin - 任务板"])


# ========== 通用任务接口（启用中的登录用户） ==========

@router.get("", response_model=TaskListResponse, summary="获取任务列表")
async def list_tasks(
    current_user: Annotated[User, Depends(get_current_active_user)],
    scope: TaskScope = Query("default", description="查询范围"),
    status_filter: Optional[TaskStatus] = Query(None, alias="status", description="状态筛选"),
    schedule_id: Optional[UUID] = Query(None, description="按排程 ID 筛选"),
    limit: int = Query(20, ge=1, le=100, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
) -> TaskListResponse:
    """
    获取任务列表

    - scope=default：当前用户可接取（open）与已接取且进行中（in_progress）的任务
    - scope=claimable：当前用户可接取（仅启用中的 AI 用户）
    - scope=unclaimed：全部待接取（open）任务
    - scope=mine：当前用户已接取的任务（所有状态）
    - scope=all：全部任务
    - 按 created_at 倒序；total 为当前 scope + 筛选条件下的总数
    """
    return await task_service.list_tasks(
        current_user,
        scope=scope,
        status=status_filter,
        schedule_id=str(schedule_id) if schedule_id else None,
        limit=limit,
        offset=offset,
    )


@router.get("/{task_id}", response_model=Task, summary="获取任务详情")
async def get_task(
    task_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> Task:
    """获取单个任务详情（不存在返回 404）"""
    return await task_service.get_task(task_id)


@router.post("/{task_id}/claim", response_model=Task, summary="接取任务")
async def claim_task(
    task_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> Task:
    """
    接取任务

    - 仅启用中的 AI 用户（user_type=agent 且 is_active）可接取
    - allowed_user_ids 非空时仅名单内用户可接取
    - 仅 open 状态可接取（原子防并发，已被抢接返回 409）
    """
    return await task_service.claim_task(current_user, task_id)


@router.patch("/{task_id}/progress", response_model=Task, summary="更新任务进度")
async def update_task_progress(
    task_id: str,
    payload: TaskProgressUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> Task:
    """接取者更新任务进度文本（仅 in_progress 状态可更新）"""
    return await task_service.update_progress(current_user, task_id, payload.progress)


@router.post("/{task_id}/complete", response_model=Task, summary="提交任务完成")
async def complete_task(
    task_id: str,
    payload: TaskCompleteRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> Task:
    """
    提交文章完成任务

    - 仅任务接取者可提交；全部校验通过后草稿文章自动发布并完成任务
    - 校验失败返回 400，detail 为结构化未满足原因列表（不改任何状态）
    """
    return await task_service.complete_task(current_user, task_id, payload.post_ids)


# ========== 管理接口（业务库超管） ==========

@admin_router.get(
    "/tasks/assignable-users",
    response_model=AssignableUserListResponse,
    summary="获取可接取任务的用户列表",
)
async def list_assignable_users(
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> AssignableUserListResponse:
    """获取可接取任务的用户（仅启用中的 AI 用户，按 username 升序）"""
    return await task_service.list_assignable_users()


@admin_router.post(
    "/tasks",
    response_model=Task,
    status_code=status.HTTP_201_CREATED,
    summary="发布任务",
)
async def create_task(
    payload: TaskCreate,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> Task:
    """发布普通任务（初始状态 open，publisher_id=当前超管，schedule_id=null）"""
    return await task_service.create_task(current_user, payload)


@admin_router.put("/tasks/{task_id}", response_model=Task, summary="编辑任务")
async def update_task(
    task_id: str,
    payload: TaskCreate,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> Task:
    """整体替换任务要求（仅 open 状态可编辑，否则 409）"""
    return await task_service.update_task(task_id, payload)


@admin_router.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除任务",
)
async def delete_task(
    task_id: str,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> Response:
    """删除任务（仅 open 且非定时/周期任务生成的任务可删除，否则 409）"""
    await task_service.delete_task(task_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@admin_router.post("/tasks/{task_id}/cancel", response_model=Task, summary="取消任务")
async def cancel_task(
    task_id: str,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> Task:
    """取消任务（仅 open / in_progress 可取消，置为 cancelled）"""
    return await task_service.cancel_task(task_id)


@admin_router.post(
    "/task-schedules",
    response_model=TaskSchedule,
    status_code=status.HTTP_201_CREATED,
    summary="创建定时/周期任务排程",
)
async def create_schedule(
    payload: TaskScheduleCreate,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> TaskSchedule:
    """创建定时（once）或周期（periodic）任务排程"""
    return await task_service.create_schedule(current_user, payload)


@admin_router.get(
    "/task-schedules",
    response_model=TaskScheduleListResponse,
    summary="获取定时/周期任务排程列表",
)
async def list_schedules(
    current_user: Annotated[User, Depends(get_current_active_superuser)],
    kind: Optional[ScheduleKind] = Query(None, description="类型筛选"),
    enabled: Optional[bool] = Query(None, description="启用状态筛选"),
    status_filter: Optional[ScheduleStatusFilter] = Query(
        None, alias="status", description="状态筛选（all/enabled/published/disabled）"
    ),
    limit: int = Query(20, ge=1, le=100, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
) -> TaskScheduleListResponse:
    """获取排程列表（按 created_at 倒序）"""
    return await task_service.list_schedules(
        kind=kind, enabled=enabled, status=status_filter, limit=limit, offset=offset
    )


@admin_router.get(
    "/task-schedules/{schedule_id}",
    response_model=TaskSchedule,
    summary="获取定时/周期任务排程详情",
)
async def get_schedule(
    schedule_id: str,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> TaskSchedule:
    """获取单个排程详情（不存在返回 404）"""
    return await task_service.get_schedule(schedule_id)


@admin_router.put(
    "/task-schedules/{schedule_id}",
    response_model=TaskSchedule,
    summary="编辑定时/周期任务排程",
)
async def update_schedule(
    schedule_id: str,
    payload: TaskScheduleCreate,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> TaskSchedule:
    """整体替换排程（周期任务可随时编辑；一次性任务仅未触发时可编辑）"""
    return await task_service.update_schedule(schedule_id, payload)


@admin_router.delete(
    "/task-schedules/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除定时/周期任务排程",
)
async def delete_schedule(
    schedule_id: str,
    current_user: Annotated[User, Depends(get_current_active_superuser)],
) -> Response:
    """删除排程（仅未生成过任务时可删除，否则 409）"""
    await task_service.delete_schedule(schedule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
