"""
外链管理接口测试

测试 /api/links/* 相关接口：
- 公开列表
- 增删改需要超管权限
- URL 校验（绝对链接 / 站内相对路径）
"""
import pytest
from httpx import AsyncClient
from fastapi import status
from pydantic import ValidationError

from app.models.link import ExternalLinkCreate


# ═══════════════ URL 校验（模型层） ═══════════════

@pytest.mark.parametrize("url", [
    "https://example.com",
    "http://localhost:8002/api/services/fortune-draw/",
    "/api/services/fortune-draw/",
    "/about",
])
def test_link_url_valid(url: str):
    """合法 URL：绝对链接与站内相对路径都应通过"""
    link = ExternalLinkCreate(name="测试", url=url)
    assert link.url == url


@pytest.mark.parametrize("url", [
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "file:///etc/passwd",
    "//evil.com",
    "evil.com",
])
def test_link_url_invalid(url: str):
    """非法 URL：危险协议、协议相对地址、无协议地址都应被拒绝"""
    with pytest.raises(ValidationError):
        ExternalLinkCreate(name="测试", url=url)


# ═══════════════ 接口层 ═══════════════


@pytest.mark.asyncio
async def test_list_links_public(client: AsyncClient):
    """测试公开获取外链列表（真实 200 列表契约）"""
    response = await client.get("/api/links/")
    assert response.status_code == status.HTTP_200_OK, response.text
    assert isinstance(response.json(), list)


@pytest.mark.asyncio
async def test_create_link_no_auth(client: AsyncClient):
    """测试未认证创建外链"""
    response = await client.post(
        "/api/links/",
        json={"name": "测试链接", "url": "https://example.com"}
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_create_link_invalid_url(client: AsyncClient, account_factory):
    """测试非法URL（非http/https）被模型校验拒绝（超管鉴权通过后精确 422）"""
    superuser = await account_factory(is_superuser=True, prefix="link_admin")
    response = await client.post(
        "/api/links/",
        json={"name": "危险链接", "url": "javascript:alert(1)"},
        headers=superuser["headers"],
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


@pytest.mark.asyncio
async def test_update_link_no_auth(client: AsyncClient):
    """测试未认证更新外链"""
    response = await client.put(
        "/api/links/some-id",
        json={"name": "更新链接", "url": "https://example.com"}
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_delete_link_no_auth(client: AsyncClient):
    """测试未认证删除外链"""
    response = await client.delete("/api/links/some-id")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
