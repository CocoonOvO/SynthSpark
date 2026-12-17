"""上传/下载与文件内容校验的公共工具（标准库实现，不依赖 Pillow/python-magic）。"""
import os
import re
from pathlib import Path
from typing import Optional

from ..config import get_settings

# 上传目录允许的二级子目录（与 download.py 的白名单一致）
UPLOAD_SUBDIRS = frozenset({"images", "avatars", "attachments"})

# 内容嗅探得到的规范 MIME 集合（与 upload.py 的 ALLOWED_* 白名单对齐）
IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
TEXT_MIME_TYPES = frozenset({"text/markdown", "text/plain"})
PDF_MIME_TYPE = "application/pdf"

# 路径段白名单：字母数字开头，只允许字母数字、点、下划线、短横线（不含 .. 与路径分隔符）
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# 流式读取的块大小
READ_CHUNK_SIZE = 64 * 1024

# 可执行文件/脚本的常见魔数（用于拒绝伪装成文本的上传）
_EXECUTABLE_MAGICS = (
    b"\x7fELF",
    b"MZ",
    b"\xca\xfe\xba\xbe",
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
)

# 文本文件里拒绝的文档型/可执行标记（防止 text/plain 夹带 HTML/SVG/XML/脚本）
_ACTIVE_TEXT_HEAD_RE = re.compile(
    r"^<\s*(?:!doctype|html|head|body|script|svg|iframe|object|embed|xml|\?xml)\b"
)


class BodyTooLargeError(Exception):
    """请求体（或上传文件）超过上限。"""

    def __init__(self, max_bytes: int, label: str = "请求体"):
        self.max_bytes = max_bytes
        self.label = label
        super().__init__(f"{label}超过限制：最多 {max_bytes} 字节")


def get_upload_dir() -> Path:
    upload_dir = Path(get_settings().UPLOAD_DIR)
    upload_dir.mkdir(parents=True, exist_ok=True)
    return upload_dir


def normalize_content_type(content_type: Optional[str]) -> str:
    """取声明的 MIME 主类型并小写化（忽略 charset 等参数）。"""
    return (content_type or "").split(";", 1)[0].strip().lower()


