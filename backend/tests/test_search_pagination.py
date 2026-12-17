"""
搜索分页语义测试（task-50，含 FE-06 残余：type=all 分页错位修复）

口径：
- 单类型（posts/tags/users/groups/comments）：limit/offset 精确分页该类型，total = 该类型匹配总数
- type=all：按 posts → tags → users → groups → comments 合并为一个结果流，
  limit/offset 作用于合并流（翻页不重跳、不遗漏），total = 各类型匹配总数之和
"""
import uuid
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.adapter.sqlite_biz import SQLiteBizAdapter
from app.db_manager import db_manager

SEARCH_TYPES = ("posts", "tags", "users", "groups", "comments")


async def _seed(adapter, tok: str) -> dict:
    """写入跨类型共享关键词的确定性测试数据（草稿/未删除/非活跃等应被排除）"""
    ids = {"users": [], "posts": [], "tags": [], "groups": [], "comments": []}
    author = await adapter.insert(
        "users",
        {
            "username": f"auth_{uuid.uuid4().hex[:8]}",
            "display_name": "NoToken Author",
            "hashed_password": "x",
            "is_active": True,
        },
    )
    ids["author"] = author["id"]

    for i in range(3):
        u = await adapter.insert(
            "users",
            {
                "username": f"u{i}_{uuid.uuid4().hex[:8]}",
                "display_name": f"{tok} user {i}",
                "hashed_password": "x",
                "is_active": True,
            },
        )
        ids["users"].append(u["id"])
    inactive = await adapter.insert(
        "users",
        {
            "username": f"off_{uuid.uuid4().hex[:8]}",
            "display_name": f"{tok} inactive",
            "hashed_password": "x",
            "is_active": False,
        },
    )
    ids["inactive_user"] = inactive["id"]

    for i in range(3):
        t = await adapter.insert(
            "tags", {"name": f"{tok}-tag-{i}", "description": "d", "post_count": 3 - i}
        )
        ids["tags"].append(t["id"])
        g = await adapter.insert(
            "groups", {"name": f"{tok}-group-{i}", "description": "d", "post_count": 3 - i}
        )
        ids["groups"].append(g["id"])

    published = []
    for i in range(2):
        p = await adapter.insert(
            "posts",
            {
                "title": f"{tok} post {i}",
                "slug": f"{tok}-post-{i}",
                "content": f"{tok} content {i}",
                "status": "published",
                "author_id": author["id"],
            },
        )
        published.append(p["id"])
        ids["posts"].append(p["id"])
    draft = await adapter.insert(
        "posts",
        {
            "title": f"{tok} draft post",
            "slug": f"{tok}-draft-post",
            "content": f"{tok} draft content",
            "status": "draft",
            "author_id": author["id"],
        },
    )
    ids["draft_post"] = draft["id"]

    for i in range(2):
        c = await adapter.insert(
            "comments",
            {
                "post_id": published[i],
                "author_id": ids["users"][i],
                "content": f"{tok} comment {i}",
                "is_deleted": False,
            },
        )
        ids["comments"].append(c["id"])
    # 草稿文章评论与已删除评论都不应进入搜索
    await adapter.insert(
        "comments",
        {
            "post_id": draft["id"],
            "author_id": ids["users"][0],
            "content": f"{tok} draft comment",
            "is_deleted": False,
        },
    )
    await adapter.insert(
        "comments",
        {
            "post_id": published[0],
            "author_id": ids["users"][0],
            "content": f"{tok} deleted comment",
            "is_deleted": True,
        },
    )
    return ids


async def _cleanup(adapter, ids: dict):
    if ids.get("author"):
        await adapter.delete("users", ids["author"])
    for uid in ids.get("users", []) + ([ids["inactive_user"]] if ids.get("inactive_user") else []):
        await adapter.delete("users", uid)
    for tid in ids.get("tags", []):
        await adapter.delete("tags", tid)
    for gid in ids.get("groups", []):
        await adapter.delete("groups", gid)


def _flatten(result: dict) -> list:
    """按合并顺序（posts → tags → users → groups → comments）展平响应中的 ID"""
    flat = []
    for item_type in SEARCH_TYPES:
        key = "id"
        flat.extend((item_type, row[key]) for row in result.get(item_type, []))
    return flat


