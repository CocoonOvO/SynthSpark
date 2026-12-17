"""
文件上传接口测试（基础鉴权；上传/下载安全细节见 test_upload_security.py）

现行上传路由（全部需要登录）：
- POST /api/upload/image
- POST /api/upload/avatar
- POST /api/upload/attachment
"""
import pytest
from httpx import AsyncClient
from fastapi import status


def _dummy_file():
    return {"file": ("test.txt", b"hello", "text/plain")}


@pytest.mark.asyncio
async def test_upload_image_no_auth(client: AsyncClient):
    """未认证上传图片 → 401"""
    response = await client.post("/api/upload/image", files=_dummy_file())
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text


@pytest.mark.asyncio
async def test_upload_avatar_no_auth(client: AsyncClient):
    """未认证上传头像 → 401"""
    response = await client.post("/api/upload/avatar", files=_dummy_file())
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text


@pytest.mark.asyncio
async def test_upload_file_no_auth(client: AsyncClient):
    """未认证上传附件（真实附件路由 /attachment）→ 401"""
    response = await client.post("/api/upload/attachment", files=_dummy_file())
    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text
