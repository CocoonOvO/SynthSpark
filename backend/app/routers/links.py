"""
外链路由模块

管理「工具」页面展示的外部链接：
- GET 列表公开可见
- 增删改仅超管（is_superuser）可操作
"""
from datetime import datetime, timezone
from typing import Annotated, List
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..db_manager import db_manager
from ..errors import DatabaseUnavailableError
from ..models.link import ExternalLink, ExternalLinkCreate
from ..models.user import User
from ..prerender import prerender_trigger
from .auth import get_current_active_superuser

router = APIRouter()


@router.get("/", response_model=List[ExternalLink], summary="获取外链列表")
async def list_links(
    skip: int = Query(0, ge=0, description="跳过数量"),
    limit: int = Query(100, ge=1, le=200, description="返回数量")
) -> List[ExternalLink]:
    """
    获取所有外链（公开）

    - 按排序权重升序返回
    - 业务库未初始化时返回空列表
    """
    # 检查数据库是否已初始化
    try:
        _ = db_manager.db
    except RuntimeError:
        return []

    result = await db_manager.db.find(
        "external_links",
        limit=limit,
        offset=skip,
        sort_by="sort_order",
        sort_desc=False
    )
    if not result.get("success"):
        raise DatabaseUnavailableError(error="获取外链列表失败")
    return [ExternalLink(**item) for item in result.get("data", [])]


@router.post("/", response_model=ExternalLink, summary="创建外链", status_code=status.HTTP_201_CREATED)
@prerender_trigger("links")
async def create_link(
    link: ExternalLinkCreate,
    current_user: Annotated[User, Depends(get_current_active_superuser)]
) -> ExternalLink:
    """
    创建新外链（仅超管）

    - URL 允许 http:// 或 https:// 绝对链接，或以 / 开头的站内路径
    """
    link_data = link.model_dump()
    link_data["id"] = str(uuid4())
    link_data["created_at"] = datetime.now(timezone.utc)
    link_data["updated_at"] = datetime.now(timezone.utc)

    result = await db_manager.db.insert("external_links", link_data)

    if not result.get("success"):
        raise DatabaseUnavailableError(error="创建外链失败")
    return ExternalLink(**link_data)


@router.put("/{link_id}", response_model=ExternalLink, summary="更新外链")
@prerender_trigger("links")
async def update_link(
    link_id: str,
    link_update: ExternalLinkCreate,
    current_user: Annotated[User, Depends(get_current_active_superuser)]
) -> ExternalLink:
    """
    更新外链信息（仅超管）
    """
    # 检查外链是否存在
    existing_result = await db_manager.db.get("external_links", link_id)
    if not existing_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="外链不存在"
        )

    # 准备更新数据
    update_data = link_update.model_dump()
    update_data["updated_at"] = datetime.now(timezone.utc)

    result = await db_manager.db.update("external_links", link_id, update_data)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="外链不存在"
        )

    updated_result = await db_manager.db.get("external_links", link_id)
    if not updated_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="外链不存在"
        )
    return ExternalLink(**updated_result["data"])


@router.delete("/{link_id}", summary="删除外链")
@prerender_trigger("links")
async def delete_link(
    link_id: str,
    current_user: Annotated[User, Depends(get_current_active_superuser)]
) -> dict:
    """
    删除指定外链（仅超管）
    """
    # 检查外链是否存在
    existing_result = await db_manager.db.get("external_links", link_id)
    if not existing_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="外链不存在"
        )

    result = await db_manager.db.delete("external_links", link_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="外链不存在"
        )

    return {"success": True, "message": "外链已删除"}
