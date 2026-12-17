"""内置点阵头像服务：写接口 4KB 请求体上限与读取不受限回归测试（ASGI 直连，无需启动 8002）。"""
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.routers.auth import get_current_active_user
from app.services.builtin import avatar
from app.utils.files import BodyTooLargeError, read_request_body_limited

ROWS = "01234567" * 32
BASE_URL = "/api/services/avatar/"


def _valid_body(target_size: int | None = None) -> bytes:
    raw = json.dumps({"rows": ROWS}).encode("utf-8")
    if target_size is None:
        return raw
    assert target_size >= len(raw)
    return raw + b" " * (target_size - len(raw))


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(avatar.router, prefix="/api/services/avatar")
    return app


@pytest_asyncio.fixture
async def avatar_env(tmp_path, monkeypatch):
    store = tmp_path / "avatars.local.json"
    monkeypatch.setenv("AVATAR_STORE_FILE", str(store))
    return store


@pytest_asyncio.fixture
async def avatar_client(avatar_env):
    app = _make_app()
    user = SimpleNamespace(id="avatar-user-id", username="avatar_user", is_active=True, is_superuser=False)
    app.dependency_overrides[get_current_active_user] = lambda: user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


@pytest.mark.asyncio
async def test_avatar_write_requires_auth_but_read_is_public(avatar_env):
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        listed = await ac.get(BASE_URL)
        assert listed.status_code == 200
        assert listed.json()["avatars"] == {}

        denied = await ac.post(BASE_URL, content=_valid_body())
        assert denied.status_code == 401
        assert not avatar_env.exists()


@pytest.mark.asyncio
async def test_avatar_post_saves_and_reads(avatar_client, avatar_env):
    saved = await avatar_client.post(BASE_URL, content=_valid_body())
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["username"] == "avatar_user"
    assert body["rows"] == [ROWS[i * 16 : (i + 1) * 16] for i in range(16)]
    assert avatar_env.exists()

    listed = await avatar_client.get(BASE_URL)
    assert listed.status_code == 200
    assert listed.json()["avatars"]["avatar_user"]["rows"] == body["rows"]

    single = await avatar_client.get(f"{BASE_URL}avatar_user")
    assert single.status_code == 200
    assert single.json()["username"] == "avatar_user"


@pytest.mark.asyncio
async def test_avatar_body_limit_exact_4kb_allowed_and_over_rejected(avatar_client, avatar_env):
    assert avatar.MAX_BODY_BYTES == 4096

    exact = await avatar_client.post(BASE_URL, content=_valid_body(avatar.MAX_BODY_BYTES))
    assert exact.status_code == 200, exact.text
    snapshot = avatar_env.read_bytes()

    over_one = await avatar_client.post(BASE_URL, content=_valid_body(avatar.MAX_BODY_BYTES + 1))
    assert over_one.status_code == 413, over_one.text
    detail = over_one.json()["detail"]
    assert "超过限制" in detail and str(avatar.MAX_BODY_BYTES) in detail
    assert avatar_env.read_bytes() == snapshot

    huge = await avatar_client.post(BASE_URL, content=_valid_body(20000))
    assert huge.status_code == 413
    assert avatar_env.read_bytes() == snapshot

    # 多字节字符按字节数计：2000 个汉字 > 4KB
    multibyte = json.dumps({"rows": "0" * 256, "note": "汉" * 1500}, ensure_ascii=False).encode("utf-8")
    assert len(multibyte) > avatar.MAX_BODY_BYTES
    too_big = await avatar_client.post(
        BASE_URL, content=multibyte, headers={"Content-Type": "application/json"}
    )
    assert too_big.status_code == 413
    assert avatar_env.read_bytes() == snapshot


@pytest.mark.asyncio
async def test_avatar_chunked_body_without_content_length_is_limited(avatar_client, avatar_env):
    async def body_gen():
        yield b'{"rows": "'
        yield b"0" * 5000
        yield b'"}' 

    response = await avatar_client.post(
        BASE_URL,
        content=body_gen(),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert "超过限制" in response.json()["detail"]
    assert not avatar_env.exists()


@pytest.mark.asyncio
async def test_avatar_read_is_not_limited_by_4kb(avatar_client, avatar_env):
    rows = [ROWS[i * 16 : (i + 1) * 16] for i in range(16)]
    records = {
        f"user_{i:02d}": {"rows": rows, "updatedAt": "2026-01-01T00:00:00Z"}
        for i in range(16)
    }
    payload = {"version": 1, "avatars": records}
    avatar_env.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert avatar_env.stat().st_size > avatar.MAX_BODY_BYTES

    listed = await avatar_client.get(BASE_URL)
    assert listed.status_code == 200
    assert len(listed.json()["avatars"]) == 16
    assert len(listed.content) > avatar.MAX_BODY_BYTES

    single = await avatar_client.get(f"{BASE_URL}user_00")
    assert single.status_code == 200


@pytest.mark.asyncio
async def test_avatar_post_invalid_json_and_payload(avatar_client, avatar_env):
    bad_json = await avatar_client.post(BASE_URL, content=b"{not-json")
    assert bad_json.status_code == 400
    assert "JSON" in bad_json.json()["detail"]

    not_object = await avatar_client.post(BASE_URL, content=b"[]")
    assert not_object.status_code == 400

    empty = await avatar_client.post(BASE_URL, content=b"")
    assert empty.status_code == 400
    assert "不能为空" in empty.json()["detail"]

    bad_rows = await avatar_client.post(BASE_URL, content=json.dumps({"rows": "123"}).encode())
    assert bad_rows.status_code == 400
    assert "点阵必须是" in bad_rows.json()["detail"]
    assert not avatar_env.exists()


@pytest.mark.asyncio
async def test_read_request_body_limited_rejects_by_content_length_without_reading():
    class FakeRequest:
        def __init__(self, headers, chunks):
            self.headers = headers
            self.chunks = chunks
            self.iterated = 0

        async def stream(self):
            for chunk in self.chunks:
                self.iterated += 1
                yield chunk

    early = FakeRequest({"content-length": str(avatar.MAX_BODY_BYTES + 1)}, [b"x"])
    with pytest.raises(BodyTooLargeError):
        await read_request_body_limited(early, avatar.MAX_BODY_BYTES)
    assert early.iterated == 0

    chunked = FakeRequest({}, [b"a" * 3000, b"b" * 2000, b"c"])
    with pytest.raises(BodyTooLargeError):
        await read_request_body_limited(chunked, avatar.MAX_BODY_BYTES)
    assert chunked.iterated == 2

    exact = FakeRequest({}, [b'a' * 4095, b' '])
    assert len(await read_request_body_limited(exact, avatar.MAX_BODY_BYTES)) == 4096
