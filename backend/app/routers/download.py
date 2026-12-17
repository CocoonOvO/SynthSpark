"""
文件下载路由模块
处理文件下载和删除（路径段白名单 + 目录/符号链接逃逸防护）
"""
import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse

from ..models.user import User
from ..utils.files import (
    UPLOAD_SUBDIRS,
    resolve_stored_file,
    validate_path_segment,
)
from .auth import get_current_active_user

router = APIRouter()

MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".text": "text/plain",
}


@router.get("/{user_id}/{file_type}/{filename}", summary="获取文件")
async def get_file(
    user_id: str,
    file_type: str,
    filename: str
) -> FileResponse:
    """
    获取上传的文件

    - 公开访问
    - 支持图片和附件
    - 只允许 uploads 白名单子目录内、非符号链接的普通文件
    """
    try:
        file_path = resolve_stored_file(file_type, user_id, filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文件不存在") from exc

    # 媒体类型只按白名单扩展名映射；未知扩展名退回 octet-stream，避免被浏览器猜成可执行 HTML
    media_type = MEDIA_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")

    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=filename
    )


@router.delete("/{user_id}/{file_type}/{filename}", summary="删除文件")
async def delete_file(
    user_id: str,
    file_type: str,
    filename: str,
    current_user: User = Depends(get_current_active_user)
) -> dict:
    """
    删除上传的文件

    - 需要登录
    - 只能删除自己的文件（超管除外）
    """
    if file_type not in UPLOAD_SUBDIRS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无效的文件类型"
        )

    try:
        validate_path_segment(user_id, "用户标识")
        validate_path_segment(filename, "文件名")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # 检查权限（只能删除自己的文件，除非是超管）
    if user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="没有权限删除此文件"
        )

    try:
        file_path = resolve_stored_file(file_type, user_id, filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文件不存在") from exc

    try:
        await asyncio.to_thread(file_path.unlink)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文件不存在") from exc

    return {
        "success": True,
        "message": "文件已删除"
    }