async def _assert_search_semantics(adapter, tok: str):
    # 单类型精确分页 + total 为该类型匹配总数
    full = {}
    for item_type in SEARCH_TYPES:
        r = await adapter.search(tok, search_type=item_type, limit=100, offset=0)
        assert r["success"] is True, r
        data = r["data"]
        rows = data[item_type]
        assert data["total"] == len(rows), (item_type, data["total"], len(rows))
        for other in SEARCH_TYPES:
            if other != item_type:
                assert data[other] == [], (item_type, other)
        full[item_type] = rows

    assert len(full["posts"]) == 2  # 草稿不进入
    assert len(full["tags"]) == 3
    assert len(full["users"]) == 3  # 非活跃用户不进入
    assert len(full["groups"]) == 3
    assert len(full["comments"]) == 2  # 草稿评论/已删除评论不进入

    for item_type in SEARCH_TYPES:
        api_total = (await adapter.search(tok, search_type=item_type, limit=100, offset=0))["data"]["total"]
        # 小页分页与该类型完整列表切片一致
        for limit, offset in ((1, 0), (1, 1), (2, 1), (5, 2)):
            r = await adapter.search(tok, search_type=item_type, limit=limit, offset=offset)
            assert r["success"] is True
            data = r["data"]
            assert data["total"] == api_total
            assert [row["id"] for row in data[item_type]] == [
                row["id"] for row in full[item_type][offset: offset + limit]
            ]
        # 越过总数：空列表但 total 不变
        over = await adapter.search(tok, search_type=item_type, limit=5, offset=api_total + 5)
        assert over["data"][item_type] == [] and over["data"]["total"] == api_total

    # type=all：合并流分页，total = 各类型总数之和
    expected_merged = []
    for item_type in SEARCH_TYPES:
        expected_merged.extend((item_type, row["id"]) for row in full[item_type])
    expected_total = sum(len(full[t]) for t in SEARCH_TYPES)
    assert expected_total == 13  # 2 posts + 3 tags + 3 users + 3 groups + 2 comments

    # 关键：limit 小于各类型条数，第二页起不得跳项/错位/重复
    collected = []
    for offset in range(0, expected_total + 4, 4):
        r = await adapter.search(tok, search_type="all", limit=4, offset=offset)
        assert r["success"] is True, r
        data = r["data"]
        assert data["total"] == expected_total
        page = _flatten(data)
        assert len(page) <= 4
        collected.extend(page)
    assert collected == expected_merged

    # 其他页大小/偏移组合：每页都等于合并流的对应切片
    for limit, offset in ((1, 0), (3, 2), (5, 4), (7, 0), (20, 0), (4, 8)):
        r = await adapter.search(tok, search_type="all", limit=limit, offset=offset)
        data = r["data"]
        assert data["total"] == expected_total
        assert _flatten(data) == expected_merged[offset: offset + limit], (limit, offset)


@pytest.mark.asyncio
async def test_search_pagination_sqlite_adapter(tmp_path):
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}")
    await adapter.connect()
    try:
        await adapter.init_schema()
        tok = f"zq{uuid.uuid4().hex[:10]}"
        ids = await _seed(adapter, tok)
        await _assert_search_semantics(adapter, tok)
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_search_pagination_pg_adapter(client: AsyncClient):
    adapter = db_manager.db
    tok = f"zq{uuid.uuid4().hex[:10]}"
    ids = await _seed(adapter, tok)
    try:
        await _assert_search_semantics(adapter, tok)
    finally:
        await _cleanup(adapter, ids)


@pytest.mark.asyncio
async def test_search_all_pagination_http(client: AsyncClient):
    """HTTP 层验证：type=all 第二页起不跳项/错位，total 与单类型合计自洽"""
    adapter = db_manager.db
    tok = f"zq{uuid.uuid4().hex[:10]}"
    ids = await _seed(adapter, tok)
    try:
        full = {}
        expected_total = 0
        for item_type in SEARCH_TYPES:
            r = await client.get(
                "/api/search/", params={"q": tok, "type": item_type, "limit": 100, "offset": 0}
            )
            assert r.status_code == 200, r.text
            body = r.json()
            full[item_type] = body[item_type]
            expected_total += body["total"]
            assert body["total"] == len(body[item_type])
        assert expected_total == 13

        expected_merged = []
        for item_type in SEARCH_TYPES:
            expected_merged.extend((item_type, row["id"]) for row in full[item_type])

        # 4 条一页翻完：拼接后与合并流完全一致（旧实现第 2 页起会整体跳 4 条/错位）
        collected = []
        for offset in range(0, expected_total + 4, 4):
            r = await client.get(
                "/api/search/", params={"q": tok, "type": "all", "limit": 4, "offset": offset}
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["total"] == expected_total
            page = []
            for item_type in SEARCH_TYPES:
                page.extend((item_type, row["id"]) for row in body[item_type])
            assert len(page) <= 4
            collected.extend(page)
        assert collected == expected_merged

        # 任意偏移：等于合并流切片
        r = await client.get(
            "/api/search/", params={"q": tok, "type": "all", "limit": 3, "offset": 2}
        )
        assert r.status_code == 200, r.text
        body = r.json()
        page = []
        for item_type in SEARCH_TYPES:
            page.extend((item_type, row["id"]) for row in body[item_type])
        assert page == expected_merged[2:5]
        assert body["total"] == expected_total

        # 单类型分页仍精确：评论第 2 条（offset=1, limit=1）
        comments = await client.get(
            "/api/search/", params={"q": tok, "type": "comments", "limit": 1, "offset": 1}
        )
        assert comments.status_code == 200, comments.text
        cb = comments.json()
        assert cb["total"] == 2
        assert [c["id"] for c in cb["comments"]] == [full["comments"][1]["id"]]
    finally:
        await _cleanup(adapter, ids)

# ═══════════════ 次级排序（id ASC）确定性：同排序键时翻页不重不漏 ═══════════════

TIED_AT = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)


