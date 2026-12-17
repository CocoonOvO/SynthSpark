"""
搜索功能接口测试

按现行契约用独立种子数据（唯一关键词）验证 /api/search/*：
- 空关键词/超长/非法类型/分页边界 → 422/400
- 各类型搜索命中与结构完整；草稿文章不进入公开搜索；分页 total 与结果自洽
"""
import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient
from fastapi import status

from app.db_manager import db_manager

SEARCH_TYPES = ("posts", "tags", "users", "groups", "comments")


def _expect_result_shape(data: dict) -> None:
    assert set(data.keys()) >= {"total", *SEARCH_TYPES}
    assert isinstance(data["total"], int) and data["total"] >= 0
    for item_type in SEARCH_TYPES:
        assert isinstance(data[item_type], list)


@pytest_asyncio.fixture
async def search_seed(client: AsyncClient):
    """写入带唯一关键词的跨类型种子数据（含草稿文章/评论应被公开搜索排除）"""
    if not db_manager.is_biz_db_ready:
        pytest.skip("业务数据库未配置（未设置 TEST_DATABASE_URL 或连接失败）")

    token = f"srch{uuid.uuid4().hex[:10]}"
    author = await db_manager.db.insert(
        "users",
        {
            "username": f"srch_author_{uuid.uuid4().hex[:8]}",
            "hashed_password": "not-used-in-tests",
            "display_name": "NoToken Author",
            "is_active": True,
        },
    )
    assert author.get("success"), author
    author_id = author["data"]["id"]
    user = await db_manager.db.insert(
        "users",
        {
            "username": f"srch_user_{uuid.uuid4().hex[:8]}",
            "hashed_password": "not-used-in-tests",
            "display_name": f"{token} 用户",
            "is_active": True,
        },
    )
    assert user.get("success"), user
    tag = await db_manager.db.insert(
        "tags", {"name": f"{token}-tag", "description": "搜索测试标签"}
    )
    assert tag.get("success"), tag
    group = await db_manager.db.insert(
        "groups", {"name": f"{token}-group", "description": "搜索测试分组"}
    )
    assert group.get("success"), group
    post = await db_manager.db.insert(
        "posts",
        {
            "title": f"{token} 公开文章",
            "slug": f"{token}-post",
            "content": f"{token} 正文内容",
            "introduction": f"{token} 摘要内容",
            "status": "published",
            "author_id": author_id,
        },
    )
    assert post.get("success"), post
    draft = await db_manager.db.insert(
        "posts",
        {
            "title": f"{token} 草稿文章",
            "slug": f"{token}-draft",
            "content": f"{token} 草稿正文",
            "status": "draft",
            "author_id": author_id,
        },
    )
    assert draft.get("success"), draft
    comment = await db_manager.db.insert(
        "comments",
        {
            "post_id": post["data"]["id"],
            "author_id": author_id,
            "content": f"{token} 评论内容",
            "is_deleted": False,
        },
    )
    assert comment.get("success"), comment

    try:
        yield {
            "token": token,
            "post_id": str(post["data"]["id"]),
            "draft_id": str(draft["data"]["id"]),
            "tag_id": str(tag["data"]["id"]),
            "group_id": str(group["data"]["id"]),
            "user_id": str(user["data"]["id"]),
            "comment_id": str(comment["data"]["id"]),
        }
    finally:
        await db_manager.db.delete("users", author_id)
        await db_manager.db.delete("users", user["data"]["id"])
        await db_manager.db.delete("tags", tag["data"]["id"])
        await db_manager.db.delete("groups", group["data"]["id"])


@pytest.mark.asyncio
async def test_search_empty_query(client: AsyncClient):
    """空关键词不符合 min_length=1 → 422"""
    response = await client.get("/api/search/", params={"q": ""})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_search_basic(client: AsyncClient, search_seed):
    """基础搜索：唯一关键词命中已发布文章/评论，草稿文章不出现"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    post_ids = [item["id"] for item in data["posts"]]
    assert search_seed["post_id"] in post_ids
    assert search_seed["draft_id"] not in post_ids
    assert search_seed["comment_id"] in [item["id"] for item in data["comments"]]
    assert any(item["name"] == f"{token}-tag" for item in data["tags"])
    assert any(item["name"] == f"{token}-group" for item in data["groups"])
    assert any(item["id"] == search_seed["user_id"] for item in data["users"])
    assert data["total"] >= 5


@pytest.mark.asyncio
async def test_search_by_type_posts(client: AsyncClient, search_seed):
    """按类型搜索文章：仅 posts 有结果，草稿不出现"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "posts"})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert [item["id"] for item in data["posts"]] == [search_seed["post_id"]]
    assert data["total"] == 1
    for item_type in ("tags", "users", "groups", "comments"):
        assert data[item_type] == []


@pytest.mark.asyncio
async def test_search_by_type_tags(client: AsyncClient, search_seed):
    """按类型搜索标签：仅 tags 有结果"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "tags"})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert [item["id"] for item in data["tags"]] == [search_seed["tag_id"]]
    assert data["total"] == 1
    for item_type in ("posts", "users", "groups", "comments"):
        assert data[item_type] == []


@pytest.mark.asyncio
async def test_search_by_type_users(client: AsyncClient, search_seed):
    """按类型搜索用户：仅 users 有结果（按 display_name 命中）"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "users"})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert [item["id"] for item in data["users"]] == [search_seed["user_id"]]
    assert data["total"] == 1
    for item_type in ("posts", "tags", "groups", "comments"):
        assert data[item_type] == []


