"""
sitemap.xml / robots.txt 生成与 seo.siteUrl 规范化（独立 SEO 预渲染模块）

口径：
- `seo.siteUrl` 有值且为合法 http(s) 绝对地址（无空白/查询串/片段/双斜杠路径）时，
  sitemap `<loc>` 与 canonical 同源：`<siteUrl 去尾斜杠> + route`（首页为 `siteUrl + "/"`）
- `seo.siteUrl` 为空或非法：不生成/不写 sitemap（旧文件保留、不删），robots 省略 `Sitemap:` 行；
  不输出任何假/占位 URL，并记日志
- sitemap：全部已发布文章（article URL + lastmod=updated_at）、有已发布文章的作者页、静态公开页
  （`/`、`/posts`、`/about`、`/links`）；不含草稿/私有/查询参数 URL
- robots：`Sitemap:` 绝对行 + Disallow（`/api/`、`/profile`、`/admin/`、`/tasks`、`/write`、`/search`、
  `/__prerender/`）；不误伤公开页
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

HOME_ROUTE = "/"
XML_ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;"}

# `/search` 按架构 §76.3 口径：站内搜索结果页不预渲染、不被索引 → robots 显式 Disallow
ROBOTS_DISALLOW = (
    "/api/",
    "/profile",
    "/admin/",
    "/tasks",
    "/write",
    "/search",
    "/__prerender/",
)


def extract_seo_settings(config: Any) -> tuple[bool, str]:
    """从站点配置读取 SEO 开关与站点地址原文（缺失/类型错按关闭 + 空地址处理）"""
    if not isinstance(config, dict):
        return False, ""
    seo = config.get("seo")
    if not isinstance(seo, dict):
        return False, ""
    enabled = seo.get("enabled") is True
    raw_site_url = seo.get("siteUrl")
    site_url = raw_site_url.strip() if isinstance(raw_site_url, str) else ""
    return enabled, site_url


def normalize_site_url(raw: Any) -> str:
    """规范化 seo.siteUrl：仅接受 http(s) 绝对地址；非法返回空串（不输出假 URL）"""
    if not isinstance(raw, str):
        return ""
    value = raw.strip()
    if not value:
        return ""
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    if not parts.netloc or not parts.hostname:
        return ""
    if parts.query or parts.fragment or "@" in parts.netloc:
        return ""
    # 先去掉结尾斜杠（与前端 validSiteBase 同口径），再去掉 scheme 检查剩余部分是否含 `//`
    stripped = value.rstrip("/")
    rest = stripped.split("://", 1)[1] if "://" in stripped else ""
    if "//" in rest:
        return ""
    path = parts.path or ""
    segments = [segment for segment in path.split("/") if segment]
    if any(segment in (".", "..") for segment in segments):
        return ""
    return stripped


def page_url(site_url: str, route: str) -> str:
    """拼接绝对页面 URL（site_url 已规范化：无尾斜杠；route 以 `/` 开头）"""
    path = route if route.startswith("/") else f"/{route}"
    if path == "/":
        return f"{site_url}/"
    return f"{site_url}{path}"


def xml_escape(value: str) -> str:
    return "".join(XML_ENTITIES.get(ch, ch) for ch in str(value))


def build_sitemap(site_url: str, entries: Iterable[Any]) -> str:
    """由 sitemap 条目（含 route / lastmod）生成 sitemap.xml 文本；同数据同输出"""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for entry in entries:
        route = entry["route"] if isinstance(entry, dict) else entry.route
        lastmod = entry.get("lastmod") if isinstance(entry, dict) else getattr(entry, "lastmod", None)
        lines.append("  <url>")
        lines.append(f"    <loc>{xml_escape(page_url(site_url, route))}</loc>")
        if lastmod:
            lines.append(f"    <lastmod>{xml_escape(str(lastmod))}</lastmod>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


def build_robots(site_url: str) -> str:
    """生成 robots.txt；siteUrl 为空/非法时省略 Sitemap 行（由调用方记录日志）"""
    lines = ["User-agent: *", "Allow: /"]
    lines.extend(f"Disallow: {path}" for path in ROBOTS_DISALLOW)
    if site_url:
        lines.append(f"Sitemap: {page_url(site_url, '/sitemap.xml')}")
    return "\n".join(lines) + "\n"


def sitemap_entries_for(
    static_routes: Iterable[str],
    post_entries: Iterable[tuple[str, Optional[str]]],
    user_routes: Iterable[str],
) -> list[dict[str, Optional[str]]]:
    """按固定顺序组装 sitemap 条目：静态页 → 文章（含 lastmod）→ 作者页"""
    entries: list[dict[str, Optional[str]]] = [{"route": route, "lastmod": None} for route in static_routes]
    for route, lastmod in post_entries:
        entries.append({"route": route, "lastmod": lastmod})
    for route in user_routes:
        entries.append({"route": route, "lastmod": None})
    return entries
