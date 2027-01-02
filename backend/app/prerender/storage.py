"""
预渲染产物存储：原子写、manifest 读写、目录内路径校验与残留清理

- 所有写文件都走「同目录临时文件 + os.replace」原子替换，失败/中断不留半截目标文件
- manifest（`<输出目录>/manifest.json`）记录每页的路径、类型、源数据版本/updated_at、
  构建/模板版本、生成时间与内容 hash，用于过期判断与清理
- 清单里的路径一律经白名单校验并解析到输出目录之内；越界路径只忽略、绝不删除目录外文件
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

from .routes import is_safe_rel_path

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
TEMPLATE_VERSION = 1
TEMP_PREFIX = ".prerender-tmp-"
MAX_TEXT_BYTES = 512


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def resolve_under(root: Path, rel: object) -> Optional[Path]:
    """把白名单相对路径解析到 root 之内；非法或越界返回 None"""
    if not is_safe_rel_path(rel):
        return None
    try:
        root_resolved = root.resolve()
        target = (root_resolved / str(rel)).resolve()
    except (OSError, RuntimeError):
        return None
    try:
        if target == root_resolved or not target.is_relative_to(root_resolved):
            return None
    except ValueError:
        return None
    return target


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """原子写：同目录临时文件 → flush/fsync → 0644 → os.replace 覆盖目标"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def empty_manifest() -> dict[str, Any]:
    return {
        "version": MANIFEST_VERSION,
        "templateVersion": TEMPLATE_VERSION,
        "buildId": None,
        "siteUrl": None,
        "generatedAt": None,
        "pages": {},
    }


def load_manifest(output_dir: Path) -> dict[str, Any]:
    """读取清单；缺失/损坏时按空清单处理（随后全量重建并清理孤儿文件）"""
    path = output_dir / MANIFEST_NAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty_manifest()
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("[预渲染] 读取 manifest 失败，按空清单处理: %s", exc.__class__.__name__)
        return empty_manifest()
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("[预渲染] manifest 不是合法 JSON，按空清单处理（全部页面将重建）")
        return empty_manifest()
    if not isinstance(data, dict):
        logger.warning("[预渲染] manifest 顶层不是对象，按空清单处理")
        return empty_manifest()

    pages = data.get("pages")
    clean_pages: dict[str, dict[str, Any]] = {}
    if isinstance(pages, dict):
        for rel, entry in pages.items():
            if not isinstance(rel, str) or not is_safe_rel_path(rel):
                logger.warning("[预渲染] manifest 含非法页面路径，已忽略: %r", rel)
                continue
            if isinstance(entry, dict):
                clean_pages[rel] = dict(entry)

    def _opt_str(key: str) -> Optional[str]:
        value = data.get(key)
        return value if isinstance(value, str) else None

    template_version = data.get("templateVersion")
    return {
        "version": data.get("version") if isinstance(data.get("version"), int) else MANIFEST_VERSION,
        "templateVersion": template_version if isinstance(template_version, int) else None,
        "buildId": _opt_str("buildId"),
        "siteUrl": _opt_str("siteUrl"),
        "generatedAt": _opt_str("generatedAt"),
        "pages": clean_pages,
    }


def save_manifest(output_dir: Path, manifest: dict[str, Any]) -> None:
    pages = manifest.get("pages") if isinstance(manifest.get("pages"), dict) else {}
    ordered_pages = {key: pages[key] for key in sorted(pages)}
    payload = {
        "version": MANIFEST_VERSION,
        "templateVersion": TEMPLATE_VERSION,
        "buildId": manifest.get("buildId"),
        "siteUrl": manifest.get("siteUrl"),
        "generatedAt": manifest.get("generatedAt"),
        "pages": ordered_pages,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(output_dir / MANIFEST_NAME, text)


def file_matches(output_dir: Path, rel: str, entry: dict[str, Any]) -> bool:
    """目标文件存在、是普通文件（非符号链接）、大小与 hash 都与清单一致"""
    target = resolve_under(output_dir, rel)
    if target is None:
        return False
    try:
        lexical = output_dir / rel
        if lexical.is_symlink() or target.is_symlink() or not target.is_file():
            return False
        data = target.read_bytes()
    except OSError:
        return False
    expected_bytes = entry.get("bytes")
    if isinstance(expected_bytes, int) and expected_bytes != len(data):
        return False
    expected_hash = entry.get("hash")
    if not isinstance(expected_hash, str):
        return False
    return sha256_bytes(data) == expected_hash


def cleanup_temp_files(output_dir: Path) -> None:
    """清理上次异常中断残留的临时文件（只在持有扫描锁时调用）"""
    candidates: list[Path] = []
    try:
        candidates.extend(output_dir.glob(f"{TEMP_PREFIX}*"))
        for sub in ("post", "user"):
            sub_dir = output_dir / sub
            if sub_dir.is_dir() and not sub_dir.is_symlink():
                candidates.extend(sub_dir.glob(f"{TEMP_PREFIX}*"))
    except OSError:
        return
    for path in candidates:
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError:
            pass


def list_orphan_html(output_dir: Path, desired_files: set[str]) -> list[str]:
    """列出 post/ 与 user/ 下不属于期望集合的 `.html` 文件（直接子项；含符号链接，删除只摘链）"""
    orphans: list[str] = []
    for sub in ("post", "user"):
        sub_dir = output_dir / sub
        try:
            if not sub_dir.is_dir() or sub_dir.is_symlink():
                continue
            children = list(sub_dir.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_symlink() and not child.is_file():
                    continue
            except OSError:
                continue
            if not child.name.endswith(".html"):
                continue
            rel = f"{sub}/{child.name}"
            if rel not in desired_files and is_safe_rel_path(rel):
                orphans.append(rel)
    return sorted(orphans)
