"""
统一日志初始化与敏感信息脱敏

- configure_logging：应用唯一日志初始化入口（级别由 Settings.LOG_LEVEL 控制）
- redact_secrets：记录异常/连接信息前抹掉连接串口令与 password/token 类查询参数
"""
import logging
import re
from typing import Optional

from .config import get_settings

LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

# 连接串形如 scheme://user:password@host... 的凭据部分
_DSN_CREDENTIAL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^:@/\s]+):([^@/\s]+)@")
# query/参数中的口令类键值
_SECRET_PARAM_RE = re.compile(r"(?i)(password|passwd|pwd|secret|token)=([^&\s]+)")


def redact_secrets(text: object) -> str:
    """抹掉文本中的连接串口令与口令类查询参数，避免写入日志"""
    if not text:
        return ""
    redacted = _DSN_CREDENTIAL_RE.sub(r"\1:***@", str(text))
    redacted = _SECRET_PARAM_RE.sub(r"\1=***", redacted)
    return redacted


def configure_logging(level: Optional[str] = None) -> int:
    """
    初始化根日志（幂等）

    - 级别：显式 level 参数优先，其次 Settings.LOG_LEVEL（默认 INFO）
    - 已有 root handler（如 pytest / 外部宿主）时只调整级别，不重复添加 handler
    """
    settings = get_settings()
    level_name = (level or getattr(settings, "LOG_LEVEL", "INFO") or "INFO").upper()
    numeric_level = getattr(logging, level_name, logging.INFO)

    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(level=numeric_level, format=LOG_FORMAT)
    else:
        root_logger.setLevel(numeric_level)
    return numeric_level
