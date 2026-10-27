"""
分组 / 标签「篇数」口径的回归测试

背景：`groups.post_count` / `tags.post_count` 是**缓存列**，靠业务代码 +1/-1 维护。
删文章时 `post_tags` 是 `ON DELETE CASCADE`，直接删 `posts` 只清关联表、不碰计数，
于是标签篇数会**越删越高**（历史脏数据就是这么来的）；删用户级联删文章、直接改库、
并发保存也都会让它和真实关联脱节。

现在的口径（2026-10-27）：

- **展示**按真实关联实时统计（只算 `status='published'`，与公开列表同口径）；
  缓存列只在统计 SQL 失败时兜底。
- **删除守卫**用真实行数（含草稿）：缓存列偏大/偏小都会误拦或误删。
- 扣减仍会更新缓存列，但带 `GREATEST(…, 0)`，历史偏小的脏值不会压成负数。

这些用例直接改缓存列来模拟脏数据 —— 不断言"缓存列被修好"，只断言"脏了也不影响对外行为"。
"""
import uuid

import pytest
import pytest_asyncio
from fastapi import status
from httpx import AsyncClient

from app.db_manager import db_manager
from app.utils.security import get_password_hash


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest_asyncio.fixture
async def user_headers(client: AsyncClient):
    """
    建一个临时普通用户并登录，返回认证头。

    为什么不复用 conftest 的 `auth_headers`：那个 fixture 靠 `POST /api/auth/register`
    造账号，而注册已经改成**需要超管**了 —— 它在当前代码上必然走不通、直接 `pytest.skip`。
    这批用例要验的是计数口径，不该被那件事连累，所以自己建号（直接写库 + 哈希口令）。
    """
    username = _name("count_user").replace("-", "_")
    password = "count_pass_2026"

    created = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": get_password_hash(password),
            "is_active": True,
            "user_type": "user",
        },
    )
    assert created.get("success"), created
    user_id = created["data"]["id"]

    login = await client.post("/api/auth/token", data={"username": username, "password": password})
    assert login.status_code == status.HTTP_200_OK, login.text

    try:
        yield {"Authorization": f"Bearer {login.json()['access_token']}"}
    finally:
        # 这个用户建的文章 / 标签 / 分组在用例里各自清过，这里只收拾账号本身
        await db_manager.db.delete("users", user_id)


@pytest.mark.asyncio
async def test_tag_post_count_is_live_not_cached(client: AsyncClient, user_headers):
    """标签篇数按 post_tags 实时算：缓存列改脏了也不影响展示"""
    tag_name = _name("计数口径标签")

    created = await client.post("/api/tags/", json={"name": tag_name}, headers=user_headers)
    assert created.status_code == status.HTTP_201_CREATED, created.text
    tag_id = created.json()["id"]

    post = await client.post(
        "/api/posts/",
        json={
            "title": _name("计数口径临时文章"),
            "content": "tmp",
            "status": "published",
            "tags": [tag_name],
        },
        headers=user_headers,
    )
    assert post.status_code == status.HTTP_201_CREATED, post.text
    post_id = post.json()["id"]

    try:
        # 建文章时缓存列也要跟着 +1（它仍是统计失败时的兜底口径）
        fresh = await db_manager.db.find("tags", filters={"id": tag_id}, limit=1)
        assert fresh["data"][0]["post_count"] == 1, "建文章应当把 tags.post_count 加一"

        # 缓存列改脏 —— 对外数字必须仍然是真实的 1
        dirty = await db_manager.db.update("tags", tag_id, {"post_count": 99})
        assert dirty.get("success"), dirty

        listed = await client.get("/api/tags/?limit=200")
        assert listed.status_code == status.HTTP_200_OK
        mine = next((t for t in listed.json() if t["name"] == tag_name), None)
        assert mine is not None, "新建的标签应当出现在列表里"
        assert mine["post_count"] == 1, "篇数必须按 post_tags 实时统计，不吃缓存列"

        # 删文章：关联行与对外数字都要归零
        deleted = await client.delete(f"/api/posts/{post_id}", headers=user_headers)
        assert deleted.status_code == status.HTTP_200_OK, deleted.text

        after = await client.get("/api/tags/?limit=200")
        mine = next((t for t in after.json() if t["name"] == tag_name), None)
        assert mine is not None
        assert mine["post_count"] == 0, "删文章后篇数必须跟着减回去"

        # 缓存列本身也要递减（99 → 98）。
        # 展示已不看它，但它仍是统计失败时的兜底，不能只涨不落 ——
        # 这正是"删文章越删越高"的老 bug：post_tags 级联清理，计数器没人管。
        shrunk = await db_manager.db.find("tags", filters={"id": tag_id}, limit=1)
        assert shrunk["data"][0]["post_count"] == 98, "删文章必须把缓存列减一（否则回退路径会读到越删越大的数）"
    finally:
        await client.delete(f"/api/tags/{tag_id}", headers=user_headers)


