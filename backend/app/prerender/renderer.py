"""
SSR 渲染 CLI 调用层（独立 SEO 预渲染模块）

冻结契约（Phase 2 渲染器 v1，见 `tmp_docs/seo-ssr-report.md` / `icespark/ssr/cli.mjs --help`）：
- 命令：`<PRERENDER_RENDERER_COMMAND 解析出的 argv> --job <job.json> [--dist <dir>] [--ssr <entry>]`
- 输入 job JSON：`{version: 1, siteConfig, avatars, jobs: [{route, data}]}`
- 输出 stdout 单行 JSON：`{version: 1, ok: true, buildId, results: [{route, page, ..., html, hash, bytes}]}`
- 退出码：0 成功；1 输入/校验错误；2 构建/渲染错误；stderr 单行 JSON 错误对象
- 后端只负责调用与解析；预渲染文件由后端按白名单路径原子写入（渲染器不写预渲染目录）

安全与容错：
- 用 `asyncio.create_subprocess_exec(*argv)`（参数数组，不经 shell）；子进程输出/超时由后端控制
- 超时 / 取消时杀整个进程组（`start_new_session=True` + `killpg`）并回收，避免僵尸/残留
- 错误信息经 `redact_secrets` 脱敏并截断；作业文件写系统临时目录、用完即删（不落输出目录）
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import get_settings
from ..logging_config import redact_secrets

logger = logging.getLogger(__name__)

JOB_VERSION = 1
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 600
BACKEND_DIR = Path(__file__).resolve().parents[2]

_SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
_MODULE_RE = re.compile(r"""\btype\s*=\s*["']module["']""", re.IGNORECASE)
_SRC_RE = re.compile(r"""\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_STYLESHEET_RE = re.compile(r"""<link\b[^>]*\brel\s*=\s*["']stylesheet["']""", re.IGNORECASE)


def extract_build_id(html: str) -> Optional[str]:
    """从 dist/index.html 提取入口 module script 的 src 作为构建号（与 CLI buildId 同源）"""
    if not isinstance(html, str) or not html:
        return None
    for tag in _SCRIPT_TAG_RE.findall(html):
        if not _MODULE_RE.search(tag):
            continue
        match = _SRC_RE.search(tag)
        if match:
            return match.group(1)
    return None


@dataclass
class RendererOutput:
    """一次 CLI 调用成功后的解析结果（原始 result 列表由服务层校验/映射）"""

    build_id: Optional[str]
    results: list[dict[str, Any]] = field(default_factory=list)


class RendererError(Exception):
    """渲染器调用失败（进程/协议/超时级；单页数据错误由 code/job_index/route 标识）"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: Optional[int] = None,
        job_index: Optional[int] = None,
        route: Optional[str] = None,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.job_index = job_index
        self.route = route
        self.timed_out = timed_out


class RendererClient:
    """按 Settings 调用 SSR 渲染 CLI（每次调用现读配置，改配置无需重启）"""

    def __init__(self, settings_getter: Optional[Callable[[], Any]] = None, backend_dir: Optional[Path] = None) -> None:
        self._settings_getter = settings_getter or get_settings
        self._backend_dir = Path(backend_dir) if backend_dir is not None else BACKEND_DIR

    def _settings(self) -> Any:
        return self._settings_getter()

    def command_argv(self) -> Optional[list[str]]:
        """把 PRERENDER_RENDERER_COMMAND 解析为 argv 前缀；空/非法返回 None（表示未配置）"""
        raw = getattr(self._settings(), "PRERENDER_RENDERER_COMMAND", "") or ""
        raw = str(raw).strip()
        if not raw:
            return None
        try:
            argv = shlex.split(raw)
        except ValueError as exc:
            logger.warning("[预渲染] PRERENDER_RENDERER_COMMAND 解析失败: %s", redact_secrets(str(exc)))
            return None
        return argv or None

    def _resolve_path(self, value: str) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self._backend_dir / path
        return path

    def _script_path(self) -> Optional[Path]:
        argv = self.command_argv()
        if not argv or len(argv) < 2:
            return None
        for token in argv[1:]:
            if token.startswith("-"):
                continue
            if token.endswith((".mjs", ".js", ".cjs")):
                return self._resolve_path(token)
        return None

    def dist_dir(self) -> Optional[Path]:
        """客户端构建目录：优先显式配置；否则按 CLI 约定取 `<cli.mjs 所在目录>/../dist`"""
        override = str(getattr(self._settings(), "PRERENDER_RENDERER_DIST_DIR", "") or "").strip()
        if override:
            candidate = self._resolve_path(override)
            # 允许指到含 index.html 的构建目录（如 icespark/dist），或站点根目录（其下有 dist/index.html）。
            # 站点源码根（根有源 index.html）与部署根（仅含 dist/）都优先取 <root>/dist；
            # 真正的构建目录本身不会再含 dist/index.html，因此不会误判。
            if (candidate / "dist" / "index.html").is_file():
                return candidate / "dist"
            return candidate
        script = self._script_path()
        if script is None:
            return None
        return script.parent.parent / "dist"

    def detect_build_id(self) -> Optional[str]:
        """从构建目录 index.html 读取当前构建号；读不到/非构建产物返回 None（由 CLI 返回的 buildId 兜底）"""
        dist = self.dist_dir()
        if dist is None:
            return None
        try:
            html = (dist / "index.html").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        # 与 CLI 的 extractAssets 同口径：构建产物须同时含 stylesheet 与入口 module script；
        # 源码 index.html（入口 /src/main.ts、无 stylesheet）不算构建号
        if not _STYLESHEET_RE.search(html):
            return None
        return extract_build_id(html)

    def timeout_seconds(self) -> int:
        try:
            value = int(getattr(self._settings(), "PRERENDER_TIMEOUT_SECONDS", 60))
        except (TypeError, ValueError):
            value = 60
        return max(MIN_TIMEOUT_SECONDS, min(value, MAX_TIMEOUT_SECONDS))

    async def render(self, job_payload: dict[str, Any]) -> RendererOutput:
        """调用渲染 CLI 一次（批量 job），返回解析后的结果；失败抛 RendererError"""
        argv = self.command_argv()
        if not argv:
            raise RendererError("RENDERER_UNCONFIGURED", "未配置渲染 CLI（PRERENDER_RENDERER_COMMAND 为空或非法）")
        settings = self._settings()
        full_argv = list(argv)
        workdir = Path(tempfile.mkdtemp(prefix="synthspark-prerender-"))
        try:
            job_path = workdir / "job.json"
            job_path.write_text(json.dumps(job_payload, ensure_ascii=False), encoding="utf-8")
            full_argv.extend(["--job", str(job_path)])
            dist_override = str(getattr(settings, "PRERENDER_RENDERER_DIST_DIR", "") or "").strip()
            if dist_override:
                # 与 detect_build_id 共用同一解析结果（站点根目录 → <root>/dist），避免 --dist 指到根目录
                resolved_dist = self.dist_dir()
                if resolved_dist is not None:
                    full_argv.extend(["--dist", str(resolved_dist)])
            ssr_override = str(getattr(settings, "PRERENDER_RENDERER_SSR_ENTRY", "") or "").strip()
            if ssr_override:
                full_argv.extend(["--ssr", str(self._resolve_path(ssr_override))])
            return await self._run(full_argv, self.timeout_seconds())
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    async def _run(self, argv: list[str], timeout: int) -> RendererOutput:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(self._backend_dir),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            raise RendererError("COMMAND_FAILED", f"无法启动渲染器：{redact_secrets(str(exc))}") from exc
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await self._terminate(proc)
            logger.warning("[预渲染] 渲染器执行超时（%ds），已终止子进程", timeout)
            raise RendererError("TIMEOUT", f"渲染器超时（{timeout}s），已终止子进程", timed_out=True)
        except asyncio.CancelledError:
            await self._terminate(proc)
            raise
        if proc.returncode != 0:
            raise self._error_from_stderr(proc.returncode, stderr)
        return self._parse_stdout(stdout)

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        """杀掉子进程所在进程组并回收（防僵尸/残留）"""
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except (asyncio.TimeoutError, ProcessLookupError, OSError):
            pass
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass

    @staticmethod
    def _error_from_stderr(returncode: int, stderr: bytes) -> RendererError:
        text = (stderr or b"").decode("utf-8", "replace").strip()
        code = "RENDERER_EXIT"
        message = ""
        job_index: Optional[int] = None
        route: Optional[str] = None
        if text:
            last_line = text.splitlines()[-1].strip()
            try:
                parsed = json.loads(last_line)
            except (ValueError, TypeError):
                parsed = None
            error = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(error, dict):
                if isinstance(error.get("code"), str) and error["code"]:
                    code = error["code"]
                if isinstance(error.get("message"), str):
                    message = error["message"]
                if isinstance(error.get("jobIndex"), int):
                    job_index = error["jobIndex"]
                if isinstance(error.get("route"), str):
                    route = error["route"]
            else:
                # 非 JSON 错误（如包装脚本/Node 自身异常）：保留 stderr 尾部便于定位，仍脱敏+截断
                message = text[-500:]
        if not message:
            message = text[-500:] if text else f"渲染器退出码 {returncode}"
        message = redact_secrets(message)[:800]
        return RendererError(code, message, exit_code=returncode, job_index=job_index, route=route)

    @staticmethod
    def _parse_stdout(stdout: bytes) -> RendererOutput:
        text = (stdout or b"").decode("utf-8", "replace").strip()
        if not text:
            raise RendererError("INVALID_OUTPUT", "渲染器未输出结果（stdout 为空）")
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise RendererError("INVALID_OUTPUT", f"渲染器输出不是合法 JSON：{redact_secrets(str(exc))}") from exc
        if not isinstance(parsed, dict):
            raise RendererError("INVALID_OUTPUT", "渲染器输出顶层不是对象")
        if parsed.get("ok") is False:
            error = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
            code = error.get("code") if isinstance(error.get("code"), str) else "RENDERER_ERROR"
            message = error.get("message") if isinstance(error.get("message"), str) else "渲染器返回失败"
            raise RendererError(
                code,
                redact_secrets(message)[:800],
                job_index=error.get("jobIndex") if isinstance(error.get("jobIndex"), int) else None,
                route=error.get("route") if isinstance(error.get("route"), str) else None,
            )
        results = parsed.get("results")
        if not isinstance(results, list):
            raise RendererError("INVALID_OUTPUT", "渲染器输出缺少 results 数组")
        build_id = parsed.get("buildId")
        return RendererOutput(
            build_id=build_id if isinstance(build_id, str) and build_id.strip() else None,
            results=[item for item in results if isinstance(item, dict)],
        )
