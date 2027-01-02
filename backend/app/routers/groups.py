"""
分组路由模块
处理文章分组的CRUD操作
"""
import logging
from datetime import datetime, timezone
from typing import Annotated, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..db_manager import db_manager
from ..errors import DatabaseUnavailableError, is_database_error
from ..logging_config import redact_secrets
from ..models.group import Group, GroupCreate
from ..models.user import User
from ..prerender import prerender_trigger
from .auth import get_current_active_user, get_current_active_superuser

logger = logging.getLogger(__name__)

router = APIRouter()


async def _published_group_counts() -> Optional[dict[str, int]]:
    """
    实时统计各分组的已发布文章数

    分组旁的数字要等于「点进去能看到的文章数」：公开列表固定只取
    status=published（list_posts 的默认值），所以这里也只算已发布。
    统计失败时返回 None，调用方回退到 groups.post_count 缓存列，不把接口打挂。
    """
    try:
        result = await db_manager.db.count_posts_by_group(status="published")
        if result.get("success"):
            return {str(k): int(v) for k, v in (result.get("counts") or {}).items()}
    except Exception as e:
        if is_database_error(e):
            raise
        logger.warning("[分组计数] 实时统计失败，回退缓存列: %s", redact_secrets(str(e)))
    return None


@router.get("/", response_model=List[Group], summary="获取分组列表")
async def list_groups(
    skip: int = Query(0, ge=0, description="跳过数量"),
    limit: int = Query(100, ge=1, le=200, description="返回数量")
) -> List[Group]:
    """
    获取所有分组列表
    
    - 按排序顺序返回
    """
    # 检查数据库是否已初始化
    try:
        _ = db_manager.db
    except RuntimeError:
        # 数据库未初始化，返回空列表
        return []
    
    result = await db_manager.db.find(
        "groups",
        limit=limit,
        offset=skip,
        sort_by="sort_order",
        sort_desc=False
    )

    if not result.get("success"):
        raise DatabaseUnavailableError(error="获取分组列表失败")

    groups_data = result.get("data", [])

    # 篇数以 posts 实时统计为准（缓存列只在统计失败时兜底）
    counts = await _published_group_counts()
    if counts is not None:
        for group_data in groups_data:
            group_data["post_count"] = counts.get(str(group_data["id"]), 0)

    return [Group(**group_data) for group_data in groups_data]


@router.post("/", response_model=Group, summary="创建分组", status_code=status.HTTP_201_CREATED)
@prerender_trigger("groups")
async def create_group(
    group: GroupCreate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Group:
    """
    创建新分组
    
    - 需要登录
    - 分组名不能重复
    """
    # 检查分组名是否已存在
    existing_result = await db_manager.db.find(
        "groups",
        filters={"name": group.name},
        limit=1
    )
    
    if not existing_result.get("success"):
        raise DatabaseUnavailableError(error="检查分组名失败")
    if existing_result.get("data") and len(existing_result["data"]) > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="分组名已存在"
        )
    
    # 准备分组数据
    group_data = group.model_dump()
    group_data["id"] = str(uuid4())
    group_data["post_count"] = 0
    group_data["created_at"] = datetime.now(timezone.utc)
    group_data["updated_at"] = datetime.now(timezone.utc)
    
    # 创建分组
    result = await db_manager.db.insert("groups", group_data)

    if not result.get("success"):
        raise DatabaseUnavailableError(error="创建分组失败")
    
    return Group(**group_data)


@router.get("/{group_id}", response_model=Group, summary="获取分组详情")
async def get_group(
    group_id: str
) -> Group:
    """
    获取指定分组的详细信息
    """
    result = await db_manager.db.get("groups", group_id)
    
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分组不存在"
        )

    group_data = result["data"]
    counts = await _published_group_counts()
    if counts is not None:
        group_data["post_count"] = counts.get(str(group_data["id"]), 0)
    return Group(**group_data)


@router.put("/{group_id}", response_model=Group, summary="更新分组")
@prerender_trigger("groups")
async def update_group(
    group_id: str,
    group_update: GroupCreate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Group:
    """
    更新分组信息

    - 需要登录
    """
    # 检查分组是否存在
    existing_result = await db_manager.db.get("groups", group_id)
    if not existing_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分组不存在"
        )
    
    # 如果修改了分组名，检查是否与其他分组冲突
    existing_group = existing_result["data"]
    if group_update.name != existing_group["name"]:
        name_check = await db_manager.db.find(
            "groups",
            filters={"name": group_update.name},
            limit=1
        )
        if not name_check.get("success"):
            raise DatabaseUnavailableError(error="检查分组名失败")
        if name_check.get("data") and len(name_check["data"]) > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="分组名已存在"
            )
    
    # 准备更新数据
    update_data = group_update.model_dump()
    update_data["updated_at"] = datetime.now(timezone.utc)
    
    # 更新分组
    result = await db_manager.db.update("groups", group_id, update_data)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分组不存在"
        )

    # 获取更新后的分组
    updated_result = await db_manager.db.get("groups", group_id)
    if not updated_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分组不存在"
        )
    return Group(**updated_result["data"])


@router.delete("/{group_id}", summary="删除分组")
@prerender_trigger("groups")
async def delete_group(
    group_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    删除指定分组

    - 需要登录
    - 分组被使用时无法删除
    """
    # 检查分组是否存在
    existing_result = await db_manager.db.get("groups", group_id)
    if not existing_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分组不存在"
        )

    existing_group = existing_result["data"]

    # 检查分组是否被使用
    # 以 posts 的真实行数为准：groups.post_count 是缓存列，脏了会误拦 / 误删
    usage = await db_manager.db.count("posts", filters={"group_id": group_id})
    if not usage.get("success"):
        raise DatabaseUnavailableError(error="检查分组引用失败")
    used = usage.get("count", 0)
    if used > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="分组正在被使用，无法删除"
        )

    # 删除分组
    result = await db_manager.db.delete("groups", group_id)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分组不存在"
        )

    return {"success": True, "message": "分组已删除"}


@router.post("/reorder", summary="重新排序分组")
@prerender_trigger("groups")
async def reorder_groups(
    group_orders: dict,
    current_user: Annotated[User, Depends(get_current_active_superuser)]
) -> List[Group]:
    """
    批量更新分组排序

    - 仅业务库超管可操作（普通登录用户返回 403）
    - 接收分组ID和排序值的映射，例如：{"group_id_1": 0, "group_id_2": 1}
    """
    if not group_orders or not isinstance(group_orders, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无效的排序数据"
        )
    
    # 更新每个分组的排序（不存在则跳过；数据库故障向上抛 503）
    for group_id, sort_order in group_orders.items():
        update_result = await db_manager.db.update(
            "groups",
            group_id,
            {
                "sort_order": sort_order,
                "updated_at": datetime.now(timezone.utc)
            }
        )
        if not update_result.get("success"):
            continue
    
    # 返回更新后的分组列表
    result = await db_manager.db.find(
        "groups",
        sort_by="sort_order",
        sort_desc=False
    )
    
    if not result.get("success"):
        raise DatabaseUnavailableError(error="获取更新后的分组列表失败")
    
    groups_data = result.get("data", [])
    return [Group(**group_data) for group_data in groups_data]
