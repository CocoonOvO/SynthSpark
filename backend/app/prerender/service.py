"""
独立 SEO 预渲染服务：开关 / 批量取数 / 增量重建 / 清理 / sitemap / robots / 触发后台扫描

核心流程（每次扫描，串行执行，不重入）：
1. 动态读取配置库 `site_config.seo`：`enabled` 非 true → 直接跳过（不生成、不刷新、不清理、
   不调渲染器）；目录内已有产物保持原样；重开后由周期扫描补齐/更新
2. 业务库未就绪 / 输出目录不可用 / 渲染 CLI 未配置 → 记日志跳过（不抛 500、不阻塞服务）
3. 经 `db_manager.db` 适配器批量取公开数据（固定条数查询，不逐页查库）→ 期望页面集合 + 每页 sourceVersion
4. 读 manifest + 当前构建号：逐页比对 sourceVersion / templateVersion / buildId / 文件 hash，
   只重建过期页；未变化页不动（mtime/内容保持不变）
5. 调渲染 CLI（一次批量；单页失败/超时按 jobIndex/route 定位剔除或降级逐页隔离，其余页继续）
6. 原子写入产物 + 更新 manifest；清理不再期望的 manifest 条目与 post/user 下孤儿 html
7. 生成/更新 sitemap.xml（siteUrl 为空时跳过写入，旧文件保留）与 robots.txt（为空时省略 Sitemap 行）
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote

from ..config import get_settings
from ..logging_config import redact_secrets
from ..db_manager import db_manager
from .data import DesiredState, PageSpec, build_desired_state
from .renderer import JOB_VERSION, RendererClient, RendererError, RendererOutput
from .routes import is_safe_rel_path
from .sitemap import (
    build_robots,
    build_sitemap,
    extract_seo_settings,
    normalize_site_url,
)
from .storage import (
    MANIFEST_NAME,
    MANIFEST_VERSION,
    TEMPLATE_VERSION,
    atomic_write_bytes,
    cleanup_temp_files,
    file_matches,
    list_orphan_html,
    load_manifest,
    save_manifest,
    sha256_bytes,
)

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = "./prerender"

# 单页数据/渲染错误：可按 jobIndex/route 定位后剔除该页、其余继续
ISOLATABLE_ERROR_CODES = {
    "INVALID_DATA",
    "INVALID_ROUTE",
    "ROUTE_MISMATCH",
    "RENDER_FAILED",
    "INVALID_CLOCK",
    "INVALID_JOB",
}
MAX_BATCH_ISOLATION_ROUNDS = 8
MAX_CONSECUTIVE_INDIVIDUAL_FAILURES = 3
MAX_HTML_BYTES = 16 * 1024 * 1024


@dataclass
class ScanSummary:
    enabled: bool = False
    skipped: str = ""
    pages_total: int = 0
    rebuilt: int = 0
    failed: int = 0
    removed: int = 0
    sitemap_written: bool = False
    robots_written: bool = False
    db_queries: int = 0
    duration_ms: int = 0
    error: str = ""
    triggered_by: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "skipped": self.skipped,
            "pages_total": self.pages_total,
            "rebuilt": self.rebuilt,
            "failed": self.failed,
            "removed": self.removed,
            "sitemap_written": self.sitemap_written,
            "robots_written": self.robots_written,
            "db_queries": self.db_queries,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "triggered_by": list(self.triggered_by),
        }


@dataclass
class RenderArtifact:
    route: str
    page: str
    html: str
    hash: str
    bytes: int
    cli_file: Optional[str] = None
    cli_hash: Optional[str] = None
    build_id: Optional[str] = None


def resolve_output_dir(settings: Any) -> Path:
    """解析预渲染输出目录（相对路径按 backend 目录解析；空值回退默认）"""
    raw = str(getattr(settings, "PRERENDER_OUTPUT_DIR", "") or "").strip() or DEFAULT_OUTPUT_DIR
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return path.resolve()


async def _default_config_provider() -> dict[str, Any]:
    from ..config_db import config_db_manager

    def _load() -> dict[str, Any]:
        try:
            config = config_db_manager.get_site_config()
        except Exception:
            return {}
        return config if isinstance(config, dict) else {}

    return await asyncio.to_thread(_load)


def _default_adapter_provider() -> Any:
    if not db_manager.is_biz_db_ready:
        return None
    return db_manager.db


def _truthy_env(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def load_public_avatars() -> dict[str, Any]:
    """
    读取公开点阵头像映射（渲染 job 的 avatars）。

    头像服务未启用（ICESPARK_AVATAR_ENABLED 非真值）→ unavailable + 空表（与前端 SPA 一致）；
    启用时读头像存储（复用内置 avatar 服务的读取逻辑）；读取失败按 unavailable 处理。
    """
    if not _truthy_env(os.environ.get("ICESPARK_AVATAR_ENABLED")):
        return {"map": {}, "state": "unavailable"}
    try:
        from ..services.builtin import avatar as avatar_module

        data = avatar_module._read_store_sync()
    except Exception as exc:
        logger.warning("[预渲染] 读取点阵头像存储失败，按不可用处理: %s", redact_secrets(str(exc)))
        return {"map": {}, "state": "unavailable"}
    avatars = data.get("avatars") if isinstance(data, dict) else {}
    clean: dict[str, dict[str, Any]] = {}
    if isinstance(avatars, dict):
        for username, record in avatars.items():
            if not isinstance(username, str) or not isinstance(record, dict):
                continue
            rows = record.get("rows")
            if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
                continue
            entry: dict[str, Any] = {"rows": list(rows)}
            if record.get("userId"):
                entry["userId"] = record["userId"]
            if record.get("updatedAt"):
                entry["updatedAt"] = record["updatedAt"]
            clean[username] = entry
    return {"map": clean, "state": "ready"}


def _decoded_path(route: str) -> str:
    try:
        return unquote(route)
    except Exception:
        return route


def _locate_failed(pages: list[PageSpec], error: RendererError) -> Optional[int]:
    if isinstance(error.job_index, int) and 0 <= error.job_index < len(pages):
        return error.job_index
    if error.route:
        for index, spec in enumerate(pages):
            if spec.route == error.route:
                return index
        decoded = _decoded_path(error.route)
        for index, spec in enumerate(pages):
            if _decoded_path(spec.route) == decoded:
                return index
    return None


def _validate_result_html(html: Any) -> Optional[str]:
    if not isinstance(html, str):
        return "html 不是字符串"
    text = html.strip()
    if not text:
        return "html 为空"
    if len(text.encode("utf-8", "ignore")) > MAX_HTML_BYTES:
        return "html 过大"
    if "\x00" in text:
        return "html 含 NUL 字符"
    if not text.startswith("<"):
        return "html 不是文档"
    lower = text.lower()
    if "<html" not in lower:
        return "html 缺少 <html> 根元素"
    if "</html>" not in lower:
        return "html 缺少 </html> 闭合标签"
    return None


def _map_render_results(
    pages: list[PageSpec], output: RendererOutput
) -> tuple[list[tuple[PageSpec, RenderArtifact]], list[tuple[PageSpec, str]]]:
    """把 CLI 返回结果按路由映射到期望页面并校验 HTML（路径一律取后端白名单，不信任 CLI 的 file）"""
    by_route: dict[str, dict[str, Any]] = {}
    for raw in output.results:
        route = raw.get("route")
        if isinstance(route, str) and route not in by_route:
            by_route[route] = raw
    requested_routes = {spec.route for spec in pages}
    for route in list(by_route):
        if route not in requested_routes:
            logger.warning("[预渲染] 渲染器返回了未请求的页面，已忽略: %s", route)

    succeeded: list[tuple[PageSpec, RenderArtifact]] = []
    failed: list[tuple[PageSpec, str]] = []
    for spec in pages:
        raw = by_route.pop(spec.route, None)
        if raw is None:
            decoded = _decoded_path(spec.route)
            for candidate, value in list(by_route.items()):
                if _decoded_path(candidate) == decoded:
                    raw = by_route.pop(candidate)
                    break
        if raw is None:
            failed.append((spec, "渲染器未返回该页结果"))
            logger.warning("[预渲染] 渲染器输出缺少页面: %s", spec.route)
            continue
        html = raw.get("html")
        invalid = _validate_result_html(html)
        if invalid:
            failed.append((spec, f"输出 HTML 不合法：{invalid}"))
            logger.warning("[预渲染] 渲染器输出 HTML 不合法（%s）: %s", spec.route, invalid)
            continue
        encoded = html.encode("utf-8")
        cli_file = raw.get("file") if isinstance(raw.get("file"), str) else None
        cli_hash = raw.get("hash") if isinstance(raw.get("hash"), str) else None
        artifact = RenderArtifact(
            route=spec.route,
            page=spec.page,
            html=html,
            hash=sha256_bytes(encoded),
            bytes=len(encoded),
            cli_file=cli_file,
            cli_hash=cli_hash,
            build_id=output.build_id,
        )
        if cli_hash and cli_hash != artifact.hash:
            logger.warning("[预渲染] 渲染器 hash 与后端计算不一致（%s），以后端计算为准", spec.route)
        if cli_file is not None and cli_file != spec.file:
            logger.warning("[预渲染] 渲染器 file 与后端白名单路径不一致（%s），以后端路径为准", spec.route)
        succeeded.append((spec, artifact))
    return succeeded, failed


class PrerenderService:
    """独立 SEO 预渲染服务（全局单例在模块底部；测试可注入各 provider）"""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], Any]] = None,
        config_provider: Optional[Callable[[], Any]] = None,
        adapter_provider: Optional[Callable[[], Any]] = None,
        avatars_provider: Optional[Callable[[], Any]] = None,
        renderer: Optional[RendererClient] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        debounce_seconds: float = 0.5,
    ) -> None:
        self._settings_getter = settings_getter or get_settings
        self._config_provider = config_provider or _default_config_provider
        self._adapter_provider = adapter_provider or _default_adapter_provider
        self._avatars_provider = avatars_provider or load_public_avatars
        self._renderer = renderer or RendererClient(self._settings_getter)
        self._now_fn = now_fn
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._scanning = False
        self._dirty: set[str] = set()
        self._flush_task: Optional[asyncio.Task] = None
        self._started = False

    # ── 时间 ──
    def now(self) -> datetime:
        value = self._now_fn() if self._now_fn is not None else datetime.now(timezone.utc)
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    # ── 触发（只登记 + 后台合并，不阻塞请求） ──
    def mark_dirty(self, scope: str = "all") -> None:
        try:
            self._dirty.add(str(scope or "all"))
            if not self._started:
                return
            task = self._flush_task
            if task is not None and not task.done():
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._flush_task = loop.create_task(self._flush_loop(), name="prerender-trigger")
        except Exception as exc:  # 触发登记绝不向请求路径抛异常
            logger.warning("[预渲染] 登记变更失败（忽略）: %s", redact_secrets(str(exc)))

    def dirty_scopes(self) -> list[str]:
        return sorted(self._dirty)

    def clear_dirty(self) -> None:
        self._dirty.clear()

    def start(self) -> None:
        """启用触发后台合并扫描（随 lifespan 启动）；不阻塞调用方"""
        self._started = True
        if self._dirty and (self._flush_task is None or self._flush_task.done()):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._flush_task = loop.create_task(self._flush_loop(), name="prerender-trigger")

    async def stop(self) -> None:
        """停用触发后台任务（取消进行中的触发扫描，渲染子进程在渲染层 finally 中回收）"""
        self._started = False
        task = self._flush_task
        self._flush_task = None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _flush_loop(self) -> None:
        try:
            while self._dirty:
                if self._debounce_seconds > 0:
                    await asyncio.sleep(self._debounce_seconds)
                scopes = sorted(self._dirty)
                self._dirty.clear()
                try:
                    summary = await self.run_scan(triggered_by=scopes, wait_for_lock=True)
                    if (
                        summary.rebuilt
                        or summary.failed
                        or summary.removed
                        or summary.sitemap_written
                        or summary.robots_written
                    ):
                        logger.info(
                            "[预渲染] 触发扫描（%s）完成：重建 %d / 失败 %d / 清理 %d",
                            ",".join(scopes),
                            summary.rebuilt,
                            summary.failed,
                            summary.removed,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("[预渲染] 触发扫描异常: %s", redact_secrets(str(exc)))
        except asyncio.CancelledError:
            raise
        finally:
            self._flush_task = None

    async def wait_idle(self, timeout: float = 5.0) -> None:
        """等待进行中的触发扫描结束（测试/收尾用；无脏标记且无触发任务时立即返回）"""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            task = self._flush_task
            if not self._dirty and (task is None or task.done()):
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("等待预渲染触发扫描超时")
            await asyncio.sleep(0.01)

    async def flush_now(self) -> ScanSummary:
        """立即执行一次扫描（清空脏标记；测试/手动补偿用）"""
        scopes = sorted(self._dirty) or ["manual"]
        self._dirty.clear()
        return await self.run_scan(triggered_by=scopes, wait_for_lock=True)

    # ── 扫描入口 ──
    async def run_scan(
        self,
        *,
        triggered_by: Optional[list[str]] = None,
        force_full: bool = False,
        wait_for_lock: bool = True,
        now: Optional[datetime] = None,
    ) -> ScanSummary:
        if not wait_for_lock and self._scanning:
            return ScanSummary(skipped="busy", triggered_by=list(triggered_by or []))
        while self._scanning:
            await asyncio.sleep(0.02)
        self._scanning = True
        try:
            return await self._scan_locked(list(triggered_by or []), force_full, now)
        finally:
            self._scanning = False

    async def _scan_locked(
        self, triggered_by: list[str], force_full: bool, now: Optional[datetime]
    ) -> ScanSummary:
        started = time.monotonic()
        scan_now = now if now is not None else self.now()
        if scan_now.tzinfo is None:
            scan_now = scan_now.replace(tzinfo=timezone.utc)
        else:
            scan_now = scan_now.astimezone(timezone.utc)
        summary = ScanSummary(triggered_by=list(triggered_by))
        settings = self._settings_getter()

        # 1) 动态开关：每次扫描现读配置库；关闭 → 不生成/不刷新/不清理/不调渲染器
        try:
            config = await self._config_provider()
        except Exception as exc:
            logger.warning(
                "[预渲染] 读取站点配置失败，按 SEO 关闭处理: %s", redact_secrets(str(exc))
            )
            config = {}
        enabled, raw_site_url = extract_seo_settings(config)
        if not enabled:
            summary.skipped = "seo_disabled"
            logger.debug("[预渲染] SEO 开关关闭，跳过本轮（不清空已有预渲染目录）")
            return summary
        summary.enabled = True

        # 2) 业务库就绪检查（未就绪只跳过，不报错）
        try:
            adapter = self._adapter_provider()
        except Exception:
            adapter = None
        if adapter is None:
            summary.skipped = "biz_db_not_ready"
            logger.info("[预渲染] 业务数据库未就绪，跳过本轮")
            return summary

        # 3) 输出目录（不存在则创建；不可写则记日志跳过）
        try:
            output_dir = resolve_output_dir(settings)
            output_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            summary.skipped = "output_dir_error"
            summary.error = redact_secrets(str(exc))[:300]
            logger.warning(
                "[预渲染] 预渲染输出目录不可用（PRERENDER_OUTPUT_DIR）：%s", summary.error
            )
            return summary

        # 4) 渲染 CLI 配置（空/非法 → 未配置，跳过）
        renderer = self._renderer
        if not renderer.command_argv():
            summary.skipped = "renderer_unconfigured"
            logger.warning(
                "[预渲染] 渲染 CLI 未配置或非法（PRERENDER_RENDERER_COMMAND），跳过本轮"
            )
            return summary

        # 5) 站点地址与头像 + 批量取数
        site_url = normalize_site_url(raw_site_url)
        if raw_site_url and not site_url:
            logger.warning(
                "[预渲染] seo.siteUrl 非法（仅接受无空白/查询/片段的 http(s) 绝对地址），按空处理"
            )
        if not site_url:
            logger.warning(
                "[预渲染] seo.siteUrl 为空：跳过 sitemap 写入（旧文件保留），robots 省略 Sitemap 行"
            )
        try:
            avatars = await asyncio.to_thread(self._avatars_provider)
        except Exception as exc:
            logger.warning(
                "[预渲染] 读取公开头像失败，按不可用处理: %s", redact_secrets(str(exc))
            )
            avatars = {"map": {}, "state": "unavailable"}
        if not isinstance(avatars, dict):
            avatars = {"map": {}, "state": "unavailable"}

        try:
            desired: DesiredState = await build_desired_state(
                adapter, site_config=config, avatars=avatars
            )
        except Exception as exc:
            summary.skipped = "error"
            summary.error = redact_secrets(str(exc))[:300]
            summary.duration_ms = int((time.monotonic() - started) * 1000)
            logger.warning(
                "[预渲染] 批量取数失败，跳过本轮（现有产物保持不变）: %s", summary.error
            )
            return summary
        summary.pages_total = len(desired.pages)
        summary.db_queries = desired.db_queries

        # 6) 清理残留临时文件 + 读清单
        cleanup_temp_files(output_dir)
        manifest = load_manifest(output_dir)
        pages_map: dict[str, dict[str, Any]] = manifest["pages"]

        # 7) 当前构建号（可从 dist 预先读到；读不到时退回清单/CLI 返回值）
        current_build_id = renderer.detect_build_id()
        manifest_build_id = manifest.get("buildId")

        # 8) 逐页判断过期（源版本 / 模板版本 / 构建号 / 文件完整性）
        stale: list[PageSpec] = []
        for spec in desired.pages:
            entry = pages_map.get(spec.file)
            if force_full or self._is_stale(
                output_dir, spec, entry, current_build_id, manifest_build_id
            ):
                stale.append(spec)

        # 9) 渲染过期页（单条失败/超时隔离）
        artifacts: list[tuple[PageSpec, RenderArtifact]] = []
        failed: list[tuple[PageSpec, str]] = []
        render_build_id: Optional[str] = None
        if stale:
            ok_pairs, failed, render_build_id = await self._render_pages(
                stale, renderer, config, avatars
            )
            artifacts.extend(ok_pairs)

        target_build_id = render_build_id or current_build_id or manifest_build_id
        rendered_files = {spec.file for spec, _ in artifacts}
        failed_files = {spec.file for spec, _ in failed}

        # 9b) CLI 返回的 buildId 与清单不同（前端重新构建）：其余未过期页也按新构建重建一轮
        if render_build_id and render_build_id != manifest_build_id:
            second: list[PageSpec] = []
            for spec in desired.pages:
                if spec.file in rendered_files or spec.file in failed_files:
                    continue
                entry = pages_map.get(spec.file)
                if not isinstance(entry, dict) or entry.get("buildId") != render_build_id:
                    second.append(spec)
            if second:
                ok_pairs, failed_second, _ = await self._render_pages(
                    second, renderer, config, avatars
                )
                artifacts.extend(ok_pairs)
                failed.extend(failed_second)
                rendered_files.update(spec.file for spec, _ in ok_pairs)
                failed_files.update(spec.file for spec, _ in failed_second)

        # 10) 原子写入渲染产物 + 更新清单条目
        changed = False
        for spec, artifact in artifacts:
            if not is_safe_rel_path(spec.file):
                failed.append((spec, "非法的预渲染文件路径"))
                logger.warning("[预渲染] 拒绝写入白名单之外的路径: %r", spec.file)
                continue
            # 词法拼接（白名单路径不含 .. / 绝对路径 / 反斜杠），os.replace 会替换掉同名符号链接本身
            target = output_dir / spec.file
            try:
                atomic_write_bytes(target, artifact.html.encode("utf-8"))
            except Exception as exc:
                failed.append((spec, f"写入失败：{redact_secrets(str(exc))[:200]}"))
                logger.warning(
                    "[预渲染] 写入 %s 失败: %s", spec.file, redact_secrets(str(exc))
                )
                continue
            pages_map[spec.file] = {
                "path": spec.file,
                "route": spec.route,
                "type": spec.page,
                "sourceVersion": spec.source_version,
                "sourceUpdatedAt": spec.source_updated_at,
                "buildId": target_build_id or artifact.build_id,
                "templateVersion": TEMPLATE_VERSION,
                "generatedAt": scan_now.isoformat(),
                "hash": artifact.hash,
                "bytes": artifact.bytes,
            }
            changed = True
            summary.rebuilt += 1
        summary.failed = len(failed)

        # 11) 清理不再期望的页面（清单条目 + post/user 下孤儿 html）
        desired_files = {spec.file for spec in desired.pages}
        removed = 0
        for rel in sorted(list(pages_map.keys())):
            if rel in desired_files:
                continue
            if self._remove_file(output_dir, rel):
                removed += 1
            pages_map.pop(rel, None)
            changed = True
        for rel in list_orphan_html(output_dir, desired_files):
            if self._remove_file(output_dir, rel):
                removed += 1
        summary.removed = removed

        # 12) sitemap / robots（按内容变化才写；siteUrl 为空时 robots 仍生成但不含 Sitemap 行）
        if site_url:
            # sitemap 只收录当前清单里真实存在的页面（渲染失败且从未生成过的页面暂不收录，避免死链）
            route_to_file = {spec.route: spec.file for spec in desired.pages}
            live_entries = [
                entry
                for entry in desired.sitemap_entries
                if route_to_file.get(entry.route) in pages_map
            ]
            sitemap_text = build_sitemap(site_url, live_entries)
            if self._write_if_changed(output_dir / "sitemap.xml", sitemap_text):
                summary.sitemap_written = True
        robots_text = build_robots(site_url)
        if self._write_if_changed(output_dir / "robots.txt", robots_text):
            summary.robots_written = True

        # 13) 保存清单（仅变化时写；同数据重复扫描不改 mtime）
        new_build_id = render_build_id or current_build_id or manifest_build_id
        new_site_url = site_url or None
        manifest_dirty = (
            changed
            or manifest.get("buildId") != new_build_id
            or manifest.get("siteUrl") != new_site_url
            or manifest.get("templateVersion") != TEMPLATE_VERSION
            or not (output_dir / MANIFEST_NAME).exists()
        )
        if manifest_dirty:
            manifest["version"] = MANIFEST_VERSION
            manifest["templateVersion"] = TEMPLATE_VERSION
            manifest["buildId"] = new_build_id
            manifest["siteUrl"] = new_site_url
            manifest["generatedAt"] = scan_now.isoformat()
            manifest["pages"] = pages_map
            try:
                save_manifest(output_dir, manifest)
            except Exception as exc:
                logger.warning("[预渲染] 写出 manifest 失败: %s", redact_secrets(str(exc)))

        summary.duration_ms = int((time.monotonic() - started) * 1000)
        if (
            summary.rebuilt
            or summary.failed
            or summary.removed
            or summary.sitemap_written
            or summary.robots_written
            or stale
        ):
            logger.info(
                "[预渲染] 扫描完成（%s）：页面 %d，重建 %d，失败 %d，清理 %d，"
                "sitemap %s，robots %s，DB 批量查询 %d 次，耗时 %dms",
                ",".join(triggered_by) or "manual",
                summary.pages_total,
                summary.rebuilt,
                summary.failed,
                summary.removed,
                "写入" if summary.sitemap_written else ("跳过" if not site_url else "无变化"),
                "写入" if summary.robots_written else "无变化",
                summary.db_queries,
                summary.duration_ms,
            )
        else:
            logger.debug(
                "[预渲染] 扫描完成：无变化（页面 %d，DB 批量查询 %d 次，耗时 %dms）",
                summary.pages_total,
                summary.db_queries,
                summary.duration_ms,
            )
        return summary

    @staticmethod
    def _is_stale(
        output_dir: Path,
        spec: PageSpec,
        entry: Optional[dict[str, Any]],
        current_build_id: Optional[str],
        manifest_build_id: Optional[str],
    ) -> bool:
        if not isinstance(entry, dict):
            return True
        if entry.get("sourceVersion") != spec.source_version:
            return True
        if entry.get("templateVersion") != TEMPLATE_VERSION:
            return True
        if current_build_id is not None:
            if entry.get("buildId") != current_build_id:
                return True
        elif manifest_build_id is not None:
            if entry.get("buildId") != manifest_build_id:
                return True
        if not file_matches(output_dir, spec.file, entry):
            return True
        return False

    @staticmethod
    def _remove_file(output_dir: Path, rel: str) -> bool:
        if not is_safe_rel_path(rel):
            logger.warning("[预渲染] 忽略清单中的非法路径（不删除）: %r", rel)
            return False
        # 白名单路径不含 `..`/绝对路径/反斜杠：词法拼接必在输出目录内；不跟随符号链接
        target = output_dir / rel
        try:
            if target.is_symlink():
                target.unlink()
                return True
            if target.is_file():
                target.unlink()
                return True
        except OSError as exc:
            logger.warning("[预渲染] 清理 %s 失败: %s", rel, redact_secrets(str(exc)))
        return False

    @staticmethod
    def _write_if_changed(path: Path, text: str) -> bool:
        data = text.encode("utf-8")
        try:
            if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
                return False
        except OSError:
            pass
        try:
            atomic_write_bytes(path, data)
            return True
        except Exception as exc:
            logger.warning("[预渲染] 写入 %s 失败: %s", path.name, redact_secrets(str(exc)))
            return False

    # ── 渲染与单条隔离 ──
    def _job_payload(
        self, pages: list[PageSpec], site_config: Any, avatars: Any
    ) -> dict[str, Any]:
        return {
            "version": JOB_VERSION,
            "siteConfig": site_config if isinstance(site_config, dict) and site_config else None,
            "avatars": avatars,
            "jobs": [spec.as_job() for spec in pages],
        }

    async def _render_pages(
        self,
        pages: list[PageSpec],
        renderer: RendererClient,
        site_config: Any,
        avatars: Any,
    ) -> tuple[list[tuple[PageSpec, RenderArtifact]], list[tuple[PageSpec, str]], Optional[str]]:
        """批量渲染 + 失败隔离：可定位的单页错误剔除后重试；超时/不可定位错误降级逐页隔离"""
        succeeded: list[tuple[PageSpec, RenderArtifact]] = []
        failed: list[tuple[PageSpec, str]] = []
        pending = list(pages)
        build_id: Optional[str] = None
        rounds = 0
        while pending and rounds < MAX_BATCH_ISOLATION_ROUNDS:
            rounds += 1
            payload = self._job_payload(pending, site_config, avatars)
            try:
                output = await renderer.render(payload)
            except asyncio.CancelledError:
                raise
            except RendererError as error:
                if error.code == "TIMEOUT":
                    if len(pending) > 1:
                        ok2, failed2, build2 = await self._render_individually(
                            pending, renderer, site_config, avatars
                        )
                        succeeded.extend(ok2)
                        failed.extend(failed2)
                        build_id = build2 or build_id
                    else:
                        failed.append((pending[0], f"TIMEOUT: {error.message}"))
                        logger.warning(
                            "[预渲染] 渲染超时，跳过 %s: %s", pending[0].route, error.message
                        )
                    pending = []
                    break
                if error.code in ISOLATABLE_ERROR_CODES:
                    index = _locate_failed(pending, error)
                    if index is not None:
                        spec = pending[index]
                        failed.append((spec, f"{error.code}: {error.message}"))
                        logger.warning(
                            "[预渲染] 单页渲染失败（%s），跳过并继续其余页: %s",
                            spec.route,
                            error.message,
                        )
                        pending = pending[:index] + pending[index + 1 :]
                        continue
                    if len(pending) > 1:
                        ok2, failed2, build2 = await self._render_individually(
                            pending, renderer, site_config, avatars
                        )
                        succeeded.extend(ok2)
                        failed.extend(failed2)
                        build_id = build2 or build_id
                    else:
                        failed.append((pending[0], f"{error.code}: {error.message}"))
                        logger.warning(
                            "[预渲染] 单页渲染失败（%s）: %s", pending[0].route, error.message
                        )
                    pending = []
                    break
                for spec in pending:
                    failed.append((spec, f"{error.code}: {error.message}"))
                logger.warning(
                    "[预渲染] 渲染器失败（%s），跳过本轮剩余 %d 页: %s",
                    error.code,
                    len(pending),
                    error.message,
                )
                pending = []
                break
            except Exception as exc:
                message = redact_secrets(str(exc))[:300]
                for spec in pending:
                    failed.append((spec, f"渲染异常：{message}"))
                logger.warning("[预渲染] 渲染异常，跳过本轮剩余页: %s", message)
                pending = []
                break

            build_id = output.build_id or build_id
            ok_batch, failed_batch = _map_render_results(pending, output)
            succeeded.extend(ok_batch)
            failed.extend(failed_batch)
            pending = []

        for spec in pending:
            failed.append((spec, "多次重试后仍未渲染"))
        return succeeded, failed, build_id

    async def _render_individually(
        self,
        pages: list[PageSpec],
        renderer: RendererClient,
        site_config: Any,
        avatars: Any,
    ) -> tuple[list[tuple[PageSpec, RenderArtifact]], list[tuple[PageSpec, str]], Optional[str]]:
        """逐页隔离渲染：连续 3 页失败或遇全局错误则中止，避免对坏渲染器反复超时"""
        succeeded: list[tuple[PageSpec, RenderArtifact]] = []
        failed: list[tuple[PageSpec, str]] = []
        build_id: Optional[str] = None
        consecutive_failures = 0
        for index, spec in enumerate(pages):
            payload = self._job_payload([spec], site_config, avatars)
            try:
                output = await renderer.render(payload)
            except asyncio.CancelledError:
                raise
            except RendererError as error:
                if error.code not in ISOLATABLE_ERROR_CODES and error.code != "TIMEOUT":
                    for rest in pages[index:]:
                        failed.append((rest, f"{error.code}: {error.message}"))
                    logger.warning(
                        "[预渲染] 逐页隔离遇全局渲染错误（%s），中止剩余 %d 页: %s",
                        error.code,
                        len(pages) - index,
                        error.message,
                    )
                    break
                failed.append((spec, f"{error.code}: {error.message}"))
                logger.warning(
                    "[预渲染] 单页渲染失败（%s）: %s", spec.route, error.message
                )
                consecutive_failures += 1
                if consecutive_failures >= MAX_CONSECUTIVE_INDIVIDUAL_FAILURES:
                    for rest in pages[index + 1 :]:
                        failed.append((rest, "连续多页渲染失败，中止逐页隔离"))
                    logger.warning(
                        "[预渲染] 连续 %d 页渲染失败，中止逐页隔离", consecutive_failures
                    )
                    break
                continue
            except Exception as exc:
                message = redact_secrets(str(exc))[:300]
                failed.append((spec, f"渲染异常：{message}"))
                consecutive_failures += 1
                if consecutive_failures >= MAX_CONSECUTIVE_INDIVIDUAL_FAILURES:
                    for rest in pages[index + 1 :]:
                        failed.append((rest, "连续多页渲染失败，中止逐页隔离"))
                    break
                continue
            consecutive_failures = 0
            build_id = output.build_id or build_id
            ok_batch, failed_batch = _map_render_results([spec], output)
            succeeded.extend(ok_batch)
            failed.extend(failed_batch)
        return succeeded, failed, build_id


# 全局单例（lifespan 启停触发后台；路由装饰器经 trigger 模块调用 mark_dirty）
prerender_service = PrerenderService()
