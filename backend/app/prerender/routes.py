"""
预渲染路由白名单与安全路径映射（独立 SEO 预渲染模块）

口径：
- 只预渲染 6 类公开页：`/`、`/posts`、`/post/:key`、`/user/:username`、`/about`、`/links`
  （`/profile`、`/admin/*`、`/tasks`、`/write`、`/search` 与带查询串的页面一律不生成）
- route 一律是 percent-encoded pathname（与渲染 CLI 归一化后的 payload.route / canonical 一致）
- 输出文件布局与渲染 CLI 的 `file` 约定一致（decoded 路径）：
  `index.html`、`posts.html`、`about.html`、`links.html`、`post/<key>.html`、`user/<username>.html`
- 来自数据库的 slug / username 必须经 `is_safe_segment` 校验：拒绝路径分隔符、`.` / `..`、
  前导点、空白/控制字符（对齐 Phase 2 CLI 收紧后的路由白名单：解码后的空白/控制字符会被
  CLI 以 `INVALID_ROUTE` 拒绝）、`%`（避免二次解码歧义）与超长目录项（中文 slug 按 UTF-8 字节计）
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote

PAGE_HOME = "home"
PAGE_POSTS = "posts"
PAGE_POST = "post"
PAGE_USER = "user"
PAGE_ABOUT = "about"
PAGE_LINKS = "links"

PAGE_TYPES = (PAGE_HOME, PAGE_POSTS, PAGE_POST, PAGE_USER, PAGE_ABOUT, PAGE_LINKS)

# 文件名以 UTF-8 字节计：留出 `.html` 与临时文件前缀余量，避免 ENAMETOOLONG
MAX_FILENAME_BYTES = 240

STATIC_ROUTES: dict[str, tuple[str, str]] = {
    PAGE_HOME: ("/", "index.html"),
    PAGE_POSTS: ("/posts", "posts.html"),
    PAGE_ABOUT: ("/about", "about.html"),
    PAGE_LINKS: ("/links", "links.html"),
}
STATIC_PAGE_ORDER = (PAGE_HOME, PAGE_POSTS, PAGE_ABOUT, PAGE_LINKS)
STATIC_FILES = frozenset(rel for _, rel in STATIC_ROUTES.values())


def is_safe_segment(value: object) -> bool:
    """校验 URL 路径段 / 文件名段（允许中文；拒绝穿越/分隔符/空白/控制字符/前导点/`%`/超长）"""
    if not isinstance(value, str) or value == "":
        return False
    if value in (".", "..") or value.startswith("."):
        return False
    for ch in value:
        code = ord(ch)
        if (
            ch in ("/", "\\", "%")
            or ch.isspace()
            or ch == "\ufeff"
            or code < 0x20
            or code == 0x7F
        ):
            return False
    if len((value + ".html").encode("utf-8")) > MAX_FILENAME_BYTES:
        return False
    return True


def encode_segment(value: str) -> str:
    """URL 路径段 percent-encoding（中文/空格/引号/`;`/`$()`/`|` 等全部编码，不留注入面）"""
    return quote(value, safe="")


def post_route(key: str) -> str:
    return f"/post/{encode_segment(key)}"


def user_route(username: str) -> str:
    return f"/user/{encode_segment(username)}"


def post_file(key: object) -> Optional[str]:
    if not is_safe_segment(key):
        return None
    return f"post/{key}.html"  # type: ignore[arg-type]


def user_file(username: object) -> Optional[str]:
    if not is_safe_segment(username):
        return None
    return f"user/{username}.html"  # type: ignore[arg-type]


def is_safe_rel_path(rel: object) -> bool:
    """校验输出目录内的相对路径属于白名单布局（不含 `..`、反斜杠、绝对路径、其他目录）"""
    if not isinstance(rel, str) or not rel or len(rel) > 512:
        return False
    if any(ch in rel for ch in ("\\", "\x00")):
        return False
    if rel.startswith("/") or "//" in rel:
        return False
    parts = rel.split("/")
    if len(parts) == 1:
        return rel in STATIC_FILES
    if len(parts) == 2:
        directory, name = parts
        if directory not in (PAGE_POST, PAGE_USER):
            return False
        if not name.endswith(".html"):
            return False
        return is_safe_segment(name[:-5])
    return False
