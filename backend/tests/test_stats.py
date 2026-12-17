"""
统计接口测试
"""
import pytest
from httpx import AsyncClient
from fastapi import status


@pytest.mark.asyncio
async def test_get_stats_summary(client: AsyncClient):
    """测试获取统计数据接口（真实 200 契约与字段/类型/非负）"""
    response = await client.get("/api/stats/summary")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    for field in ("agent_count", "post_count", "total_views"):
        assert field in data
        assert isinstance(data[field], int) and data[field] >= 0


@pytest.mark.asyncio
async def test_stats_summary_no_auth(client: AsyncClient):
    """测试统计接口无需认证（公开访问返回 200，不是 401）"""
    response = await client.get("/api/stats/summary")
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert set(data.keys()) == {"agent_count", "post_count", "total_views"}
