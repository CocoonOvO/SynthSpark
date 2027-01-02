"""
文件上传路由模块
处理图片、附件等文件上传（magic-byte 嗅探 + 流式限长 + 安全落盘）
"""
import asyncio
import logging
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, UploadFile, HTTPException, status

from ..config import get_settings
from ..db_manager import db_manager
from ..models.user import User
from ..prerender import prerender_trigger
from ..utils.files import (
    BodyTooLargeError,
    ensure_upload_dir,
    get_upload_dir,
    normalize_content_type,
    read_upload_limited,
    resolve_upload_content_type,
    validate_original_filename,
    validate_path_segment,
    write_bytes_exclusive,
)
from .auth import get_current_active_user

logger = logging.getLogger(__name__)

router = APIRouter()

# 允许的文件类型
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
ALLOWED_FILE_TYPES = {"application/pdf", "text/markdown", "text/plain"} | ALLOWED_IMAGE_TYPES

# 文件扩展名映射（只由白名单内容类型决定，不取客户端文件名后缀）
EXTENSION_MAP = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
    "text/markdown": ".md",
    "text/plain": ".txt"
}

# 原始文件名若带扩展名，必须落在规范类型允许的白名单内
ALLOWED_EXTENSIONS = {
    "image/jpeg": {".jpg", ".jpeg"},
    "image/png": {".png"},
    "image/gif": {".gif"},
    "image/webp": {".webp"},
    "application/pdf": {".pdf"},
    "text/markdown": {".md", ".markdown"},
    "text/plain": {".txt", ".text"},
}


def validate_file_type(content_type: str, allowed_types: set) -> bool:
    """验证文件类型（仅做声明类型白名单检查；内容真伪由 resolve_upload_content_type 嗅探）"""
    return normalize_content_type(content_type) in allowed_types


def validate_file_size(size: int) -> bool:
    """验证文件大小（统一从 Settings.MAX_UPLOAD_SIZE 读取，默认 10MB）"""
    return size <= get_settings().MAX_UPLOAD_SIZE


def generate_unique_filename(original_filename: str, content_type: str) -> str:
    """生成唯一文件名：扩展名只取白名单映射，绝不信任客户端文件名后缀"""
    ext = EXTENSION_MAP.get(content_type)
    if not ext:
        raise ValueError(f"不支持的文件类型: {content_type or '未知'}")
    return f"{uuid4()}{ext}"


def _validate_upload_extension(original_name: str, content_type: str) -> None:
    suffix = Path(original_name).suffix.lower()
    if suffix and suffix not in ALLOWED_EXTENSIONS.get(content_type, set()):
        raise ValueError("文件扩展名与内容类型不一致")


async def _read_and_validate(
    file: UploadFile,
    *,
    allowed_types: set[str],
    image_only: bool,
) -> tuple[bytes, str, str]:
    """校验声明类型/文件名 → 流式限长读取 → 内容嗅探与类型一致性校验。"""
    declared = normalize_content_type(file.content_type)
    if declared not in allowed_types:
        if image_only:
            detail = f"不支持的图片格式: {file.content_type}"
        else:
            detail = f"不支持的文件格式: {file.content_type}"
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

    try:
        original_name = validate_original_filename(file.filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        content = await read_upload_limited(file, get_settings().MAX_UPLOAD_SIZE)
    except BodyTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)) from exc
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文件为空")

    try:
        canonical_type = resolve_upload_content_type(content, declared, allowed_types)
        _validate_upload_extension(original_name, canonical_type)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return content, canonical_type, original_name


async def _prepare_upload_dir(file_type: str, user_id: str) -> Path:
    try:
        return await asyncio.to_thread(ensure_upload_dir, file_type, user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def _save_unique_file(directory: Path, make_name, content: bytes) -> str:
    """独占创建文件；若随机名碰撞则重试，绝不覆盖既有文件。"""
    last_error: Exception | None = None
    for _ in range(8):
        filename = make_name()
        try:
            validate_path_segment(filename, "文件名")
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        try:
            write_bytes_exclusive(directory / filename, content)
            return filename
        except FileExistsError as exc:
            last_error = exc
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="无法生成唯一文件名",
    ) from last_error


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("[上传] 清理临时文件失败: %s (%s)", path, exc)


