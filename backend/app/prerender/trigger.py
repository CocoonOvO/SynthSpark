"""
预渲染变更触发装饰器（独立 SEO 预渲染模块）

- 装饰器只做登记/挂钩：被装饰的异步/同步入口**成功返回后**才标脏，并唤醒后台合并扫描
  （不 await 渲染、不阻塞请求；失败/抛异常的写入口不会触发）
- 真正的重建由后台扫描的逐页源版本比对决定（精确增量），触发只负责「尽快唤起扫描」
- 周期扫描是兜底：触发丢失/失败/进程重启后的最终一致由周期扫描保证
"""
from __future__ import annotations

import functools
import inspect
import logging
from typing import Any, Callable

from .service import prerender_service

logger = logging.getLogger(__name__)


def mark_prerender_dirty(scope: str = "all") -> None:
    """登记公开页数据变更（同步、无阻塞、绝不向调用方抛异常）"""
    try:
        prerender_service.mark_dirty(scope)
    except Exception as exc:
        logger.debug("[预渲染] 登记脏标记失败（忽略）: %s", exc)


def prerender_trigger(scope: str = "all") -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    变更触发装饰器：`@prerender_trigger("posts")`

    保留原函数签名/文档（`functools.wraps`，FastAPI 仍能正确解析参数与 OpenAPI）；
    在包装函数上留 `__prerender_trigger__` 属性便于测试核对登记覆盖。
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                result = await func(*args, **kwargs)
                mark_prerender_dirty(scope)
                return result

            wrapper: Callable[..., Any] = async_wrapper
        else:

            @functools.wraps(func)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                result = func(*args, **kwargs)
                mark_prerender_dirty(scope)
                return result

            wrapper = sync_wrapper
        try:
            wrapper.__prerender_trigger__ = scope  # type: ignore[attr-defined]
        except Exception:
            pass
        return wrapper

    return decorator
