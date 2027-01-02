"""
公开页预渲染数据装配（独立 SEO 预渲染模块）

- 全部业务库数据经 `db_manager.db`（BaseAdapter）批量获取：一次扫描固定条数查询
  （文章 1 + 评论 1 + 用户 1 + 文章分组 1 + 标签关联 1 + 点赞 1 + 标签 1 + 分组 1 +
  分组计数 1 + 外链 1 + 统计 1，最多 11 次；与文章/页数无关），不逐页/逐篇查库
- 公开字段口径与前端公开 API 对齐（PostListItem / Post / Comment / User / Group / Tag /
  ExternalLink / Stats）；不携带 email / is_superuser / 口令 / 令牌等敏感字段
- 每页生成 `sourceVersion`：对影响渲染的稳定内容字段做规范化哈希（排除 view_count /
  like_count / 评论预览 / 点赞初态 / stats.total_views 等易变计数），用于逐页增量重建
- 页面集合：`/`、`/posts`（固定 6 条）、`/post/:key`（全部已发布文章）、
  `/user/:username`（启用中且有已发布文章的作者，列出全部已发布文章）、`/about`、`/links`
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from ..errors import DatabaseUnavailableError
from .routes import (
    PAGE_ABOUT,
    PAGE_HOME,
    PAGE_LINKS,
    PAGE_POST,
    PAGE_POSTS,
    PAGE_USER,
    STATIC_PAGE_ORDER,
    STATIC_ROUTES,
    post_file,
    post_route,
    user_file,
    user_route,
)
from .storage import TEMPLATE_VERSION

logger = logging.getLogger(__name__)

HOME_POST_LIMIT = 3
POSTS_PAGE_LIMIT = 6
COMMENT_PAGE_SIZE = 20
COMMENT_MAX_DEPTH = 3
TAG_LIST_LIMIT = 100
GROUP_LIST_LIMIT = 100
LINK_LIST_LIMIT = 100

ANONYMOUS_DEFAULT_NAME = "匿名用户"
UNKNOWN_AUTHOR_NAME = "未知用户"
UNKNOWN_AUTHOR_USERNAME = "unknown"

USER_QUERY_COLUMNS = [
    "id",
    "username",
    "display_name",
    "bio",
    "avatar_url",
    "user_type",
    "is_active",
    "created_at",
    "updated_at",
    "agent_model",
    "agent_provider",
    "agent_config",
]


@dataclass
class PageSpec:
    """一个待预渲染页面：路由、白名单文件路径、job 数据、源版本与更新时间"""

    page: str
    route: str
    file: str
    data: dict[str, Any]
    source_version: str
    source_updated_at: Optional[str] = None

    def as_job(self) -> dict[str, Any]:
        return {"route": self.route, "data": self.data}


@dataclass
class SitemapEntry:
    route: str
    lastmod: Optional[str] = None


@dataclass
class DesiredState:
    pages: list[PageSpec] = field(default_factory=list)
    sitemap_entries: list[SitemapEntry] = field(default_factory=list)
    db_queries: int = 0


def _iso(value: Any) -> Optional[str]:
    """时间统一序列化为 aware UTC ISO 字符串（PG / SQLite 同口径）"""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    return str(value)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _strip_volatile(item: dict[str, Any]) -> dict[str, Any]:
    """源版本对比时剔除易变计数字段（不在内容变化语义内）"""
    return {key: value for key, value in item.items() if key not in ("view_count", "like_count")}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _source_version(
    page: str,
    route: str,
    stable_data: Any,
    site_config: Any,
    avatars: Any,
) -> str:
    payload = {
        "templateVersion": TEMPLATE_VERSION,
        "page": page,
        "route": route,
        "data": stable_data,
        "site": site_config if isinstance(site_config, dict) else None,
        "avatars": avatars if isinstance(avatars, dict) else None,
    }
    digest = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _author_fields(user: Optional[dict[str, Any]]) -> tuple[str, str, str, Optional[str]]:
    """文章作者展示字段（作者缺失时与公开列表 API 同样回退；不返回敏感字段）"""
    if not isinstance(user, dict):
        return UNKNOWN_AUTHOR_NAME, UNKNOWN_AUTHOR_USERNAME, "user", None
    display_name = user.get("display_name") or user.get("username") or UNKNOWN_AUTHOR_NAME
    username = user.get("username") or UNKNOWN_AUTHOR_USERNAME
    user_type = user.get("user_type") or "user"
    return str(display_name), str(username), str(user_type), user.get("avatar_url")


def _tag_names(tags_map: dict[str, list[dict[str, Any]]], post_id: str) -> list[str]:
    """文章标签名（按标签 id 排序：跨 PG/SQLite 的关联表行序不确定，统一成确定性顺序）"""
    tags = tags_map.get(post_id, [])
    return [str(tag["name"]) for tag in sorted(tags, key=lambda tag: str(tag.get("id", ""))) if isinstance(tag, dict)]


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    """用户页公开资料（对齐公开 API 字段，剥离 email / is_active / is_superuser / 口令 / 令牌）"""
    return {
        "id": str(user["id"]),
        "username": user["username"],
        "display_name": user.get("display_name"),
        "bio": user.get("bio"),
        "avatar_url": user.get("avatar_url"),
        "user_type": user.get("user_type") or "user",
        "created_at": _iso(user.get("created_at")),
        "updated_at": _iso(user.get("updated_at")),
        "agent_model": user.get("agent_model"),
        "agent_provider": user.get("agent_provider"),
        "agent_config": user.get("agent_config"),
    }


def _build_list_item(
    post: dict[str, Any],
    users: dict[str, dict[str, Any]],
    tags_map: dict[str, list[dict[str, Any]]],
    like_counts: dict[str, int],
    post_groups: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    post_id = str(post["id"])
    post_group_id = post.get("group_id")
    group_id: Optional[str] = str(post_group_id) if post_group_id else None
    group_name: Optional[str] = None
    if group_id:
        group = post_groups.get(group_id)
        group_name = group.get("name") if isinstance(group, dict) else None
    author_name, author_username, author_type, author_avatar = _author_fields(
        users.get(str(post.get("author_id"))) if post.get("author_id") else None
    )
    return {
        "id": post_id,
        "title": post["title"],
        "slug": post.get("slug"),
        "introduction": post.get("introduction"),
        "cover_image": post.get("cover_image"),
        "author_name": author_name,
        "author_username": author_username,
        "author_avatar": author_avatar,
        "author_type": author_type,
        "tags": _tag_names(tags_map, post_id),
        "group_id": group_id,
        "group_name": group_name,
        "view_count": _to_int(post.get("view_count")),
        "like_count": _to_int(like_counts.get(post_id)),
        "created_at": _iso(post.get("created_at")),
        "status": post.get("status") or "published",
    }


def _build_post_detail(
    post: dict[str, Any],
    users: dict[str, dict[str, Any]],
    tags_map: dict[str, list[dict[str, Any]]],
    like_counts: dict[str, int],
    post_groups: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    post_id = str(post["id"])
    post_group_id = post.get("group_id")
    group_id: Optional[str] = str(post_group_id) if post_group_id else None
    group_name: Optional[str] = None
    if group_id:
        group = post_groups.get(group_id)
        group_name = group.get("name") if isinstance(group, dict) else None
    author_name, author_username, author_type, author_avatar = _author_fields(
        users.get(str(post.get("author_id"))) if post.get("author_id") else None
    )
    return {
        "id": post_id,
        "title": post["title"],
        "content": post.get("content") or "",
        "introduction": post.get("introduction"),
        "cover_image": post.get("cover_image"),
        "status": post.get("status") or "published",
        "slug": post.get("slug"),
        "author_id": str(post.get("author_id")) if post.get("author_id") else None,
        "author_name": author_name,
        "author_username": author_username,
        "author_avatar": author_avatar,
        "author_type": author_type,
        "tags": _tag_names(tags_map, post_id),
        "group_id": group_id,
        "group_name": group_name,
        "view_count": _to_int(post.get("view_count")),
        "like_count": _to_int(like_counts.get(post_id)),
        "created_at": _iso(post.get("created_at")),
        "updated_at": _iso(post.get("updated_at")),
        "published_at": _iso(post.get("published_at")),
    }


def _comment_author_info(row: dict[str, Any], users: dict[str, dict[str, Any]]) -> Optional[dict[str, Any]]:
    """评论作者信息（匿名评论以 author_name 构造；注册作者缺失则跳过该评论，与公开评论树一致）"""
    author_id = row.get("author_id")
    if not author_id:
        return {
            "id": "anonymous",
            "username": row.get("author_name") or ANONYMOUS_DEFAULT_NAME,
            "display_name": None,
            "avatar_url": None,
        }
    user = users.get(str(author_id))
    if not isinstance(user, dict):
        return None
    return {
        "id": str(user["id"]),
        "username": user["username"],
        "display_name": user.get("display_name"),
        "avatar_url": user.get("avatar_url"),
    }


def _comment_sort_key(row: dict[str, Any]) -> tuple[str, str]:
    return (_iso(row.get("created_at")) or "", str(row.get("id", "")))


def _build_comment_preview(
    rows: list[dict[str, Any]],
    users: dict[str, dict[str, Any]],
    page_size: int = COMMENT_PAGE_SIZE,
    max_depth: int = COMMENT_MAX_DEPTH,
) -> tuple[list[dict[str, Any]], int]:
    """
    构建文章评论第一页（顶层前 20 条 + 各自嵌套回复，最多 3 层）

    与公开评论接口同口径：只含未删除评论；`total` 为未删除顶层评论总数；
    `reply_count` 为直接回复数、`total_reply_count` 为全部后代数（含被层数上限折叠的）。
    """
    children: dict[Optional[str], list[dict[str, Any]]] = {}
    for row in rows:
        parent_id = row.get("parent_id")
        parent_key = str(parent_id) if parent_id else None
        children.setdefault(parent_key, []).append(row)
    for items in children.values():
        items.sort(key=_comment_sort_key)

    tops = children.get(None, [])
    total = len(tops)
    page_tops = tops[:page_size]
    total_cache: dict[str, int] = {}

    def count_total(comment_id: str, visiting: Optional[set[str]] = None) -> int:
        cached = total_cache.get(comment_id)
        if cached is not None:
            return cached
        if visiting is None:
            visiting = set()
        if comment_id in visiting:
            return 0
        visiting.add(comment_id)
        count = 0
        for child in children.get(comment_id, []):
            child_id = str(child["id"])
            count += 1 + count_total(child_id, visiting)
        visiting.discard(comment_id)
        total_cache[comment_id] = count
        return count

    def build_level(items: list[dict[str, Any]], depth: int) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for row in items:
            author = _comment_author_info(row, users)
            if author is None:
                continue
            comment_id = str(row["id"])
            direct = children.get(comment_id, [])
            replies = build_level(direct, depth + 1) if depth < max_depth - 1 else []
            result.append(
                {
                    "id": comment_id,
                    "post_id": str(row.get("post_id")),
                    "author": author,
                    "content": row.get("content") or "",
                    "parent_id": str(row["parent_id"]) if row.get("parent_id") else None,
                    "replies": replies,
                    "reply_count": len(direct),
                    "total_reply_count": count_total(comment_id),
                    "is_deleted": bool(row.get("is_deleted", False)),
                    "created_at": _iso(row.get("created_at")),
                    "updated_at": _iso(row.get("updated_at")),
                }
            )
        return result

    return build_level(page_tops, 0), total


def _serialize_tag(tag: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(tag["id"]),
        "name": tag["name"],
        "description": tag.get("description"),
        "color": tag.get("color"),
        "post_count": _to_int(tag.get("post_count")),
        "created_at": _iso(tag.get("created_at")),
    }


def _serialize_group(group: dict[str, Any], counts: dict[str, int]) -> dict[str, Any]:
    group_id = str(group["id"])
    return {
        "id": group_id,
        "name": group["name"],
        "description": group.get("description"),
        "icon": group.get("icon"),
        "sort_order": _to_int(group.get("sort_order")),
        "post_count": _to_int(counts.get(group_id, 0)),
        "created_at": _iso(group.get("created_at")),
        "updated_at": _iso(group.get("updated_at")),
    }


def _serialize_link(link: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(link["id"]),
        "name": link["name"],
        "url": link["url"],
        "cover_image": link.get("cover_image"),
        "sort_order": _to_int(link.get("sort_order")),
        "created_at": _iso(link.get("created_at")),
        "updated_at": _iso(link.get("updated_at")),
    }


def _static_spec(
    page: str,
    data: dict[str, Any],
    stable_data: Any,
    site_config: dict[str, Any],
    avatars: dict[str, Any],
) -> PageSpec:
    route, rel = STATIC_ROUTES[page]
    return PageSpec(
        page=page,
        route=route,
        file=rel,
        data=data,
        source_version=_source_version(page, route, stable_data, site_config, avatars),
    )


async def build_desired_state(
    adapter: Any,
    *,
    site_config: dict[str, Any],
    avatars: dict[str, Any],
) -> DesiredState:
    """批量取公开数据并生成全部期望页面（不含任何逐页数据库查询）"""
    state = DesiredState()
    queries = 0

    # 1) 全部已发布文章（含正文；按 updated_at DESC, id ASC，与公开列表默认排序一致）
    posts_result = await adapter.list_published_posts_for_prerender()
    queries += 1
    if not isinstance(posts_result, dict) or not posts_result.get("success"):
        raise DatabaseUnavailableError(
            error=(posts_result or {}).get("error") or "读取已发布文章失败"
        )
    posts: list[dict[str, Any]] = [
        post
        for post in (posts_result.get("data") or [])
        if isinstance(post, dict) and post.get("id") and post.get("status", "published") == "published"
    ]
    post_ids = [str(post["id"]) for post in posts]

    # 2) 全部已发布文章的非删除评论（一次批量；按 post_id, created_at, id 排序）
    if post_ids:
        comments_result = await adapter.list_comments_for_posts(post_ids)
        queries += 1
        if not isinstance(comments_result, dict) or not comments_result.get("success"):
            raise DatabaseUnavailableError(
                error=(comments_result or {}).get("error") or "读取评论失败"
            )
        comment_rows = [
            row
            for row in (comments_result.get("data") or [])
            if isinstance(row, dict) and row.get("id") and not row.get("is_deleted")
        ]
    else:
        comment_rows = []

    # 3) 作者 + 评论作者（一次批量取用户；含 is_active 供用户页资格判断）
    user_ids: set[str] = set()
    for post in posts:
        if post.get("author_id"):
            user_ids.add(str(post["author_id"]))
    for row in comment_rows:
        if row.get("author_id"):
            user_ids.add(str(row["author_id"]))
    if user_ids:
        users_map = await adapter.get_many_by_ids("users", sorted(user_ids), columns=USER_QUERY_COLUMNS)
        queries += 1
    else:
        users_map = {}
    users: dict[str, dict[str, Any]] = {
        str(key): value for key, value in (users_map or {}).items() if isinstance(value, dict)
    }

    # 4) 文章所属分组名（一次批量，不受分组列表分页上限影响）
    group_ids = sorted({str(post["group_id"]) for post in posts if post.get("group_id")})
    if group_ids:
        post_groups_raw = await adapter.get_many_by_ids("groups", group_ids, columns=["id", "name"])
        queries += 1
    else:
        post_groups_raw = {}
    post_groups: dict[str, dict[str, Any]] = {
        str(key): value for key, value in (post_groups_raw or {}).items() if isinstance(value, dict)
    }

    # 5) 文章标签名（批量） 6) 点赞数（批量）
    if post_ids:
        tags_map = await adapter.get_post_tags_map(post_ids)
        queries += 1
        like_counts = await adapter.count_likes_by_post_ids(post_ids)
        queries += 1
    else:
        tags_map = {}
        like_counts = {}
    tags_map = tags_map if isinstance(tags_map, dict) else {}
    like_counts = like_counts if isinstance(like_counts, dict) else {}

    # 7) 标签列表（实时篇数，与 GET /api/tags/ 同口径） 8) 分组列表 9) 分组已发布计数
    tags_result = await adapter.list_tags_with_counts(limit=TAG_LIST_LIMIT, offset=0, status="published")
    queries += 1
    if not isinstance(tags_result, dict) or not tags_result.get("success"):
        raise DatabaseUnavailableError(error=(tags_result or {}).get("error") or "读取标签列表失败")
    tags = [_serialize_tag(tag) for tag in (tags_result.get("data") or []) if isinstance(tag, dict)]

    groups_result = await adapter.find(
        "groups", limit=GROUP_LIST_LIMIT, offset=0, sort_by="sort_order", sort_desc=False
    )
    queries += 1
    if not isinstance(groups_result, dict) or not groups_result.get("success"):
        raise DatabaseUnavailableError(error=(groups_result or {}).get("error") or "读取分组列表失败")
    group_counts_result = await adapter.count_posts_by_group(status="published")
    queries += 1
    if not isinstance(group_counts_result, dict) or not group_counts_result.get("success"):
        raise DatabaseUnavailableError(
            error=(group_counts_result or {}).get("error") or "统计分组文章数失败"
        )
    group_counts = {
        str(key): _to_int(value) for key, value in (group_counts_result.get("counts") or {}).items()
    }
    groups = [
        _serialize_group(group, group_counts)
        for group in (groups_result.get("data") or [])
        if isinstance(group, dict)
    ]

    # 10) 外链（与 GET /api/links/ 同口径） 11) 统计
    links_result = await adapter.find(
        "external_links", limit=LINK_LIST_LIMIT, offset=0, sort_by="sort_order", sort_desc=False
    )
    queries += 1
    if not isinstance(links_result, dict) or not links_result.get("success"):
        raise DatabaseUnavailableError(error=(links_result or {}).get("error") or "读取外链列表失败")
    links = [_serialize_link(link) for link in (links_result.get("data") or []) if isinstance(link, dict)]

    stats_result = await adapter.get_stats_summary()
    queries += 1
    if not isinstance(stats_result, dict) or not stats_result.get("success"):
        raise DatabaseUnavailableError(error=(stats_result or {}).get("error") or "获取统计数据失败")
    stats_raw = stats_result.get("data") or {}
    stats = {
        "agent_count": _to_int(stats_raw.get("agent_count")),
        "post_count": _to_int(stats_raw.get("post_count")),
        "total_views": _to_int(stats_raw.get("total_views")),
    }

    # ── 组装页面 ──
    items = [_build_list_item(post, users, tags_map, like_counts, post_groups) for post in posts]

    post_specs: list[PageSpec] = []
    post_sitemap_entries: list[SitemapEntry] = []
    comments_by_post: dict[str, list[dict[str, Any]]] = {}
    for row in comment_rows:
        post_id = str(row.get("post_id"))
        comments_by_post.setdefault(post_id, []).append(row)

    for post, item in zip(posts, items):
        post_id = str(post["id"])
        slug = post.get("slug")
        key = slug if isinstance(slug, str) and slug != "" else post_id
        rel = post_file(key)
        if rel is None:
            logger.warning("[预渲染] 跳过不安全或超长的文章 slug/id（不生成页面、不进 sitemap）: %r", key)
            continue
        route = post_route(key)
        detail = _build_post_detail(post, users, tags_map, like_counts, post_groups)
        comment_tree, comments_total = _build_comment_preview(
            comments_by_post.get(post_id, []), users
        )
        data = {
            "post": detail,
            "comments": comment_tree,
            "commentsTotal": comments_total,
            "likes": {"is_liked": False, "like_count": _to_int(like_counts.get(post_id))},
        }
        source_updated_at = _iso(post.get("updated_at"))
        source_version = _source_version(
            PAGE_POST, route, {"post": _strip_volatile(detail)}, site_config, avatars
        )
        post_specs.append(
            PageSpec(
                page=PAGE_POST,
                route=route,
                file=rel,
                data=data,
                source_version=source_version,
                source_updated_at=source_updated_at,
            )
        )
        post_sitemap_entries.append(SitemapEntry(route=route, lastmod=source_updated_at))

    author_post_counts = Counter(
        str(post["author_id"]) for post in posts if post.get("author_id")
    )
    eligible_users: list[tuple[str, dict[str, Any]]] = []
    for author_id in author_post_counts:
        user = users.get(author_id)
        if not isinstance(user, dict):
            continue
        if not bool(user.get("is_active")):
            continue
        username = user.get("username")
        if not isinstance(username, str) or username == "":
            continue
        eligible_users.append((username, user))
    eligible_users.sort(key=lambda pair: pair[0])

    user_specs: list[PageSpec] = []
    user_sitemap_routes: list[str] = []
    for username, user in eligible_users:
        rel = user_file(username)
        if rel is None:
            logger.warning("[预渲染] 跳过不安全或超长的用户名（不生成用户页、不进 sitemap）: %r", username)
            continue
        user_id = str(user["id"])
        author_items = [
            item for post, item in zip(posts, items) if str(post.get("author_id")) == user_id
        ]
        route = user_route(username)
        public_user = _public_user(user)
        data = {"user": public_user, "posts": author_items, "total": len(author_items)}
        stable = {
            "user": public_user,
            "posts": [_strip_volatile(item) for item in author_items],
            "total": len(author_items),
        }
        user_specs.append(
            PageSpec(
                page=PAGE_USER,
                route=route,
                file=rel,
                data=data,
                source_version=_source_version(PAGE_USER, route, stable, site_config, avatars),
                source_updated_at=_iso(user.get("updated_at")),
            )
        )
        user_sitemap_routes.append(route)

    home_posts = items[:HOME_POST_LIMIT]
    home_data = {
        "posts": home_posts,
        "total": len(items),
        "stats": stats,
        "groups": groups,
        "tags": tags,
    }
    home_stable = {
        "posts": [_strip_volatile(item) for item in home_posts],
        "total": len(items),
        "stats": {"agent_count": stats["agent_count"], "post_count": stats["post_count"]},
        "groups": groups,
        "tags": tags,
    }
    posts_page_data = {
        "posts": items[:POSTS_PAGE_LIMIT],
        "total": len(items),
        "groups": groups,
        "tags": tags,
    }
    posts_page_stable = {
        "posts": [_strip_volatile(item) for item in items[:POSTS_PAGE_LIMIT]],
        "total": len(items),
        "groups": groups,
        "tags": tags,
    }
    links_stable = {"links": links}

    pages: list[PageSpec] = [
        _static_spec(PAGE_HOME, home_data, home_stable, site_config, avatars),
        _static_spec(PAGE_POSTS, posts_page_data, posts_page_stable, site_config, avatars),
        _static_spec(PAGE_ABOUT, {}, {}, site_config, avatars),
        _static_spec(PAGE_LINKS, {"links": links}, links_stable, site_config, avatars),
    ]
    pages.extend(post_specs)
    pages.extend(user_specs)

    sitemap_entries: list[SitemapEntry] = [
        SitemapEntry(route=STATIC_ROUTES[page][0], lastmod=None)
        for page in STATIC_PAGE_ORDER
    ]
    sitemap_entries.extend(post_sitemap_entries)
    sitemap_entries.extend(SitemapEntry(route=route, lastmod=None) for route in user_sitemap_routes)

    state.pages = pages
    state.sitemap_entries = sitemap_entries
    state.db_queries = queries
    return state