def _remove_old_avatars(directory: Path, keep_filename: str) -> None:
    try:
        candidates = list(directory.glob("avatar_*"))
    except OSError as exc:
        logger.warning("[上传] 列举旧头像失败: %s (%s)", directory, exc)
        return
    for old_file in candidates:
        if old_file.name == keep_filename:
            continue
        try:
            if old_file.is_file() or old_file.is_symlink():
                old_file.unlink()
        except OSError as exc:
            logger.warning("[上传] 删除旧头像失败: %s (%s)", old_file, exc)


@router.post("/image", summary="上传图片")
async def upload_image(
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    上传图片文件

    - 支持格式: jpg, png, gif, webp（按 magic bytes 嗅探真实内容）
    - 最大 10MB（Settings.MAX_UPLOAD_SIZE，流式累计限长）
    - 保存到用户专属目录
    - 返回可访问的URL
    """
    content, canonical_type, original_name = await _read_and_validate(
        file, allowed_types=ALLOWED_IMAGE_TYPES, image_only=True
    )

    user_dir = await _prepare_upload_dir("images", current_user.id)
    filename = await asyncio.to_thread(
        _save_unique_file,
        user_dir,
        lambda: generate_unique_filename(original_name, canonical_type),
        content,
    )

    file_url = f"/api/download/{current_user.id}/images/{filename}"

    return {
        "success": True,
        "filename": filename,
        "url": file_url,
        "size": len(content),
        "content_type": canonical_type
    }


@router.post("/avatar", summary="上传头像")
@prerender_trigger("users")
async def upload_avatar(
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    上传用户头像

    - 支持格式: jpg, png, gif, webp（按 magic bytes 嗅探真实内容）
    - 校验大小 ≤ Settings.MAX_UPLOAD_SIZE
    - 先写新文件并更新用户资料，成功后才清理旧头像；DB 更新失败回滚新文件
    """
    content, canonical_type, original_name = await _read_and_validate(
        file, allowed_types=ALLOWED_IMAGE_TYPES, image_only=True
    )

    ext = EXTENSION_MAP[canonical_type]
    avatar_dir = await _prepare_upload_dir("avatars", current_user.id)
    filename = await asyncio.to_thread(
        _save_unique_file,
        avatar_dir,
        lambda: f"avatar_{uuid4().hex[:8]}{ext}",
        content,
    )

    avatar_url = f"/api/download/{current_user.id}/avatars/{filename}"
    try:
        result = await db_manager.db.update(
            "users",
            current_user.id,
            {"avatar_url": avatar_url}
        )
        if isinstance(result, dict) and result.get("success") is False:
            raise RuntimeError(result.get("error") or "更新用户头像失败")
    except Exception as exc:
        await asyncio.to_thread(_remove_quietly, avatar_dir / filename)
        if isinstance(exc, HTTPException):
            raise
        logger.warning("[上传] 头像写库失败，已回滚新文件: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="头像保存失败，请稍后重试",
        ) from exc

    await asyncio.to_thread(_remove_old_avatars, avatar_dir, filename)

    return {
        "success": True,
        "filename": filename,
        "url": avatar_url,
        "size": len(content),
        "content_type": canonical_type
    }


@router.post("/attachment", summary="上传附件")
async def upload_attachment(
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    上传附件文件

    - 支持格式: pdf, markdown, 纯文本, 图片（按内容嗅探校验）
    - 最大 10MB（Settings.MAX_UPLOAD_SIZE，流式累计限长）
    """
    content, canonical_type, original_name = await _read_and_validate(
        file, allowed_types=ALLOWED_FILE_TYPES, image_only=False
    )

    attachment_dir = await _prepare_upload_dir("attachments", current_user.id)
    filename = await asyncio.to_thread(
        _save_unique_file,
        attachment_dir,
        lambda: generate_unique_filename(original_name, canonical_type),
        content,
    )

    file_url = f"/api/download/{current_user.id}/attachments/{filename}"

    return {
        "success": True,
        "filename": filename,
        "original_name": original_name,
        "url": file_url,
        "size": len(content),
        "content_type": canonical_type
    }