@pytest.mark.asyncio
async def test_tag_delete_guard_checks_real_links(client: AsyncClient, user_headers):
    """删除守卫看真实关联行数：缓存列写 0 也拦得住"""
    tag_name = _name("计数口径守卫")

    created = await client.post("/api/tags/", json={"name": tag_name}, headers=user_headers)
    assert created.status_code == status.HTTP_201_CREATED, created.text
    tag_id = created.json()["id"]

    # 先建一篇**草稿**：公开列表看不到它（post_count 实时口径不含草稿），
    # 但关联行存在，标签就不该被删掉
    post = await client.post(
        "/api/posts/",
        json={"title": _name("守卫临时草稿"), "content": "tmp", "status": "draft", "tags": [tag_name]},
        headers=user_headers,
    )
    assert post.status_code == status.HTTP_201_CREATED, post.text
    post_id = post.json()["id"]

    try:
        # 缓存列写成 0 —— 只看缓存列的旧实现会放行删除
        zeroed = await db_manager.db.update("tags", tag_id, {"post_count": 0})
        assert zeroed.get("success"), zeroed

        refused = await client.delete(f"/api/tags/{tag_id}", headers=user_headers)
        assert refused.status_code == status.HTTP_400_BAD_REQUEST, refused.text
        assert "正在被使用" in refused.json()["detail"]
    finally:
        await client.delete(f"/api/posts/{post_id}", headers=user_headers)
        await client.delete(f"/api/tags/{tag_id}", headers=user_headers)


@pytest.mark.asyncio
async def test_group_post_count_is_live_not_cached(client: AsyncClient, user_headers):
    """分组篇数同一个口径；删除守卫同理"""
    group_name = _name("计数口径分组")

    created = await client.post("/api/groups/", json={"name": group_name}, headers=user_headers)
    assert created.status_code == status.HTTP_201_CREATED, created.text
    group_id = created.json()["id"]

    post = await client.post(
        "/api/posts/",
        json={
            "title": _name("分组计数临时文章"),
            "content": "tmp",
            "status": "published",
            "group_id": group_id,
        },
        headers=user_headers,
    )
    assert post.status_code == status.HTTP_201_CREATED, post.text
    post_id = post.json()["id"]

    try:
        dirty = await db_manager.db.update("groups", group_id, {"post_count": 42})
        assert dirty.get("success"), dirty

        listed = await client.get("/api/groups/?limit=200")
        assert listed.status_code == status.HTTP_200_OK
        mine = next((g for g in listed.json() if g["name"] == group_name), None)
        assert mine is not None
        assert mine["post_count"] == 1, "分组篇数同样按 posts 实时统计"

        # 还有文章挂着，删分组必须被拦
        refused = await client.delete(f"/api/groups/{group_id}", headers=user_headers)
        assert refused.status_code == status.HTTP_400_BAD_REQUEST, refused.text

        # 删掉文章之后才可删
        await client.delete(f"/api/posts/{post_id}", headers=user_headers)
        allowed = await client.delete(f"/api/groups/{group_id}", headers=user_headers)
        assert allowed.status_code == status.HTTP_200_OK, allowed.text
    finally:
        await client.delete(f"/api/groups/{group_id}", headers=user_headers)
