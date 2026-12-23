"""
任务板测试公共辅助函数（非 pytest 用例文件）

提供造数（分组/文章/标签/负载）、时间与清理小工具，供任务板相关测试复用。
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from uuid import uuid4

from app.db_manager import db_manager


def uid_suffix() -> str:
    return uuid4().hex[:10]


def as_dt(value: Any) -> Optional[datetime]:
    """把 datetime 或 ISO 字符串统一为 aware UTC datetime（PG get 返回字符串，其余返回 datetime）"""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    raise TypeError(f"不支持的时间值: {value!r}")


def future_time(hours: float = 1.0) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


async def create_group(adapter: Any, registry: Optional[List[str]] = None) -> str:
    """创建测试分组（可登记到 registry 供 fixture 统一清理）"""
    created = await adapter.insert(
        "groups", {"name": f"task-grp-{uid_suffix()}", "description": "任务板测试分组"}
    )
    assert created.get("success"), created
    group_id = str(created["data"]["id"])
    if registry is not None:
        registry.append(group_id)
    return group_id


async def cleanup_groups(registry: Iterable[str]) -> None:
    """删除测试分组（忽略已删除/连接已关闭的情况）"""
    if not db_manager.is_biz_db_ready:
        return
    adapter = db_manager.db
    for group_id in registry:
        try:
            await adapter.delete("groups", group_id)
        except Exception:
            pass


async def create_post(
    adapter: Any,
    *,
    author_id: str,
    title: str,
    status: str = "draft",
    group_id: Optional[str] = None,
    tags: Iterable[str] = (),
) -> str:
    """直接写库创建文章并按需挂标签（作者账号清理时级联删除）"""
    from datetime import datetime as _dt

    data: Dict[str, Any] = {
        "title": title,
        "slug": f"task-post-{uid_suffix()}",
        "content": "任务板测试正文",
        "introduction": "摘要",
        "status": status,
        "author_id": author_id,
        "group_id": group_id,
    }
    if status == "published":
        data["published_at"] = _dt.now(timezone.utc)
    created = await adapter.insert("posts", data)
    assert created.get("success"), created
    post_id = str(created["data"]["id"])
    for tag_name in tags:
        tag_result = await adapter.get_or_create_tag(tag_name)
        assert tag_result.get("success"), tag_result
        added = await adapter.add_post_tag(post_id, tag_result["id"])
        assert added.get("success"), added
    return post_id


def task_payload(**overrides: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"title": "任务标题", "description": "任务描述"}
    payload.update(overrides)
    return payload


def schedule_payload(run_at: datetime, **overrides: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "kind": "once",
        "title": "排程标题",
        "description": "排程描述",
        "run_at": run_at.isoformat(),
    }
    payload.update(overrides)
    return payload


async def fetch_task_row(adapter: Any, task_id: str) -> Dict[str, Any]:
    row = await adapter.get_task_row(task_id)
    assert row is not None, f"任务不存在: {task_id}"
    return row


async def fetch_post_row(adapter: Any, post_id: str) -> Dict[str, Any]:
    result = await adapter.get("posts", post_id)
    assert result.get("success"), result
    return result["data"]


async def fetch_schedule_row(adapter: Any, schedule_id: str) -> Dict[str, Any]:
    row = await adapter.get_schedule_row(schedule_id)
    assert row is not None, f"排程不存在: {schedule_id}"
    return row


def reason_codes(response_json: Dict[str, Any]) -> List[str]:
    detail = response_json.get("detail")
    assert isinstance(detail, dict), response_json
    return [item["code"] for item in detail.get("reasons", [])]
