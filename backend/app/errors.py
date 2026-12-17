"""
统一错误语义与集中异常映射

- AppError 层级：携带 HTTP 状态码、稳定 code 与可对外 message
- DatabaseUnavailableError：数据库未连接/连接失败/执行异常 → 503
- 集中映射：唯一/FK 约束冲突 → 409；数据格式/约束错误 → 400；DB 故障 → 503；其余 → 500
- DEBUG 才在 detail 中附带详细错误（输出前统一脱敏）；生产只返回通用错误
- 所有异常日志输出前统一经 redact_secrets 脱敏（连接串口令/口令类参数不落日志）
"""
import asyncio
import logging
import sqlite3
from typing import Any, Optional, Tuple

import asyncpg
from fastapi import HTTPException

from .logging_config import redact_secrets

logger = logging.getLogger(__name__)


class AppError(Exception):
    """应用级异常基类（对外暴露稳定的 status_code / code / message）"""

    status_code = 500
    code = "INTERNAL_ERROR"
    default_message = "服务器内部错误"

    def __init__(self, message: Optional[str] = None, *, error: Optional[str] = None):
        self.message = message or self.default_message
        self.error = error
        super().__init__(self.message)


class DatabaseUnavailableError(AppError):
    """数据库不可用（未连接/连接失败/执行异常）→ 503"""

    status_code = 503
    code = "DATABASE_UNAVAILABLE"
    default_message = "数据库服务暂不可用"


class ConflictError(AppError):
    """数据冲突 → 409"""

    status_code = 409
    code = "CONFLICT"
    default_message = "数据冲突"


class BadRequestError(AppError):
    """请求无效 → 400"""

    status_code = 400
    code = "BAD_REQUEST"
    default_message = "请求无效"


_DB_RUNTIME_HINTS = (
    "database",
    "not connected",
    "connection",
    "pool",
    "postgres",
    "sqlite",
    "数据库",
    "连接",
)

# 可由全局映射为 409/400 的数据库约束/数据格式异常（从适配器原样透传）
CONSTRAINT_EXCEPTION_TYPES = (
    asyncpg.UniqueViolationError,
    asyncpg.ForeignKeyViolationError,
    asyncpg.IntegrityConstraintViolationError,
    asyncpg.DataError,
    sqlite3.IntegrityError,
)


def is_database_error(exc: Exception) -> bool:
    """判断异常是否属于数据库故障（用于决定是否回退/降级）"""
    if isinstance(exc, DatabaseUnavailableError):
        return True
    if isinstance(exc, (asyncpg.PostgresError, asyncpg.InterfaceError, sqlite3.Error)):
        return True
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError)):
        return True
    if isinstance(exc, RuntimeError):
        msg = str(exc).lower()
        return any(hint in msg for hint in _DB_RUNTIME_HINTS)
    return False


def _describe(exc: Exception) -> Tuple[int, str, str, str]:
    """返回 (status_code, code, message, error_detail)"""
    if isinstance(exc, AppError):
        return exc.status_code, exc.code, exc.message, exc.error or ""
    if isinstance(exc, asyncpg.UniqueViolationError):
        return 409, "CONFLICT", "数据冲突：已存在相同记录", str(exc)
    if isinstance(exc, asyncpg.ForeignKeyViolationError):
        return 409, "FOREIGN_KEY_CONFLICT", "数据冲突：关联数据不存在或仍被引用", str(exc)
    if isinstance(exc, asyncpg.IntegrityConstraintViolationError):
        return 400, "INVALID_DATA", "数据不满足约束", str(exc)
    if isinstance(exc, asyncpg.DataError):
        return 400, "INVALID_PARAMETER", "请求参数格式无效", str(exc)
    if isinstance(exc, sqlite3.IntegrityError):
        msg = str(exc)
        if "UNIQUE constraint failed" in msg:
            return 409, "CONFLICT", "数据冲突：已存在相同记录", msg
        if "FOREIGN KEY constraint failed" in msg:
            return 409, "FOREIGN_KEY_CONFLICT", "数据冲突：关联数据不存在或仍被引用", msg
        return 400, "INVALID_DATA", "数据不满足约束", msg
    if isinstance(
        exc,
        (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            sqlite3.Error,
            ConnectionError,
            TimeoutError,
            asyncio.TimeoutError,
        ),
    ):
        return 503, "DATABASE_UNAVAILABLE", "数据库服务暂不可用", str(exc)
    if isinstance(exc, RuntimeError):
        msg = str(exc)
        if any(hint in msg.lower() for hint in _DB_RUNTIME_HINTS):
            return 503, "DATABASE_UNAVAILABLE", "数据库服务暂不可用", msg
    return 500, "INTERNAL_ERROR", "服务器内部错误", str(exc)


def build_error_detail(exc: Exception, debug_mode: bool) -> Tuple[int, Any]:
    """
    构建 detail 内容（不含外层 {"detail": ...}）

    - 500 生产：字符串 "服务器内部错误"（保持既有全局错误体）
    - 500 DEBUG：{"message", "error", "type"}
    - 其他状态：{"message", "code"}；DEBUG 且有错误详情时附加脱敏后的 "error"
    """
    if isinstance(exc, HTTPException):
        return exc.status_code, exc.detail
    status_code, code, message, error_detail = _describe(exc)
    if status_code == 500:
        if debug_mode:
            return 500, {
                "message": message,
                "error": redact_secrets(str(exc)),
                "type": type(exc).__name__,
            }
        return 500, message
    detail: dict = {"message": message, "code": code}
    if debug_mode and error_detail:
        detail["error"] = redact_secrets(error_detail)
    return status_code, detail


def build_error_payload(exc: Exception, debug_mode: bool) -> Tuple[int, dict]:
    """构建完整错误响应体（保持 FastAPI {"detail": ...} 结构）"""
    status_code, detail = build_error_detail(exc, debug_mode)
    return status_code, {"detail": detail}


def http_exception_for(exc: Exception, debug_mode: bool) -> HTTPException:
    """把异常转换为 HTTPException（供 admin/site_config 等自行 catch 的处理器复用）"""
    if isinstance(exc, HTTPException):
        return exc
    status_code, detail = build_error_detail(exc, debug_mode)
    if status_code == 500 and not debug_mode and isinstance(detail, str):
        # admin/site_config 原先的生产错误体为 {"detail": {"message": "服务器内部错误"}}
        detail = {"message": detail}
    return HTTPException(status_code=status_code, detail=detail)


def log_exception(exc: Exception, status_code: int, prefix: str = "") -> None:
    """记录异常日志（脱敏；HTTPException 由调用方自行处理）"""
    text = redact_secrets(str(exc))
    label = f"{prefix} " if prefix else ""
    if status_code >= 500:
        if isinstance(exc, AppError) or is_database_error(exc):
            logger.error("%s[%s] %s: %s", label, status_code, type(exc).__name__, text)
        else:
            logger.exception("%s[%s] 未处理的异常: %s", label, status_code, text)
    else:
        logger.warning("%s[%s] %s: %s", label, status_code, type(exc).__name__, text)
