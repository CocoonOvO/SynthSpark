"""
标签路由模块
处理标签的CRUD操作
"""
import logging
from datetime import datetime, timezone
from typing import Annotated, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..db_manager import db_manager
from ..errors import DatabaseUnavailableError, is_database_error
from ..logging_config import redact_secrets
from ..models.tag import Tag, TagCreate
from ..models.user import User
from ..prerender import prerender_trigger
from .auth import get_current_active_user

logger = logging.getLogger(__name__)

router = APIRouter()


async def _published_tag_counts() -> Optional[dict[str, int]]:
    """
    实时统计各标签的已发布文章数

    与公开文章列表同口径（只算 status=published）：标签旁的数字应当等于
    点进去能看到的文章数。失败时返回 None，调用方回退到缓存列。
    """
    try:
        result = await db_manager.db.count_posts_by_tag(status="published")
        if result.get("success"):
            return {str(k): int(v) for k, v in (result.get("counts") or {}).items()}
    except Exception as e:
        if is_database_error(e):
            raise
        logger.warning("[标签计数] 实时统计失败，回退缓存列: %s", redact_secrets(str(e)))
    return None


@router.get("/", response_model=List[Tag], summary="获取标签列表")
async def list_tags(
    skip: int = Query(0, ge=0, description="跳过数量"),
    limit: int = Query(100, ge=1, le=200, description="返回数量")
) -> List[Tag]:
    """
    获取所有标签列表
    
    - 按使用数量排序
    """
    # 检查数据库是否已初始化
    try:
        _ = db_manager.db
    except RuntimeError:
        # 数据库未初始化，返回空列表
        return []
    
    # 篇数与排序都由库里的关联表现算：缓存列脏了只会让顺序错、数字也不会错
    try:
        result = await db_manager.db.list_tags_with_counts(
            limit=limit,
            offset=skip,
            status="published",
        )
        if not result.get("success"):
            raise DatabaseUnavailableError(error="获取标签列表失败")
        tags_data = result.get("data", [])
        return [Tag(**tag_data) for tag_data in tags_data]
    except HTTPException:
        raise
    except DatabaseUnavailableError:
        # 数据库故障不降级、不空列表，按 503 向上抛
        raise
    except Exception as e:
        if is_database_error(e):
            raise
        # 非数据库故障的统计 SQL 问题（例如旧库缺 post_tags）：退回缓存列，不让列表整页空掉
        logger.warning("[标签列表] 实时统计失败，回退缓存列: %s", redact_secrets(str(e)))

    result = await db_manager.db.find(
        "tags",
        limit=limit,
        offset=skip,
        sort_by="post_count",
        sort_desc=True
    )
    if not result.get("success"):
        raise DatabaseUnavailableError(error="获取标签列表失败")
    return [Tag(**tag_data) for tag_data in result.get("data", [])]


@router.post("/", response_model=Tag, summary="创建标签", status_code=status.HTTP_201_CREATED)
@prerender_trigger("tags")
async def create_tag(
    tag: TagCreate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Tag:
    """
    创建新标签

    - 需要登录
    - 标签名不能重复
    """
    # 检查标签名是否已存在
    existing_result = await db_manager.db.find(
        "tags",
        filters={"name": tag.name},
        limit=1
    )
    
    if not existing_result.get("success"):
        raise DatabaseUnavailableError(error="检查标签名失败")
    if existing_result.get("data") and len(existing_result["data"]) > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="标签名已存在"
        )
    
    # 准备标签数据
    tag_data = tag.model_dump()
    tag_data["id"] = str(uuid4())
    tag_data["post_count"] = 0
    tag_data["created_at"] = datetime.now(timezone.utc)
    
    # 创建标签
    result = await db_manager.db.insert("tags", tag_data)

    if not result.get("success"):
        raise DatabaseUnavailableError(error="创建标签失败")
    
    return Tag(**tag_data)


@router.get("/{tag_id}", response_model=Tag, summary="获取标签详情")
async def get_tag(
    tag_id: str
) -> Tag:
    """
    获取指定标签的详细信息
    """
    result = await db_manager.db.get("tags", tag_id)
    
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在"
        )

    tag_data = result["data"]
    counts = await _published_tag_counts()
    if counts is not None:
        tag_data["post_count"] = counts.get(str(tag_data["id"]), 0)
    return Tag(**tag_data)


@router.put("/{tag_id}", response_model=Tag, summary="更新标签")
@prerender_trigger("tags")
async def update_tag(
    tag_id: str,
    tag_update: TagCreate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Tag:
    """
    更新标签信息

    - 需要登录
    """
    # 检查标签是否存在
    existing_result = await db_manager.db.get("tags", tag_id)
    if not existing_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在"
        )
    
    # 如果修改了标签名，检查是否与其他标签冲突
    existing_tag = existing_result["data"]
    if tag_update.name != existing_tag["name"]:
        name_check = await db_manager.db.find(
            "tags",
            filters={"name": tag_update.name},
            limit=1
        )
        if not name_check.get("success"):
            raise DatabaseUnavailableError(error="检查标签名失败")
        if name_check.get("data") and len(name_check["data"]) > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="标签名已存在"
            )
    
    # 准备更新数据
    update_data = tag_update.model_dump()
    
    # 更新标签
    result = await db_manager.db.update("tags", tag_id, update_data)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在"
        )

    # 获取更新后的标签
    updated_result = await db_manager.db.get("tags", tag_id)
    if not updated_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在"
        )
    return Tag(**updated_result["data"])


@router.delete("/{tag_id}", summary="删除标签")
@prerender_trigger("tags")
async def delete_tag(
    tag_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    删除指定标签

    - 需要登录
    - 标签被使用时无法删除
    """
    # 检查标签是否存在
    existing_result = await db_manager.db.get("tags", tag_id)
    if not existing_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在"
        )

    existing_tag = existing_result["data"]

    # 检查标签是否被使用
    # 以 post_tags 的真实行数为准（含草稿）：缓存列偏大/偏小都会让守卫误判
    usage = await db_manager.db.count("post_tags", filters={"tag_id": tag_id})
    if not usage.get("success"):
        raise DatabaseUnavailableError(error="检查标签引用失败")
    used = usage.get("count", 0)
    if used > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="标签正在被使用，无法删除"
        )

    # 删除标签
    result = await db_manager.db.delete("tags", tag_id)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标签不存在"
        )

    return {"success": True, "message": "标签已删除"}