def sniff_image_type(data: bytes) -> Optional[str]:
    """按 magic bytes 判断真实图片类型；只认 JPEG/PNG/GIF/WebP。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_valid_pdf(data: bytes) -> bool:
    """PDF 需有 '%PDF-<主>.<次>' 版本头（拒绝 %PDF-fake 这类假货）。"""
    return re.match(rb"^%PDF-\d\.\d", data) is not None


def is_safe_text_content(data: bytes) -> bool:
    """校验纯文本/ Markdown：必须是安全 UTF-8 文本，不含可执行/HTML/SVG 伪装。"""
    if not data:
        return False
    if b"\x00" in data:
        return False
    if data.startswith(_EXECUTABLE_MAGICS):
        return False
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    for ch in text:
        code = ord(ch)
        if (code < 32 and ch not in "\t\n\r") or code == 127:
            return False
    stripped = text.lstrip()
    if stripped.startswith("#!"):
        return False
    if _ACTIVE_TEXT_HEAD_RE.match(stripped[:512].lower()):
        return False
    return True


def resolve_upload_content_type(data: bytes, declared_type: str, allowed_types: set[str]) -> str:
    """
    结合声明的 Content-Type 与真实内容嗅探，返回规范 MIME；不一致/伪装/非法时抛 ValueError。

    规则：
    · 声明类型必须先在 allowed_types 白名单内；
    · 图片/PDF 必须与 magic-byte 嗅探结果一致；
    · 文本类必须通过安全文本校验（Markdown 与纯文本靠内容无法区分，保留声明类型）。
    """
    declared = normalize_content_type(declared_type)
    if declared not in allowed_types:
        raise ValueError(f"不支持的文件类型: {declared or '未知'}")
    if declared in IMAGE_MIME_TYPES:
        detected = sniff_image_type(data)
        if detected != declared:
            raise ValueError("文件内容与声明的图片类型不一致，或不是有效图片")
        return detected
    if declared == PDF_MIME_TYPE:
        if not is_valid_pdf(data):
            raise ValueError("文件内容不是有效的 PDF")
        return PDF_MIME_TYPE
    if declared in TEXT_MIME_TYPES:
        if not is_safe_text_content(data):
            raise ValueError("文本文件包含可执行/伪装内容或不是有效的 UTF-8 文本")
        return declared
    raise ValueError(f"不支持的文件类型: {declared or '未知'}")


def validate_original_filename(raw: Optional[str]) -> str:
    """净化并校验客户端原始文件名：拒绝空名、路径分隔符、..、控制字符与超长名。"""
    name = (raw or "").strip()
    if not name:
        raise ValueError("文件名不能为空")
    if len(name.encode("utf-8")) > 255:
        raise ValueError("文件名过长")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError("文件名包含非法控制字符")
    if "/" in name or "\\" in name:
        raise ValueError("文件名不能包含路径分隔符")
    if name in {".", ".."} or ".." in name:
        raise ValueError("文件名不能包含 ..")
    if name.startswith("."):
        raise ValueError("文件名不能以点开头")
    if re.match(r"^[A-Za-z]:", name):
        raise ValueError("文件名不能是绝对路径")
    return name


def validate_path_segment(segment: str, label: str = "路径参数") -> str:
    """校验 URL 中用户可控的单个路径段（user_id / filename）。"""
    if not isinstance(segment, str) or not segment or len(segment) > 255:
        raise ValueError(f"非法的{label}")
    if ".." in segment or "/" in segment or "\\" in segment or "\x00" in segment:
        raise ValueError(f"非法的{label}")
    if not _SAFE_SEGMENT_RE.fullmatch(segment):
        raise ValueError(f"非法的{label}")
    return segment


def ensure_upload_dir(file_type: str, user_id: str) -> Path:
    """返回用户上传子目录的规范绝对路径；拒绝目录穿越与符号链接逃逸。"""
    if file_type not in UPLOAD_SUBDIRS:
        raise ValueError("无效的文件类型")
    uid = validate_path_segment(user_id, "用户标识")
    base = get_upload_dir().resolve()
    type_dir = base / file_type
    user_dir = type_dir / uid
    for path in (type_dir, user_dir):
        if path.is_symlink():
            raise ValueError("上传目录不安全")
    try:
        user_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError("上传目录不安全") from exc
    resolved = user_dir.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise ValueError("上传目录不安全") from exc
    if resolved != user_dir:
        raise ValueError("上传目录不安全")
    return resolved


def resolve_stored_file(file_type: str, user_id: str, filename: str) -> Path:
    """解析已存储文件：仅允许 uploads 白名单子目录内、非符号链接的普通文件。"""
    if file_type not in UPLOAD_SUBDIRS:
        raise ValueError("无效的文件类型")
    uid = validate_path_segment(user_id, "用户标识")
    fname = validate_path_segment(filename, "文件名")
    base = get_upload_dir().resolve()
    type_dir = base / file_type
    user_dir = type_dir / uid
    raw = user_dir / fname
    for path in (type_dir, user_dir, raw):
        if path.is_symlink():
            raise FileNotFoundError("文件不存在")
    try:
        resolved = raw.resolve()
    except OSError as exc:
        raise FileNotFoundError("文件不存在") from exc
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise FileNotFoundError("文件不存在") from exc
    if not resolved.is_file():
        raise FileNotFoundError("文件不存在")
    return resolved


def write_bytes_exclusive(path: Path, content: bytes) -> None:
    """独占创建并写入（O_EXCL）：目标已存在则抛 FileExistsError，绝不覆盖旧文件。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


async def read_upload_limited(file, max_bytes: int) -> bytes:
    """分块读取上传文件，累计超过 max_bytes 立即抛 BodyTooLargeError（不会整文件读入内存）。"""
    limit = max(int(max_bytes), 0)
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = limit - total
        chunk = await file.read(min(READ_CHUNK_SIZE, remaining + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise BodyTooLargeError(limit, "文件大小")
        chunks.append(chunk)
    return b"".join(chunks)


async def read_request_body_limited(request, max_bytes: int) -> bytes:
    """分块读取请求体并限制总字节数；先看 Content-Length，缺失/偏小时再由流式累计兜底。"""
    limit = max(int(max_bytes), 0)
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise BodyTooLargeError(limit, "请求体")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise BodyTooLargeError(limit, "请求体")
        chunks.append(chunk)
    return b"".join(chunks)
