"""FE-02 最小后端支持回归：PostListItem.group_id 与 /api/posts/my 的 group_id 过滤/分页 total。"""
import uuid

import pytest
import pytest_asyncio
from fastapi import status
from httpx import AsyncClient

from app.db_manager import db_manager
from app.utils.security import create_access_token


def _name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@pytest_asyncio.fixture
async def poster(client: AsyncClient):
    username = _name("fe02_author")
    created = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": "not-used-in-tests",
            "is_active": True,
            "is_superuser": False,
            "user_type": "user",
        },
    )
    assert created.get("success"), created
    user_id = str(created["data"]["id"])
    token = create_access_token(
        {"sub": user_id, "username": username, "type": "access", "token_version": 0}
    )
    headers = {"Authorization": f"Bearer {token}"}
    made_groups: list[str] = []
    made_posts: list[str] = []

    async def create_group(label: str) -> dict:
        response = await client.post(
            "/api/groups/", json={"name": _name(label)}, headers=headers
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        body = response.json()
        made_groups.append(body["id"])
        return body

    async def create_post(title: str, *, post_status: str, group_id: str | None = None) -> dict:
        response = await client.post(
            "/api/posts/",
            json={
                "title": title,
                "content": "fe02 test content",
                "status": post_status,
                "group_id": group_id,
            },
            headers=headers,
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        body = response.json()
        made_posts.append(body["id"])
        return body

    try:
        yield {
            "user_id": user_id,
            "headers": headers,
            "create_group": create_group,
            "create_post": create_post,
        }
    finally:
        for post_id in made_posts:
            await db_manager.db.delete("posts", post_id)
        for group_id in made_groups:
            await db_manager.db.delete("groups", group_id)
        await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_list_items_include_group_id(client: AsyncClient, poster):
    g1 = await poster["create_group"]("fe02_g1")
    g2 = await poster["create_group"]("fe02_g2")
    p1 = await poster["create_post"]("g1 已发布", post_status="published", group_id=g1["id"])
    p2 = await poster["create_post"]("g2 已发布", post_status="published", group_id=g2["id"])
    p3 = await poster["create_post"]("g1 草稿", post_status="draft", group_id=g1["id"])

    filtered = await client.get("/api/posts/", params={"group_id": g1["id"], "limit": 100})
    assert filtered.status_code == status.HTTP_200_OK, filtered.text
    body = filtered.json()
    assert body["total"] >= 1
    hit = next(item for item in body["items"] if item["id"] == p1["id"])
    assert hit["group_id"] == g1["id"]
    assert hit["group_name"] == g1["name"]
    assert p3["id"] not in [item["id"] for item in body["items"]]

    listed = await client.get("/api/posts/", params={"limit": 100})
    assert listed.status_code == status.HTTP_200_OK, listed.text
    items = {item["id"]: item for item in listed.json()["items"]}
    assert items[p1["id"]]["group_id"] == g1["id"]
    assert items[p2["id"]]["group_id"] == g2["id"]
    assert all("group_id" in item for item in listed.json()["items"])


@pytest.mark.asyncio
async def test_my_posts_group_id_filter_totals_and_pagination(client: AsyncClient, poster):
    g1 = await poster["create_group"]("fe02_my_g1")
    g2 = await poster["create_group"]("fe02_my_g2")
    pub1 = await poster["create_post"]("g1 发布一", post_status="published", group_id=g1["id"])
    pub2 = await poster["create_post"]("g1 发布二", post_status="published", group_id=g1["id"])
    pub3 = await poster["create_post"]("g2 发布", post_status="published", group_id=g2["id"])
    draft1 = await poster["create_post"]("g1 草稿", post_status="draft", group_id=g1["id"])
    draft2 = await poster["create_post"]("g2 草稿", post_status="draft", group_id=g2["id"])
    headers = poster["headers"]

    all_my = await client.get("/api/posts/my", params={"limit": 100}, headers=headers)
    assert all_my.status_code == status.HTTP_200_OK, all_my.text
    assert all_my.json()["total"] == 5
    assert [item["id"] for item in all_my.json()["items"]].count(pub1["id"]) == 1
    assert all(item["group_id"] for item in all_my.json()["items"])

    g1_posts = await client.get(
        "/api/posts/my", params={"group_id": g1["id"], "limit": 100}, headers=headers
    )
    assert g1_posts.status_code == status.HTTP_200_OK, g1_posts.text
    body = g1_posts.json()
    assert body["total"] == 3
    assert {item["id"] for item in body["items"]} == {pub1["id"], pub2["id"], draft1["id"]}
    assert all(item["group_id"] == g1["id"] for item in body["items"])

    draft_g1 = await client.get(
        "/api/posts/my",
        params={"group_id": g1["id"], "status": "draft", "limit": 100},
        headers=headers,
    )
    assert draft_g1.status_code == status.HTTP_200_OK, draft_g1.text
    assert draft_g1.json()["total"] == 1
    assert [item["id"] for item in draft_g1.json()["items"]] == [draft1["id"]]

    pub_g2 = await client.get(
        "/api/posts/my",
        params={"group_id": g2["id"], "status": "published", "limit": 100},
        headers=headers,
    )
    assert pub_g2.status_code == status.HTTP_200_OK, pub_g2.text
    assert pub_g2.json()["total"] == 1
    assert [item["id"] for item in pub_g2.json()["items"]] == [pub3["id"]]

    seen: list[str] = []
    for skip in (0, 1, 2):
        page = await client.get(
            "/api/posts/my",
            params={"group_id": g1["id"], "limit": 1, "skip": skip},
            headers=headers,
        )
        assert page.status_code == status.HTTP_200_OK, page.text
        payload = page.json()
        assert payload["total"] == 3
        assert len(payload["items"]) == 1
        seen.append(payload["items"][0]["id"])
    assert set(seen) == {pub1["id"], pub2["id"], draft1["id"]}

    exhausted = await client.get(
        "/api/posts/my",
        params={"group_id": g1["id"], "limit": 1, "skip": 3},
        headers=headers,
    )
    assert exhausted.status_code == status.HTTP_200_OK
    assert exhausted.json()["items"] == []
    assert exhausted.json()["total"] == 3

    unknown = await client.get(
        "/api/posts/my",
        params={"group_id": "00000000-0000-0000-0000-000000000000"},
        headers=headers,
    )
    assert unknown.status_code == status.HTTP_200_OK
    assert unknown.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_my_posts_group_id_validation_and_auth(client: AsyncClient, poster):
    for bad in ("1", "not-a-uuid", "99999"):
        response = await client.get(
            "/api/posts/my", params={"group_id": bad}, headers=poster["headers"]
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, (bad, response.text)

    anonymous = await client.get(
        "/api/posts/my",
        params={"group_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert anonymous.status_code == status.HTTP_401_UNAUTHORIZED
