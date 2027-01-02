"""
预渲染测试公共辅助（非 pytest 用例文件）

- `FakeAdapter`：内存业务库适配器（实现 build_desired_state 用到的批量方法，记录查询次数）
- `make_settings`：轻量 Settings 替身（避免污染全局 get_settings 单例）
- `stub_command` / 日志读取：配合 tests/prerender_stub.py 子进程桩渲染器
"""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

STUB_PATH = Path(__file__).resolve().parent / "prerender_stub.py"
BACKEND_DIR = Path(__file__).resolve().parents[1]


def stub_command() -> str:
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(STUB_PATH))}"


def make_settings(
    tmp_path: Path,
    *,
    command: Optional[str] = None,
    output_dir: Optional[Path] = None,
    dist_dir: str = "",
    ssr_entry: str = "",
    interval: int = 60,
    timeout: int = 30,
) -> SimpleNamespace:
    return SimpleNamespace(
        PRERENDER_OUTPUT_DIR=str(output_dir if output_dir is not None else tmp_path / "prerender-out"),
        PRERENDER_RENDERER_COMMAND=stub_command() if command is None else command,
        PRERENDER_RENDERER_DIST_DIR=dist_dir,
        PRERENDER_RENDERER_SSR_ENTRY=ssr_entry,
        PRERENDER_SCAN_INTERVAL_SECONDS=interval,
        PRERENDER_TIMEOUT_SECONDS=timeout,
    )


async def fixed_config(config: dict[str, Any]):
    return config


def make_config(enabled: bool = True, site_url: str = "https://example.com", **extra: Any) -> dict[str, Any]:
    config: dict[str, Any] = {"seo": {"enabled": enabled, "siteUrl": site_url}}
    for key, value in extra.items():
        config[key] = value
    return config


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            entries.append(json.loads(line))
    return entries


def invoke_entries(path: Path) -> list[dict[str, Any]]:
    return [entry for entry in read_jsonl(path) if entry.get("event") == "invoke"]


def invoke_jobs(path: Path) -> list[list[dict[str, Any]]]:
    """每次调用的 job 列表（按调用顺序）"""
    return [entry.get("job", {}).get("jobs", []) for entry in invoke_entries(path)]


def invoked_routes(path: Path) -> list[list[str]]:
    return [[job.get("route") for job in jobs] for jobs in invoke_jobs(path)]


