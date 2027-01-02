"""
预渲染周期扫描调度器（随 FastAPI lifespan 启停；进程内轮询）

- 间隔读 `Settings.PRERENDER_SCAN_INTERVAL_SECONDS`（默认 60 秒；代码钳制 1..86400）
- 每轮调用 `PrerenderService.run_scan(wait_for_lock=False)`：
  SEO 关闭跳过、业务库未就绪跳过、上一轮未完则本轮跳过（不重入）、异常只记日志
- 与任务板调度器并列，同属进程内轮询（不是独立 cron/worker）
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from ..config import get_settings
from ..logging_config import redact_secrets
from .service import PrerenderService, ScanSummary, prerender_service

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 1
MAX_INTERVAL_SECONDS = 86400
DEFAULT_INTERVAL_SECONDS = 60


class PrerenderScheduler:
    """预渲染周期扫描器（单实例进程内轮询）"""

    def __init__(
        self,
        service: Optional[PrerenderService] = None,
        interval_override: Optional[int] = None,
    ) -> None:
        self._service = service or prerender_service
        self._interval_override = interval_override
        self._task: Optional[asyncio.Task] = None

    def interval_seconds(self) -> int:
        if self._interval_override is not None:
            try:
                return max(MIN_INTERVAL_SECONDS, min(int(self._interval_override), MAX_INTERVAL_SECONDS))
            except (TypeError, ValueError):
                return DEFAULT_INTERVAL_SECONDS
        try:
            configured = int(get_settings().PRERENDER_SCAN_INTERVAL_SECONDS)
        except (TypeError, ValueError):
            configured = DEFAULT_INTERVAL_SECONDS
        return max(MIN_INTERVAL_SECONDS, min(configured, MAX_INTERVAL_SECONDS))

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run_once(self, now: Any = None) -> ScanSummary:
        """执行一轮扫描（不等待/不重入：正在扫描时直接返回 busy 摘要）"""
        return await self._service.run_scan(
            triggered_by=["periodic"], wait_for_lock=False, now=now
        )

    async def _loop(self) -> None:
        while True:
            try:
                summary = await self.run_once()
                if (
                    summary.rebuilt
                    or summary.failed
                    or summary.removed
                    or summary.sitemap_written
                    or summary.robots_written
                ):
                    logger.info(
                        "[预渲染] 周期扫描完成：重建 %d / 失败 %d / 清理 %d",
                        summary.rebuilt,
                        summary.failed,
                        summary.removed,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[预渲染] 周期扫描异常: %s", redact_secrets(str(exc)))
            try:
                await asyncio.sleep(self.interval_seconds())
            except asyncio.CancelledError:
                raise

    def start(self) -> None:
        """启动后台周期扫描（幂等；不阻塞启动）"""
        if self.is_running:
            return
        self._task = asyncio.create_task(self._loop(), name="prerender-scheduler")
        logger.info("[预渲染] 周期扫描已启动，间隔 %d 秒", self.interval_seconds())

    async def stop(self) -> None:
        """停止后台周期扫描并等待退出（幂等）"""
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# 全局调度器实例（app lifespan 启停；测试可另建注入 service/间隔）
prerender_scheduler = PrerenderScheduler()
