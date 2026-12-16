import uuid

import pytest
import pytest_asyncio
from fastapi import status
from httpx import AsyncClient

from app.db_manager import db_manager
from app.utils.security import get_password_hash


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _create_user(prefix: str, *, is_superuser: bool = False):
    username = _name(prefix).replace("-", "_")
    password = "visibility_pass_2026"
    created = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(password),
            "is_active": True,
            "is_superuser": is_superuser,
            "user_type": "user",
        },
    )
    assert created.get("success"), created
    return created["data"]["id"], username, password


async def _login(client: AsyncClient, username: str, password: str) -> dict:
    response = await client.post(
        "/api/auth/token",
        data={"username": username, "password": password},
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest_asyncio.fixture
async def accounts(client: AsyncClient):
    specs = [
        ("visibility_author", False),
        ("visibility_other", False),
        ("visibility_admin", True),
    ]
    created = []
    for prefix, is_superuser in specs:
        user_id, username, password = await _create_user(prefix, is_superuser=is_superuser)
        created.append(
            {
                "id": user_id,
                "headers": await _login(client, username, password),
            }
        )
    try:
        yield {
            "author": created[0],
            "other": created[1],
            "admin": created[2],
        }
    finally:
        for item in created:
            await db_manager.db.delete("users", item["id"])


@pytest_asyncio.fixture
async def post_factory(client: AsyncClient, accounts):
    created_ids = []

    async def _create(status_value: str) -> dict:
        response = await client.post(
            "/api/posts/",
            json={
                "title": _name("可见性测试文章"),
                "content": "visibility test content",
                "status": status_value,
            },
            headers=accounts["author"]["headers"],
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        body = response.json()
        created_ids.append(body["id"])
        return body

    try:
        yield _create
    finally:
        for post_id in created_ids:
            await db_manager.db.delete("posts", post_id)


@pytest.mark.asyncio
async def test_public_list_only_returns_published(client: AsyncClient, accounts, post_factory):
    draft = await post_factory("draft")
    archived = await post_factory("archived")
    published = await post_factory("published")

    cases = [
        ({}, None),
        ({"status": "draft"}, None),
        ({"status": ""}, None),
        ({"status": "draft"}, accounts["other"]["headers"]),
        ({"status": ""}, accounts["other"]["headers"]),
        ({"status": "archived"}, accounts["other"]["headers"]),
    ]
    for params, headers in cases:
        response = await client.get(
            "/api/posts/",
            params={"limit": 100, **params},
            headers=headers,
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        body = response.json()
        ids = [item["id"] for item in body["items"]]
        assert draft["id"] not in ids
        assert archived["id"] not in ids
        assert published["id"] in ids
        assert all(item["status"] == "published" for item in body["items"])
        assert body["total"] >= 1

    admin = await client.get(
        "/api/posts/",
        params={"status": "draft", "limit": 100},
        headers=accounts["admin"]["headers"],
    )
    assert admin.status_code == status.HTTP_200_OK, admin.text
    assert draft["id"] in [item["id"] for item in admin.json()["items"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_value", ["draft", "archived"])
async def test_unpublished_detail_visibility(
    client: AsyncClient, accounts, post_factory, status_value
):
    post = await post_factory(status_value)
    path = f"/api/posts/{post['id']}"

    missing = await client.get(f"/api/posts/{uuid.uuid4()}")
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text

    anonymous = await client.get(path)
    assert anonymous.status_code == status.HTTP_404_NOT_FOUND, anonymous.text
    assert anonymous.json() == missing.json()

    other = await client.get(path, headers=accounts["other"]["headers"])
    assert other.status_code == status.HTTP_404_NOT_FOUND, other.text
    assert other.json() == missing.json()

    author = await client.get(path, headers=accounts["author"]["headers"])
    assert author.status_code == status.HTTP_200_OK, author.text
    assert author.json()["id"] == post["id"]

    admin = await client.get(path, headers=accounts["admin"]["headers"])
    assert admin.status_code == status.HTTP_200_OK, admin.text
    assert admin.json()["id"] == post["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_value", ["draft", "archived"])
async def test_unpublished_slug_visibility(
    client: AsyncClient, accounts, post_factory, status_value
):
    post = await post_factory(status_value)
    assert post["slug"]
    path = f"/api/posts/slug/{post['slug']}"

    missing = await client.get(f"/api/posts/slug/{uuid.uuid4().hex}")
    assert missing.status_code == status.HTTP_404_NOT_FOUND, missing.text

    anonymous = await client.get(path)
    assert anonymous.status_code == status.HTTP_404_NOT_FOUND, anonymous.text
    assert anonymous.json() == missing.json()

    other = await client.get(path, headers=accounts["other"]["headers"])
    assert other.status_code == status.HTTP_404_NOT_FOUND, other.text
    assert other.json() == missing.json()

    author = await client.get(path, headers=accounts["author"]["headers"])
    assert author.status_code == status.HTTP_200_OK, author.text
    assert author.json()["id"] == post["id"]

    admin = await client.get(path, headers=accounts["admin"]["headers"])
    assert admin.status_code == status.HTTP_200_OK, admin.text
    assert admin.json()["id"] == post["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_value", ["draft", "archived"])
async def test_unpublished_read_does_not_increment_view_count(
    client: AsyncClient, accounts, post_factory, status_value
):
    post = await post_factory(status_value)
    for _ in range(2):
        response = await client.get(
            f"/api/posts/{post['id']}", headers=accounts["author"]["headers"]
        )
        assert response.status_code == status.HTTP_200_OK, response.text
    by_slug = await client.get(
        f"/api/posts/slug/{post['slug']}", headers=accounts["author"]["headers"]
    )
    assert by_slug.status_code == status.HTTP_200_OK, by_slug.text

    stored = await db_manager.db.get("posts", post["id"])
    assert stored.get("success"), stored
    assert stored["data"]["view_count"] == 0


@pytest.mark.asyncio
async def test_published_post_stays_public_and_counted(client: AsyncClient, post_factory):
    post = await post_factory("published")

    listed = await client.get("/api/posts/", params={"limit": 100})
    assert listed.status_code == status.HTTP_200_OK, listed.text
    assert post["id"] in [item["id"] for item in listed.json()["items"]]

    detail = await client.get(f"/api/posts/{post['id']}")
    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert detail.json()["id"] == post["id"]

    by_slug = await client.get(f"/api/posts/slug/{post['slug']}")
    assert by_slug.status_code == status.HTTP_200_OK, by_slug.text
    assert by_slug.json()["id"] == post["id"]

    stored = await db_manager.db.get("posts", post["id"])
    assert stored.get("success"), stored
    assert stored["data"]["view_count"] == 2


@pytest.mark.asyncio
async def test_author_can_list_own_draft_via_my(client: AsyncClient, accounts, post_factory):
    draft = await post_factory("draft")

    response = await client.get(
        "/api/posts/my",
        params={"limit": 100},
        headers=accounts["author"]["headers"],
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    assert draft["id"] in [item["id"] for item in response.json()["items"]]


@pytest.mark.asyncio
async def test_count_forces_published_for_anonymous_and_regular_users(
    client: AsyncClient, accounts, post_factory
):
    await post_factory("published")
    await post_factory("published")
    await post_factory("draft")
    probe_status = f"probe_{uuid.uuid4().hex[:8]}"
    # 非白名单状态已被写入接口拒绝（422），这里直接写库模拟历史脏数据，
    # 验证公开计数仍只统计 published（不因未知状态泄露或破坏）
    probe_id = str(uuid.uuid4())
    probe_inserted = await db_manager.db.insert("posts", {
        "id": probe_id,
        "title": _name("可见性探针文章"),
        "slug": f"probe-{uuid.uuid4().hex[:8]}",
        "content": "probe",
        "status": probe_status,
        "author_id": accounts["author"]["id"],
    })
    assert probe_inserted.get("success"), probe_inserted

    try:
        baseline = await client.get("/api/posts/count")
        assert baseline.status_code == status.HTTP_200_OK, baseline.text
        published_total = baseline.json()["count"]
        assert published_total >= 2

        for headers in (None, accounts["other"]["headers"]):
            for params in ({"status": "draft"}, {"status": ""}, {"status": probe_status}):
                response = await client.get("/api/posts/count", params=params, headers=headers)
                assert response.status_code == status.HTTP_200_OK, response.text
                assert response.json()["count"] == published_total

        admin = await client.get(
            "/api/posts/count",
            params={"status": "draft"},
            headers=accounts["admin"]["headers"],
        )
        assert admin.status_code == status.HTTP_200_OK, admin.text
        assert admin.json()["count"] >= 1
    finally:
        await db_manager.db.delete("posts", probe_id)