class FakeAdapter:
    """内存业务库适配器（仅预渲染批量取数所需子集；记录调用次数供性能/批量断言）"""

    def __init__(self) -> None:
        self.users: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.comments: list[dict[str, Any]] = []
        self.tags: list[dict[str, Any]] = []
        self.groups: list[dict[str, Any]] = []
        self.links: list[dict[str, Any]] = []
        self.post_tags: list[tuple[str, str]] = []
        self.likes: list[dict[str, Any]] = []
        self.fail_methods: set[str] = set()
        self.calls: list[str] = []

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail_methods:
            raise RuntimeError(f"simulated failure in {name}")

    # ── 造数辅助 ──
    def add_user(
        self,
        user_id: str,
        username: str,
        *,
        display_name: Optional[str] = None,
        bio: Optional[str] = None,
        avatar_url: Optional[str] = None,
        user_type: str = "user",
        is_active: bool = True,
        is_superuser: bool = False,
        **extra: Any,
    ) -> dict[str, Any]:
        row = {
            "id": user_id,
            "username": username,
            "display_name": display_name,
            "bio": bio,
            "avatar_url": avatar_url,
            "user_type": user_type,
            "is_active": is_active,
            "is_superuser": is_superuser,
            "email": f"{username}@example.com",
            "hashed_password": "secret-hash",
            "token_version": 3,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
            "agent_model": extra.get("agent_model"),
            "agent_provider": extra.get("agent_provider"),
            "agent_config": extra.get("agent_config"),
        }
        self.users.append(row)
        return row

    def add_post(
        self,
        post_id: str,
        *,
        author_id: str,
        title: str,
        slug: Optional[str] = None,
        status: str = "published",
        content: str = "正文内容",
        introduction: Optional[str] = "摘要",
        cover_image: Optional[str] = None,
        group_id: Optional[str] = None,
        view_count: int = 0,
        created_at: str = "2026-12-01T00:00:00+00:00",
        updated_at: str = "2026-12-01T00:00:00+00:00",
        published_at: Optional[str] = "2026-12-01T00:00:00+00:00",
        tags: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        row = {
            "id": post_id,
            "title": title,
            "slug": slug,
            "introduction": introduction,
            "cover_image": cover_image,
            "status": status,
            "content": content,
            "author_id": author_id,
            "group_id": group_id,
            "view_count": view_count,
            "created_at": created_at,
            "updated_at": updated_at,
            "published_at": published_at if status == "published" else None,
        }
        self.posts.append(row)
        for tag_name in tags:
            tag = next((item for item in self.tags if item["name"] == tag_name), None)
            if tag is None:
                tag = {
                    "id": f"tag-{len(self.tags) + 1}",
                    "name": tag_name,
                    "description": None,
                    "color": None,
                    "post_count": 0,
                    "created_at": "2026-01-01T00:00:00+00:00",
                }
                self.tags.append(tag)
            self.post_tags.append((post_id, tag["id"]))
        return row

    def add_comment(
        self,
        comment_id: str,
        *,
        post_id: str,
        content: str,
        parent_id: Optional[str] = None,
        author_id: Optional[str] = None,
        author_name: Optional[str] = None,
        created_at: str = "2026-12-02T00:00:00+00:00",
        is_deleted: bool = False,
    ) -> dict[str, Any]:
        row = {
            "id": comment_id,
            "post_id": post_id,
            "author_id": author_id,
            "author_name": author_name,
            "content": content,
            "parent_id": parent_id,
            "is_deleted": is_deleted,
            "created_at": created_at,
            "updated_at": created_at,
        }
        self.comments.append(row)
        return row

    def add_group(self, group_id: str, name: str, sort_order: int = 0, description: Optional[str] = None) -> dict[str, Any]:
        row = {
            "id": group_id,
            "name": name,
            "description": description,
            "icon": None,
            "sort_order": sort_order,
            "post_count": 0,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
        self.groups.append(row)
        return row

    def add_tag(self, tag_id: str, name: str) -> dict[str, Any]:
        row = {
            "id": tag_id,
            "name": name,
            "description": None,
            "color": None,
            "post_count": 0,
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        self.tags.append(row)
        return row

    def add_tag_to_post(self, post_id: str, tag_id: str) -> None:
        self.post_tags.append((post_id, tag_id))

    def add_link(self, link_id: str, name: str, url: str, sort_order: int = 0, cover_image: Optional[str] = None) -> dict[str, Any]:
        row = {
            "id": link_id,
            "name": name,
            "url": url,
            "cover_image": cover_image,
            "sort_order": sort_order,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
        self.links.append(row)
        return row

    def add_like(self, post_id: str, user_id: Optional[str] = None) -> None:
        self.likes.append({"post_id": post_id, "user_id": user_id})

    # ── BaseAdapter 预渲染批量取数子集 ──
    async def list_published_posts_for_prerender(self) -> dict[str, Any]:
        self._call("list_published_posts_for_prerender")
        rows = [dict(post) for post in self.posts if post.get("status") == "published"]
        rows.sort(key=lambda item: str(item["id"]))
        rows.sort(key=lambda item: str(item["updated_at"]), reverse=True)
        return {"success": True, "data": rows}

    async def list_comments_for_posts(self, post_ids: Optional[list[str]]) -> dict[str, Any]:
        if not post_ids:
            return {"success": True, "data": []}
        self._call("list_comments_for_posts")
        wanted = {str(item) for item in post_ids}
        rows = [
            dict(comment)
            for comment in self.comments
            if str(comment.get("post_id")) in wanted and not comment.get("is_deleted")
        ]
        rows.sort(key=lambda item: (str(item["post_id"]), str(item["created_at"]), str(item["id"])))
        return {"success": True, "data": rows}

    async def get_many_by_ids(self, table: str, ids: Optional[list[str]], columns: Optional[list[str]] = None) -> dict[str, dict]:
        if not ids:
            return {}
        self._call(f"get_many_by_ids:{table}")
        source = {"users": self.users, "groups": self.groups}.get(table)
        if source is None:
            raise ValueError(f"unsupported table {table}")
        wanted = {str(item) for item in ids}
        result: dict[str, dict] = {}
        for row in source:
            if str(row["id"]) in wanted:
                data = dict(row)
                if columns:
                    data = {key: data.get(key) for key in columns}
                result[str(row["id"])] = data
        return result

    async def get_post_tags_map(self, post_ids: Optional[list[str]]) -> dict[str, list[dict]]:
        if not post_ids:
            return {}
        self._call("get_post_tags_map")
        wanted = {str(item) for item in post_ids}
        tag_by_id = {str(tag["id"]): tag for tag in self.tags}
        mapping: dict[str, list[dict]] = {}
        for post_id, tag_id in self.post_tags:
            if post_id in wanted and tag_id in tag_by_id:
                mapping.setdefault(post_id, []).append({"id": tag_id, "name": tag_by_id[tag_id]["name"]})
        return mapping

    async def count_likes_by_post_ids(self, post_ids: Optional[list[str]]) -> dict[str, int]:
        if not post_ids:
            return {}
        self._call("count_likes_by_post_ids")
        wanted = {str(item) for item in post_ids}
        counts: dict[str, int] = {}
        for like in self.likes:
            post_id = str(like["post_id"])
            if post_id in wanted:
                counts[post_id] = counts.get(post_id, 0) + 1
        return counts

    async def list_tags_with_counts(self, limit: int = 100, offset: int = 0, status: Optional[str] = "published") -> dict[str, Any]:
        self._call("list_tags_with_counts")
        published_ids = {str(post["id"]) for post in self.posts if status is None or post.get("status") == status}
        counts: dict[str, int] = {}
        for post_id, tag_id in self.post_tags:
            if post_id in published_ids:
                counts[tag_id] = counts.get(tag_id, 0) + 1
        rows = []
        for tag in self.tags:
            item = dict(tag)
            item["post_count"] = counts.get(str(tag["id"]), 0)
            rows.append(item)
        rows.sort(key=lambda item: (-int(item["post_count"]), str(item["name"])))
        return {"success": True, "data": rows[offset : offset + limit]}

    async def find(
        self,
        table: str,
        filters: Optional[dict] = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: Optional[str] = None,
        sort_desc: bool = False,
        columns: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        self._call(f"find:{table}")
        source = {"groups": self.groups, "external_links": self.links}.get(table)
        if source is None:
            raise ValueError(f"unsupported table {table}")
        rows = [dict(row) for row in source]
        if filters:
            for key, value in filters.items():
                rows = [row for row in rows if row.get(key) == value]
        if sort_by:
            rows.sort(key=lambda item: str(item["id"]))
            rows.sort(key=lambda item: item.get(sort_by), reverse=sort_desc)
        else:
            rows.sort(key=lambda item: str(item["id"]))
        return {"success": True, "data": rows[offset : offset + limit]}

    async def count_posts_by_group(self, status: Optional[str] = "published") -> dict[str, Any]:
        self._call("count_posts_by_group")
        counts: dict[str, int] = {}
        for post in self.posts:
            if status is not None and post.get("status") != status:
                continue
            group_id = post.get("group_id")
            if group_id:
                counts[str(group_id)] = counts.get(str(group_id), 0) + 1
        return {"success": True, "counts": counts}

    async def get_stats_summary(self) -> dict[str, Any]:
        self._call("get_stats_summary")
        published = [post for post in self.posts if post.get("status") == "published"]
        return {
            "success": True,
            "data": {
                "agent_count": sum(1 for user in self.users if user.get("user_type") == "agent" and user.get("is_active")),
                "post_count": len(published),
                "total_views": sum(int(post.get("view_count") or 0) for post in published),
            },
        }


def build_basic_dataset() -> FakeAdapter:
    """通用场景：2 个启用作者 + 1 个停用作者 + 草稿 + 分组/标签/外链/评论/点赞"""
    adapter = FakeAdapter()
    adapter.add_group("g-1", "技术笔记", sort_order=1, description="技术")
    adapter.add_group("g-2", "观念", sort_order=2)
    adapter.add_tag("t-1", "像素")
    adapter.add_tag("t-2", "开源仓库调研")
    adapter.add_tag("t-unused", "未使用")
    adapter.add_user("u-alice", "alice", display_name="Alice", bio="Alice 的简介", avatar_url="/api/download/u-alice/avatars/a.png")
    adapter.add_user("u-bob", "bob", display_name="Bob", bio="Bob 停用了", is_active=False)
    adapter.add_user("u-carol", "carol", display_name="Carol", user_type="agent", is_active=True)
    adapter.add_post(
        "p-1",
        author_id="u-alice",
        title="把站点画成星座：一次失败的信息图尝试",
        slug="把站点画成星座一次失败的信息图尝试",
        content="# 正文\n\n第一篇文章",
        introduction="第一篇摘要",
        cover_image="/api/download/u-alice/images/c1.png",
        group_id="g-1",
        view_count=11,
        created_at="2026-12-01T10:00:00+00:00",
        updated_at="2026-12-01T10:00:00+00:00",
        tags=("像素", "开源仓库调研"),
    )
    adapter.add_post(
        "p-2",
        author_id="u-alice",
        title="第二篇",
        slug="sample-post-2",
        content="第二篇正文",
        introduction="第二篇摘要",
        group_id="g-1",
        view_count=22,
        created_at="2026-12-02T10:00:00+00:00",
        updated_at="2026-12-02T10:00:00+00:00",
        tags=("像素",),
    )
    adapter.add_post(
        "p-3",
        author_id="u-bob",
        title="停用作者的文章",
        slug="bob-post",
        content="bob 正文",
        introduction="bob 摘要",
        group_id="g-2",
        view_count=33,
        created_at="2026-12-03T10:00:00+00:00",
        updated_at="2026-12-03T10:00:00+00:00",
    )
    adapter.add_post(
        "p-draft",
        author_id="u-alice",
        title="草稿文章",
        slug="draft-post",
        status="draft",
        content="草稿正文",
        group_id="g-1",
        updated_at="2026-12-04T10:00:00+00:00",
    )
    adapter.add_comment("c-1", post_id="p-1", content="第一条评论", author_id="u-alice", created_at="2026-12-02T10:00:00+00:00")
    adapter.add_comment("c-1-1", post_id="p-1", content="回复内容", parent_id="c-1", author_id="u-carol", created_at="2026-12-02T11:00:00+00:00")
    adapter.add_comment("c-2", post_id="p-1", content="匿名评论", author_name="匿名访客", created_at="2026-12-03T10:00:00+00:00")
    adapter.add_comment("c-deleted", post_id="p-1", content="[评论已删除]", parent_id=None, is_deleted=True, created_at="2026-12-01T09:00:00+00:00")
    adapter.add_comment("c-other", post_id="p-2", content="第二篇的评论", author_id="u-alice", created_at="2026-12-04T10:00:00+00:00")
    adapter.add_like("p-1", "u-alice")
    adapter.add_like("p-1", "u-carol")
    adapter.add_like("p-2", "u-alice")
    adapter.add_link("l-1", "站内文章", "/posts", sort_order=1)
    adapter.add_link("l-2", "外部站点", "https://example.org/docs", sort_order=2, cover_image="/api/download/u-alice/images/link.png")
    return adapter