@pytest.mark.asyncio
async def test_search_by_type_groups(client: AsyncClient, search_seed):
    """按类型搜索分组：仅 groups 有结果"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "groups"})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert [item["id"] for item in data["groups"]] == [search_seed["group_id"]]
    assert data["total"] == 1
    for item_type in ("posts", "tags", "users", "comments"):
        assert data[item_type] == []


@pytest.mark.asyncio
async def test_search_by_type_comments(client: AsyncClient, search_seed):
    """按类型搜索评论：仅 comments 有结果（已发布文章下的未删除评论）"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "comments"})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert [item["id"] for item in data["comments"]] == [search_seed["comment_id"]]
    assert data["total"] == 1
    for item_type in ("posts", "tags", "users", "groups"):
        assert data[item_type] == []


@pytest.mark.asyncio
async def test_search_invalid_type(client: AsyncClient):
    """无效的搜索类型 → 400"""
    response = await client.get("/api/search/", params={"q": "test", "type": "invalid"})
    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.text
    assert "无效的搜索类型" in response.json()["detail"]


@pytest.mark.asyncio
async def test_search_with_pagination(client: AsyncClient, search_seed):
    """搜索分页：limit/offset 合法值与越界校验"""
    token = search_seed["token"]
    response = await client.get(
        "/api/search/", params={"q": token, "limit": 5, "offset": 0}
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert "total" in data

    for params in (
        {"q": token, "limit": 0},
        {"q": token, "limit": 101},
        {"q": token, "offset": -1},
    ):
        bad = await client.get("/api/search/", params=params)
        assert bad.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, (params, bad.text)


@pytest.mark.asyncio
async def test_search_suggest(client: AsyncClient, search_seed):
    """搜索建议：返回 200 且建议为含 text/type 的列表"""
    token = search_seed["token"]
    response = await client.get("/api/search/suggest", params={"q": token[-8:]})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert "suggestions" in data and isinstance(data["suggestions"], list)
    for item in data["suggestions"]:
        assert isinstance(item, dict)
        assert "text" in item and "type" in item


@pytest.mark.asyncio
async def test_search_suggest_empty(client: AsyncClient):
    """空关键词搜索建议 → 422（min_length=1）"""
    response = await client.get("/api/search/suggest", params={"q": ""})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_search_long_query(client: AsyncClient):
    """超长关键词搜索 → 422"""
    long_query = "a" * 101
    response = await client.get("/api/search/", params={"q": long_query})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_search_special_characters(client: AsyncClient):
    """特殊字符搜索不报错（LIKE 通配符按字面处理或匹配均可，返回 200 结构）"""
    for query in ["test%20query", "test+query", "test%", "test_query"]:
        response = await client.get("/api/search/", params={"q": query})
        assert response.status_code == status.HTTP_200_OK, (query, response.text)
        _expect_result_shape(response.json())


@pytest.mark.asyncio
async def test_search_case_insensitive(client: AsyncClient, search_seed):
    """搜索不区分大小写（ILIKE/LIKE）"""
    token = search_seed["token"]
    upper = await client.get("/api/search/", params={"q": token.upper(), "type": "posts"})
    lower = await client.get("/api/search/", params={"q": token.lower(), "type": "posts"})
    mixed = await client.get(
        "/api/search/", params={"q": token.capitalize(), "type": "posts"}
    )
    for response in (upper, lower, mixed):
        assert response.status_code == status.HTTP_200_OK, response.text
    assert upper.json()["posts"][0]["id"] == search_seed["post_id"]
    assert lower.json()["posts"][0]["id"] == search_seed["post_id"]
    assert mixed.json()["posts"][0]["id"] == search_seed["post_id"]
    assert upper.json()["total"] == lower.json()["total"] == mixed.json()["total"] == 1


@pytest.mark.asyncio
async def test_search_all_types_structure(client: AsyncClient, search_seed):
    """type=all 返回结构与各类型字段完整，total 与各类型合计自洽"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "all"})
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    _expect_result_shape(data)
    assert data["total"] == sum(len(data[item_type]) for item_type in SEARCH_TYPES)
    assert data["total"] >= 5


@pytest.mark.asyncio
async def test_search_post_item_structure(client: AsyncClient, search_seed):
    """搜索结果中文章项字段结构"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "posts"})
    assert response.status_code == status.HTTP_200_OK, response.text
    posts = response.json()["posts"]
    assert len(posts) == 1
    post = posts[0]
    for field in (
        "id", "title", "slug", "status", "introduction", "author_id",
        "author_name", "author_username", "author_type", "tags",
        "view_count", "like_count", "created_at",
    ):
        assert field in post, f"文章搜索结果缺少字段 {field}"
    assert post["status"] == "published"
    assert post["author_name"] == "NoToken Author"


@pytest.mark.asyncio
async def test_search_user_item_structure(client: AsyncClient, search_seed):
    """搜索结果中用户项字段结构"""
    token = search_seed["token"]
    response = await client.get("/api/search/", params={"q": token, "type": "users"})
    assert response.status_code == status.HTTP_200_OK, response.text
    users = response.json()["users"]
    assert len(users) == 1
    user = users[0]
    for field in ("id", "username", "display_name", "user_type", "created_at"):
        assert field in user, f"用户搜索结果缺少字段 {field}"
    assert user["user_type"] == "user"
