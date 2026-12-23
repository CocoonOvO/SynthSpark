"""
AI 协作任务板进程内调度器（随 FastAPI lifespan 启停）

- 按 Settings.TASK_SCHEDULER_INTERVAL_SECONDS（默认 60 秒）轮询到期的定时/周期排程
- 触发逻辑委托 task_board.process_due_schedule（单事务内锁行、推进 next_run_at）
- 可注入当前时间：TaskScheduler(now_fn=...) 或 run_once(now=...)
- 业务库未就绪时跳过本轮；单条排程/整轮异常只记日志（脱敏），不中断服务
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from .config import get_settings
from .db_manager import db_manager
from .logging_config import redact_secrets
from .task_board import process_due_schedule

logger = logging.getLogger(__name__)


class TaskScheduler:
    """任务板调度器（单实例进程内轮询）"""

    def __init__(
        self,
        now_fn: Optional[Callable[[], datetime]] = None,
        interval_seconds: Optional[int] = None,
    ) -> None:
        self._now_fn = now_fn
        self._interval_override = interval_seconds
        self._task: Optional[asyncio.Task] = None

    def current_time(self) -> datetime:
        """当前时间（可注入），统一返回 aware UTC"""
        value = self._now_fn() if self._now_fn is not None else datetime.now(timezone.utc)
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def interval_seconds(self) -> int:
        """检查间隔（秒），至少 1 秒"""
        if self._interval_override is not None:
            return max(1, int(self._interval_override))
        try:
            configured = int(get_settings().TASK_SCHEDULER_INTERVAL_SECONDS)
        except (TypeError, ValueError):
            configured = 60
        return max(1, configured)

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run_once(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """执行一轮到期排程处理，返回统计摘要"""
        current = now if now is not None else self.current_time()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        else:
            current = current.astimezone(timezone.utc)
        summary: Dict[str, Any] = {"due": 0, "created": 0, "skipped_unique": 0, "errors": 0}

        if not db_manager.is_biz_db_ready:
            logger.debug("[任务调度器] 业务数据库未就绪，跳过本轮")
            return summary
        try:
            adapter = db_manager.db
            due_ids = await adapter.list_due_schedule_ids(current)
        except Exception as e:
            summary["errors"] += 1
            logger.warning("[任务调度器] 查询到期排程失败: %s", redact_secrets(str(e)))
            return summary

        summary["due"] = len(due_ids)
        for schedule_id in due_ids:
            try:
                result = await process_due_schedule(adapter, schedule_id, current)
            except Exception as e:
                summary["errors"] += 1
                logger.warning(
                    "[任务调度器] 处理排程 %s 失败: %s", schedule_id, redact_secrets(str(e))
                )
                continue
            if result == "created":
                summary["created"] += 1
            elif result == "skipped_unique":
                summary["skipped_unique"] += 1
        return summary

    async def _loop(self) -> None:
        while True:
            try:
                summary = await self.run_once()
                if summary.get("created") or summary.get("skipped_unique") or summary.get("errors"):
                    logger.info("[任务调度器] 本轮处理完成: %s", summary)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("[任务调度器] 本轮执行异常: %s", redact_secrets(str(e)))
            try:
                await asyncio.sleep(self.interval_seconds())
            except asyncio.CancelledError:
                raise

    def start(self) -> None:
        """启动后台轮询任务（已运行时不重复启动）"""
        if self.is_running:
            return
        self._task = asyncio.create_task(self._loop(), name="task-board-scheduler")
        logger.info("[任务调度器] 已启动，检查间隔 %d 秒", self.interval_seconds())

    async def stop(self) -> None:
        """停止后台轮询任务并等待退出"""
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# 全局调度器实例（app lifespan 启停；测试可另建 TaskScheduler 注入时间）
task_scheduler = TaskScheduler()