async def _seed_ties(adapter, tok: str) -> dict:
    """同排序键（created_at / post_count / sort_order 相同）的跨类型数据，验证 id ASC 兜底"""
    ids = {"users": [], "posts": [], "tags": [], "groups": [], "comments": []}
    author = await adapter.insert(
        "users",
        {
            "username": f"tie_auth_{uuid.uuid4().hex[:8]}",
            "display_name": "NoToken Tied Author",
            "hashed_password": "x",
            "is_active": True,
        },
    )
    ids["author"] = author["id"]

    for i in range(3):
        u = await adapter.insert(
            "users",
            {
                "username": f"tu{i}_{uuid.uuid4().hex[:8]}",
                "display_name": f"{tok} tie user {i}",
                "hashed_password": "x",
                "is_active": True,
                "created_at": TIED_AT,
            },
        )
        ids["users"].append(u["id"])

    for i in range(3):
        t = await adapter.insert(
            "tags", {"name": f"{tok}-tie-tag-{i}", "post_count": 1}
        )
        ids["tags"].append(t["id"])
        g = await adapter.insert(
            "groups",
            {"name": f"{tok}-tie-group-{i}", "post_count": 1, "sort_order": 0},
        )
        ids["groups"].append(g["id"])

    for i in range(3):
        p = await adapter.insert(
            "posts",
            {
                "title": f"{tok} tie post {i}",
                "slug": f"{tok}-tie-post-{i}",
                "content": f"{tok} tie content",
                "status": "published",
                "author_id": author["id"],
                "created_at": TIED_AT,
            },
        )
        ids["posts"].append(p["id"])

    for i in range(3):
        c = await adapter.insert(
            "comments",
            {
                "post_id": ids["posts"][0],
                "author_id": ids["users"][0],
                "content": f"{tok} tie comment {i}",
                "is_deleted": False,
                "created_at": TIED_AT,
            },
        )
        ids["comments"].append(c["id"])
    return ids


async def _assert_tie_pagination(adapter, tok: str, ids: dict):
    full = {}
    for item_type in SEARCH_TYPES:
        r = await adapter.search(tok, search_type=item_type, limit=100, offset=0)
        assert r["success"] is True, r
        data = r["data"]
        rows = data[item_type]
        assert data["total"] == 3 and len(rows) == 3
        full[item_type] = rows

    # 相同排序键时按 id ASC 稳定兜底（tags 先按 name ASC，再 id ASC）
    assert [row["id"] for row in full["posts"]] == sorted(ids["posts"])
    assert [row["id"] for row in full["users"]] == sorted(ids["users"])
    assert [row["id"] for row in full["groups"]] == sorted(ids["groups"])
    assert [row["id"] for row in full["comments"]] == sorted(ids["comments"])
    assert [row["name"] for row in full["tags"]] == sorted(row["name"] for row in full["tags"])

    # 单类型逐页（limit=1）顺序稳定且等于完整列表
    for item_type in SEARCH_TYPES:
        collected = []
        for offset in range(3):
            r = await adapter.search(tok, search_type=item_type, limit=1, offset=offset)
            assert r["data"]["total"] == 3
            collected.extend(row["id"] for row in r["data"][item_type])
        assert collected == [row["id"] for row in full[item_type]]

    # type=all 合并流逐页（limit=2）不重不漏、顺序稳定
    expected_merged = []
    for item_type in SEARCH_TYPES:
        expected_merged.extend((item_type, row["id"]) for row in full[item_type])
    assert len(expected_merged) == 15
    collected = []
    for offset in range(0, 15, 2):
        r = await adapter.search(tok, search_type="all", limit=2, offset=offset)
        assert r["data"]["total"] == 15
        page = []
        for item_type in SEARCH_TYPES:
            page.extend((item_type, row["id"]) for row in r["data"][item_type])
        assert len(page) <= 2
        collected.extend(page)
    assert collected == expected_merged


@pytest.mark.asyncio
async def test_search_secondary_sort_tie_sqlite(tmp_path):
    adapter = SQLiteBizAdapter(f"sqlite+aiosqlite:///{tmp_path / 'search_tie.db'}")
    await adapter.connect()
    try:
        await adapter.init_schema()
        tok = f"zt{uuid.uuid4().hex[:10]}"
        ids = await _seed_ties(adapter, tok)
        await _assert_tie_pagination(adapter, tok, ids)
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_search_secondary_sort_tie_pg(client: AsyncClient):
    adapter = db_manager.db
    tok = f"zt{uuid.uuid4().hex[:10]}"
    ids = await _seed_ties(adapter, tok)
    try:
        await _assert_tie_pagination(adapter, tok, ids)
    finally:
        await _cleanup(adapter, ids)
