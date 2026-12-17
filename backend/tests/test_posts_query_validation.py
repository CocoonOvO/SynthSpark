"""
文章列表查询参数校验回归测试

背景（2026-10-22 线上实测的两条确定性 500）：
- `/api/posts/?group_id=1` → 500。`group_id` 原本声明为 `Optional[str]`，
  而库里是 UUID 列，字符串落进 `WHERE group_id = $1` 后 asyncpg 抛
  DataError（`invalid UUID '1'`）→ 500。`author_id` 同型，`/api/posts/count` 同型。
- `/api/posts/?sort_by=xxx` → 500。`sort_by` 原本是自由字符串，被直接拼进
  `ORDER BY`，非法列名变成 asyncpg 的 UndefinedColumnError → 500，
  同时也是一条拼接面。

现在的口径与 `limit` 一致：两类取值都在**进入业务逻辑之前**由 FastAPI
校验成 422；合法取值则返回真实 200 分页/计数结果。
"""
import pytest
from httpx import AsyncClient
from fastapi import status

POSTS = "/api/posts/"
COUNT = "/api/posts/count"

# 合法 UUID，但库里不存在：业务上应正常返回空结果，而不是 500
UNKNOWN_UUID = "00000000-0000-0000-0000-000000000000"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "group_id=1",              # 报告里最典型的一条
        "group_id=0",              # 越界值
        "group_id=-1",             # 负数
        "group_id=99999",          # 不存在
        "author_id=1",             # 同型的作者筛选
    ],
)
async def test_list_posts_rejects_non_uuid_filter(client: AsyncClient, query: str):
    """非 UUID 的 group_id / author_id 必须 422，不能落到下游变成 500"""
    response = await client.get(f"{POSTS}?limit=20&{query}")
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "sort_by=",
        "sort_by=xxx",                              # 不存在的列
        "sort_by=id",                               # 真实列，但不在允许集合内
        "sort_by=updated_at DESC; SELECT 1/0",      # 拼接尝试
        "sort_by='",                                # 引号
        "sort_by=updated_at--",
    ],
)
async def test_list_posts_rejects_sort_by_out_of_whitelist(client: AsyncClient, query: str):
    """sort_by 只接受白名单里的排序字段，其余一律 422"""
    response = await client.get(f"{POSTS}?limit=20&{query}")
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sort_by",
    ["updated_at", "created_at", "published_at", "view_count", "like_count"],
)
async def test_list_posts_accepts_whitelisted_sort_by(client: AsyncClient, sort_by: str):
    """白名单内的排序字段通过参数校验并返回 200 分页结果"""
    response = await client.get(f"{POSTS}?limit=1&sort_by={sort_by}")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert isinstance(data.get("items"), list) and isinstance(data.get("total"), int)


@pytest.mark.asyncio
async def test_list_posts_accepts_valid_uuid_filter(client: AsyncClient):
    """合法 UUID 的 group_id / author_id 通过校验；不存在的 UUID 返回空结果 200"""
    for key in ("group_id", "author_id"):
        response = await client.get(f"{POSTS}?limit=1&{key}={UNKNOWN_UUID}")
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["items"] == [] and data["total"] == 0


@pytest.mark.asyncio
async def test_count_posts_rejects_non_uuid_group_id(client: AsyncClient):
    """/api/posts/count 的 group_id 与列表接口同一口径"""
    assert (await client.get(f"{COUNT}?group_id=1")).status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert (await client.get(f"{COUNT}?group_id=abc")).status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_count_posts_accepts_valid_uuid_group_id(client: AsyncClient):
    """count 接口合法 UUID 取值通过校验，不存在的分组计数为 0"""
    response = await client.get(f"{COUNT}?group_id={UNKNOWN_UUID}")
    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json() == {"count": 0}
