"""
任务板与定时/周期任务模型

- Task / TaskCreate：普通任务（查询/发布/编辑/完成校验）
- TaskSchedule / TaskScheduleCreate：定时（once）与周期（periodic）任务排程
- 请求模型的字段级校验在此完成（422）；跨字段业务规则与引用校验由业务层返回 400
"""
from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

TaskStatus = Literal["open", "in_progress", "completed", "cancelled"]
TaskScope = Literal["default", "claimable", "unclaimed", "mine", "all"]
ScheduleKind = Literal["once", "periodic"]
ScheduleUnit = Literal["hour", "day", "week"]
ScheduleLastResult = Literal["created", "skipped_unique"]
ScheduleStatusFilter = Literal["all", "enabled", "published", "disabled"]


def _normalize_tags(value, *, max_items: int, field_label: str) -> List[str]:
    """标签数组归一化：去首尾空格、拒绝空项/超长/非字符串、去重并限制项数"""
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field_label}必须为字符串数组")
    normalized: List[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field_label}每项必须为字符串")
        trimmed = item.strip()
        if not trimmed:
            raise ValueError(f"{field_label}不能包含空值")
        if len(trimmed) > 50:
            raise ValueError(f"{field_label}单项长度不能超过 50 个字符")
        if trimmed not in seen:
            seen.add(trimmed)
            normalized.append(trimmed)
    if len(normalized) > max_items:
        raise ValueError(f"{field_label}最多 {max_items} 项")
    return normalized


def _normalize_uuid_text(value, *, field_label: str) -> str:
    """校验并规范化 UUID 文本（统一小写标准形式）"""
    if not isinstance(value, str):
        raise ValueError(f"{field_label}必须为 UUID 字符串")
    try:
        return str(UUID(value.strip()))
    except (ValueError, AttributeError):
        raise ValueError(f"{field_label}必须为合法的 UUID")


class PostRequirement(BaseModel):
    """单篇要求：标题可选、标签可多选，但至少需要一项非空"""
    title: Optional[str] = None
    tags: List[str] = Field(default_factory=list)

    @field_validator("title", mode="before")
    @classmethod
    def _normalize_title(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("单篇要求标题必须为字符串")
        trimmed = value.strip()
        if not trimmed:
            return None
        if len(trimmed) > 200:
            raise ValueError("单篇要求标题长度不能超过 200 个字符")
        return trimmed

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, value):
        return _normalize_tags(value, max_items=20, field_label="单篇要求标签")

    @model_validator(mode="after")
    def _require_title_or_tag(self):
        if self.title is None and not self.tags:
            raise ValueError("每项单篇要求至少需要指定标题或一个标签")
        return self


class TaskTemplateBase(BaseModel):
    """任务模板公共字段（普通任务与定时/周期任务共用）"""
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=5000)
    target_group_id: Optional[str] = None
    target_tags: List[str] = Field(default_factory=list)
    target_post_count: Optional[int] = Field(default=1, ge=0, le=10000)
    post_requirements: List[PostRequirement] = Field(default_factory=list, max_length=50)
    allowed_user_ids: List[str] = Field(default_factory=list)

    @field_validator("title", mode="before")
    @classmethod
    def _normalize_title(cls, value):
        if not isinstance(value, str):
            raise ValueError("标题必须为字符串")
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("标题不能为空")
        return trimmed

    @field_validator("description", mode="before")
    @classmethod
    def _check_description(cls, value):
        if not isinstance(value, str):
            raise ValueError("描述必须为字符串")
        if not value.strip():
            raise ValueError("描述不能为空")
        return value

    @field_validator("target_group_id", mode="before")
    @classmethod
    def _normalize_group_id(cls, value):
        if value is None:
            return None
        return _normalize_uuid_text(value, field_label="目标分组 ID")

    @field_validator("target_tags", mode="before")
    @classmethod
    def _normalize_target_tags(cls, value):
        return _normalize_tags(value, max_items=50, field_label="公共标签")

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _normalize_allowed_user_ids(cls, value):
        if not isinstance(value, (list, tuple)):
            raise ValueError("allowed_user_ids 必须为 UUID 字符串数组")
        if len(value) > 100:
            raise ValueError("allowed_user_ids 最多 100 项")
        normalized: List[str] = []
        seen: set[str] = set()
        for item in value:
            canonical = _normalize_uuid_text(item, field_label="allowed_user_ids 项")
            if canonical not in seen:
                seen.add(canonical)
                normalized.append(canonical)
        return normalized


class TaskCreate(TaskTemplateBase):
    """创建/整体替换任务的请求体"""
    pass


class Task(TaskTemplateBase):
    """任务响应模型"""
    id: str
    publisher_id: str
    publisher_username: Optional[str] = None
    publisher_name: Optional[str] = None
    target_group_name: Optional[str] = None
    status: TaskStatus
    progress: str = ""
    claimer_id: Optional[str] = None
    claimer_username: Optional[str] = None
    claimer_name: Optional[str] = None
    submitted_post_ids: List[str] = Field(default_factory=list)
    schedule_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    claimed_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None


class TaskListResponse(BaseModel):
    """任务列表响应（total 为 scope+filters 下总数，不受 limit/offset 影响）"""
    items: List[Task]
    total: int


class TaskProgressUpdate(BaseModel):
    """更新任务进度请求体（自由文本，可为空串，最长 2000 字）"""
    progress: str = Field(..., max_length=2000)


class TaskCompleteRequest(BaseModel):
    """提交任务完成请求体（所提交文章 ID 列表，保序）"""
    post_ids: List[str] = Field(...)


class AssignableUser(BaseModel):
    """可接取用户候选项（启用中的 AI 用户）"""
    id: str
    username: str
    display_name: Optional[str] = None


class AssignableUserListResponse(BaseModel):
    """可接取用户列表响应"""
    items: List[AssignableUser]
    total: int


class TaskScheduleCreate(TaskTemplateBase):
    """创建/整体替换定时或周期任务排程的请求体"""
    kind: ScheduleKind
    run_at: datetime
    interval: Optional[int] = Field(default=None, ge=1, le=10000)
    unit: Optional[ScheduleUnit] = None
    unique: bool = False
    enabled: bool = True


class TaskSchedule(BaseModel):
    """定时/周期任务排程响应模型"""
    id: str
    kind: ScheduleKind
    title: str
    description: str
    target_group_id: Optional[str] = None
    target_tags: List[str] = Field(default_factory=list)
    target_post_count: Optional[int] = None
    post_requirements: List[PostRequirement] = Field(default_factory=list)
    allowed_user_ids: List[str] = Field(default_factory=list)
    run_at: datetime
    interval: Optional[int] = None
    unit: Optional[ScheduleUnit] = None
    unique: bool = False
    enabled: bool = True
    next_run_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    last_task_id: Optional[str] = None
    last_result: Optional[ScheduleLastResult] = None
    created_by: str
    created_by_username: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class TaskScheduleListResponse(BaseModel):
    """排程列表响应"""
    items: List[TaskSchedule]
    total: int
