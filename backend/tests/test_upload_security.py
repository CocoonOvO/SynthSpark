"""上传/下载安全加固回归测试（四类图片、附件、伪装/超限、路径穿越/符号链接、权限）。"""
import base64
import uuid

import pytest
import pytest_asyncio
from fastapi import status
from httpx import AsyncClient

from app.config import get_settings
from app.db_manager import db_manager
from app.routers.upload import ALLOWED_FILE_TYPES, ALLOWED_IMAGE_TYPES
from app.utils.files import (
    BodyTooLargeError,
    ensure_upload_dir,
    is_safe_text_content,
    is_valid_pdf,
    normalize_content_type,
    read_request_body_limited,
    read_upload_limited,
    resolve_stored_file,
    resolve_upload_content_type,
    sniff_image_type,
)
from app.utils.security import create_access_token


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
)
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
WEBP = b"RIFF" + (4 + 8 + 4).to_bytes(4, "little") + b"WEBP" + b"VP8 " + (4).to_bytes(4, "little") + b"\x00\x00\x00\x00"
JPEG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00C\x00"
    + b"\x00" * 64
    + b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    + b"\xff\xc4\x00\x14\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    + b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00"
    + b"\x00"
    + b"\xff\xd9"
)
PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"


@pytest_asyncio.fixture
async def upload_root(tmp_path, monkeypatch):
    settings = get_settings()
    root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(root))
    return root


@pytest_asyncio.fixture
async def make_user(client):
    created: list[str] = []

    async def _make(is_superuser: bool = False):
        username = f"sec_{uuid.uuid4().hex[:8]}"
        result = await db_manager.db.insert(
            "users",
            {
                "username": username,
                "email": f"{username}@example.com",
                "hashed_password": "not-used-in-tests",
                "is_active": True,
                "is_superuser": is_superuser,
                "user_type": "user",
            },
        )
        assert result.get("success"), result
        user_id = str(result["data"]["id"])
        created.append(user_id)
        token = create_access_token(
            {
                "sub": user_id,
                "username": username,
                "type": "access",
                "token_version": 0,
            }
        )
        return user_id, {"Authorization": f"Bearer {token}"}

    yield _make
    for user_id in created:
        await db_manager.db.delete("users", user_id)


def _files(name: str, content: bytes, content_type: str):
    return {"file": (name, content, content_type)}


async def _upload(client: AsyncClient, url: str, headers: dict, name: str, content: bytes, content_type: str):
    return await client.post(url, headers=headers, files=_files(name, content, content_type))


def _stored_files(root, user_id: str, kind: str):
    directory = root / kind / user_id
    if not directory.exists():
        return []
    return sorted(p.name for p in directory.iterdir() if p.is_file())


# ────────────────────────── 内容嗅探与工具函数 ──────────────────────────


def test_sniff_image_types_and_fake_content():
    assert sniff_image_type(PNG) == "image/png"
    assert sniff_image_type(JPEG) == "image/jpeg"
    assert sniff_image_type(GIF) == "image/gif"
    assert sniff_image_type(WEBP) == "image/webp"

    assert sniff_image_type(b"not really a png") is None
    assert sniff_image_type(b"<html><script>alert(1)</script></html>") is None
    assert sniff_image_type(b"") is None
    assert sniff_image_type(b"GIF8") is None
    assert sniff_image_type(b"\x89PNG\r\n\x1a\n") == "image/png"
    assert sniff_image_type(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert sniff_image_type(b"GIF89a") == "image/gif"
    assert sniff_image_type(b"RIFF\x00\x00\x00\x00WEBP") == "image/webp"

    assert is_valid_pdf(PDF) is True
    assert is_valid_pdf(b"%PDF-1.4\nfake") is True
    assert is_valid_pdf(b"%PDF-fake") is False
    assert is_valid_pdf(b"not a pdf") is False


def test_safe_text_content_rejects_executables_and_active_docs():
    assert is_safe_text_content(b"# Title\n\nhello\n") is True
    assert is_safe_text_content(b"1234") is True

    assert is_safe_text_content(b"") is False
    assert is_safe_text_content(b"<html><body>x</body></html>") is False
    assert is_safe_text_content(b"<!DOCTYPE html><script>alert(1)</script>") is False
    assert is_safe_text_content(b"<svg onload=alert(1)></svg>") is False
    assert is_safe_text_content(b"<?xml version='1.0'?><x/>") is False
    assert is_safe_text_content(b"#!/bin/sh\nid\n") is False
    assert is_safe_text_content(b"\x7fELF\x02\x01\x01\x00") is False
    assert is_safe_text_content(b"MZ\x90\x00\x03") is False
    assert is_safe_text_content(b"hello\x00world") is False
    assert is_safe_text_content(b"\xff\xfe\xfd") is False


def test_resolve_upload_content_type_enforces_consistency():
    assert normalize_content_type("Image/PNG; charset=binary") == "image/png"
    assert resolve_upload_content_type(PNG, "image/png", ALLOWED_IMAGE_TYPES) == "image/png"
    assert resolve_upload_content_type(PDF, "application/pdf", ALLOWED_FILE_TYPES) == "application/pdf"
    assert resolve_upload_content_type(b"hello", "text/plain", ALLOWED_FILE_TYPES) == "text/plain"
    assert resolve_upload_content_type(b"# md", "text/markdown", ALLOWED_FILE_TYPES) == "text/markdown"

    with pytest.raises(ValueError):
        resolve_upload_content_type(b"not really a png", "image/png", ALLOWED_IMAGE_TYPES)
    with pytest.raises(ValueError):
        resolve_upload_content_type(PNG, "image/jpeg", ALLOWED_IMAGE_TYPES)
    with pytest.raises(ValueError):
        resolve_upload_content_type(PNG, "text/plain", ALLOWED_FILE_TYPES)
    with pytest.raises(ValueError):
        resolve_upload_content_type(b"%PDF-fake", "application/pdf", ALLOWED_FILE_TYPES)
    with pytest.raises(ValueError):
        resolve_upload_content_type(b"<html><script>x</script></html>", "text/plain", ALLOWED_FILE_TYPES)
    with pytest.raises(ValueError):
        resolve_upload_content_type(PNG, "application/zip", ALLOWED_FILE_TYPES)


@pytest.mark.asyncio
async def test_read_upload_limited_stops_after_limit():
    class FakeUpload:
        def __init__(self, data: bytes):
            self.data = data
            self.pos = 0
            self.read_sizes: list[int] = []

        async def read(self, size: int = -1) -> bytes:
            self.read_sizes.append(size)
            if size is None or size < 0:
                size = len(self.data) - self.pos
            chunk = self.data[self.pos : self.pos + size]
            self.pos += len(chunk)
            return chunk

    fake = FakeUpload(b"x" * 100)
    with pytest.raises(BodyTooLargeError) as exc_info:
        await read_upload_limited(fake, 10)
    assert "超过限制" in str(exc_info.value)
    assert fake.pos == 11
    assert all(size <= 11 for size in fake.read_sizes)

    ok = FakeUpload(b"x" * 10)
    assert await read_upload_limited(ok, 10) == b"x" * 10
    assert ok.pos == 10

    empty = FakeUpload(b"")
    assert await read_upload_limited(empty, 10) == b""


@pytest.mark.asyncio
async def test_read_request_body_limited_early_reject_and_chunked():
    class FakeRequest:
        def __init__(self, headers: dict, chunks: list[bytes]):
            self.headers = headers
            self.chunks = chunks
            self.yielded = 0

        async def stream(self):
            for chunk in self.chunks:
                self.yielded += 1
                yield chunk

    early = FakeRequest({"content-length": "5000"}, [b"x" * 100])
    with pytest.raises(BodyTooLargeError):
        await read_request_body_limited(early, 4096)
    assert early.yielded == 0

    chunked = FakeRequest({}, [b"a" * 3000, b"b" * 2000, b"c" * 10])
    with pytest.raises(BodyTooLargeError) as exc_info:
        await read_request_body_limited(chunked, 4096)
    assert "请求体超过限制" in str(exc_info.value)
    assert chunked.yielded == 2

    exact = FakeRequest({}, [b"a" * 3000, b"b" * 1096])
    assert len(await read_request_body_limited(exact, 4096)) == 4096


def test_resolve_stored_file_and_ensure_upload_dir_safety(upload_root, tmp_path):
    uid = "user-safe"
    root = upload_root
    (root / "images" / uid).mkdir(parents=True)
    target = root / "images" / uid / "ok.png"
    target.write_bytes(PNG)
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")

    assert resolve_stored_file("images", uid, "ok.png") == target.resolve()

    with pytest.raises(ValueError):
        resolve_stored_file("images", "..", "ok.png")
    with pytest.raises(ValueError):
        resolve_stored_file("images", uid, "..")
    with pytest.raises(ValueError):
        resolve_stored_file("images", uid, "../ok.png")
    with pytest.raises(ValueError):
        resolve_stored_file("images", uid, "a/b.png")
    with pytest.raises(ValueError):
        resolve_stored_file("images", "UPPER/BAD", "ok.png")
    with pytest.raises(ValueError):
        resolve_stored_file("secret", uid, "ok.png")
    with pytest.raises(FileNotFoundError):
        resolve_stored_file("images", uid, "missing.png")

    link = root / "images" / uid / "link.png"
    link.symlink_to(secret)
    with pytest.raises(FileNotFoundError):
        resolve_stored_file("images", uid, "link.png")

    directory = root / "images" / uid / "dir.png"
    directory.mkdir()
    with pytest.raises(FileNotFoundError):
        resolve_stored_file("images", uid, "dir.png")

    # 用户目录本身是符号链接（指向 uploads 外部）必须拒绝
    evil_uid = "link-user"
    (root / "images" / evil_uid).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        ensure_upload_dir("images", evil_uid)
    with pytest.raises(FileNotFoundError):
        resolve_stored_file("images", evil_uid, "secret.txt")

    # 子目录本身是符号链接（images -> outside）也必须拒绝
    other_root = tmp_path / "uploads2"
    other_root.mkdir()
    (other_root / "images").symlink_to(outside, target_is_directory=True)
    settings = get_settings()
    old_dir = settings.UPLOAD_DIR
    settings.UPLOAD_DIR = str(other_root)
    try:
        with pytest.raises(ValueError):
            ensure_upload_dir("images", "any-user")
    finally:
        settings.UPLOAD_DIR = old_dir


# ────────────────────────── 上传：合法路径 ──────────────────────────


@pytest.mark.asyncio
async def test_upload_endpoints_require_auth_even_with_valid_file(client: AsyncClient, upload_root):
    for path in ["/api/upload/image", "/api/upload/avatar", "/api/upload/attachment"]:
        response = await _upload(client, path, {}, "p.png", PNG, "image/png")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED, (path, response.text)


@pytest.mark.asyncio
async def test_upload_image_valid_and_download_roundtrip(client: AsyncClient, upload_root, make_user):
    uid, headers = await make_user()
    response = await _upload(client, "/api/upload/image", headers, "photo.png", PNG, "image/png")
    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["success"] is True
    assert body["content_type"] == "image/png"
    assert body["size"] == len(PNG)
    assert body["filename"].endswith(".png")
    assert body["url"] == f"/api/download/{uid}/images/{body['filename']}"
    saved = upload_root / "images" / uid / body["filename"]
    assert saved.resolve().is_relative_to(upload_root.resolve())
    assert saved.read_bytes() == PNG

    # 公开下载保持可用；内容/类型/Content-Disposition 都正确
    download = await client.get(body["url"])
    assert download.status_code == status.HTTP_200_OK
    assert download.content == PNG
    assert download.headers["content-type"].startswith("image/png")
    disposition = download.headers["content-disposition"]
    assert "attachment" in disposition and body["filename"] in disposition

    # 同名再传不覆盖旧文件
    second = await _upload(client, "/api/upload/image", headers, "photo.png", PNG, "image/png")
    assert second.status_code == status.HTTP_200_OK
    assert second.json()["filename"] != body["filename"]
    assert len(_stored_files(upload_root, uid, "images")) == 2


@pytest.mark.asyncio
async def test_upload_image_accepts_all_allowed_image_formats(client: AsyncClient, upload_root, make_user):
    uid, headers = await make_user()
    cases = [
        ("photo.jpg", JPEG, "image/jpeg", ".jpg"),
        ("photo.png", PNG, "image/png", ".png"),
        ("photo.gif", GIF, "image/gif", ".gif"),
        ("photo.webp", WEBP, "image/webp", ".webp"),
    ]
    for name, content, content_type, expected_ext in cases:
        response = await _upload(client, "/api/upload/image", headers, name, content, content_type)
        assert response.status_code == status.HTTP_200_OK, (content_type, response.text)
        body = response.json()
        assert body["content_type"] == content_type
        assert body["filename"].endswith(expected_ext)
        assert (upload_root / "images" / uid / body["filename"]).read_bytes() == content


@pytest.mark.asyncio
async def test_upload_image_rejects_disguised_and_mismatched(client: AsyncClient, upload_root, make_user):
    uid, headers = await make_user()
    cases = [
        ("fake.png", b"not really a png", "image/png"),
        ("fake.png", b"<html><script>alert(1)</script></html>", "image/png"),
        ("fake.jpg", b"not really a jpeg", "image/jpeg"),
        ("photo.jpg", PNG, "image/jpeg"),
        ("photo.png", PNG, "text/plain"),
        ("photo.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml"),
        ("photo.png", b"", "image/png"),
    ]
    for name, content, content_type in cases:
        response = await _upload(client, "/api/upload/image", headers, name, content, content_type)
        assert response.status_code == status.HTTP_400_BAD_REQUEST, (name, content_type, response.text)
    assert _stored_files(upload_root, uid, "images") == []


@pytest.mark.asyncio
async def test_upload_avatar_valid_replaces_old_and_updates_db(client: AsyncClient, upload_root, make_user):
    uid, headers = await make_user()
    first = await _upload(client, "/api/upload/avatar", headers, "me.png", PNG, "image/png")
    assert first.status_code == status.HTTP_200_OK, first.text
    first_body = first.json()
    assert first_body["url"] == f"/api/download/{uid}/avatars/{first_body['filename']}"
    assert first_body["content_type"] == "image/png"
    first_file = upload_root / "avatars" / uid / first_body["filename"]
    assert first_file.read_bytes() == PNG
    record = await db_manager.db.get("users", uid)
    assert record["success"] and record["data"]["avatar_url"] == first_body["url"]

    second = await _upload(client, "/api/upload/avatar", headers, "me.gif", GIF, "image/gif")
    assert second.status_code == status.HTTP_200_OK, second.text
    second_body = second.json()
    assert second_body["filename"].endswith(".gif")
    assert not first_file.exists()
    assert (upload_root / "avatars" / uid / second_body["filename"]).read_bytes() == GIF
    assert _stored_files(upload_root, uid, "avatars") == [second_body["filename"]]
    record = await db_manager.db.get("users", uid)
    assert record["data"]["avatar_url"] == second_body["url"]


@pytest.mark.asyncio
async def test_upload_avatar_disguised_rejected_and_db_failure_rolls_back(
    client: AsyncClient, upload_root, make_user, monkeypatch
):
    uid, headers = await make_user()
    fake = await _upload(client, "/api/upload/avatar", headers, "me.png", b"not really a png", "image/png")
    assert fake.status_code == status.HTTP_400_BAD_REQUEST
    assert _stored_files(upload_root, uid, "avatars") == []
    record = await db_manager.db.get("users", uid)
    assert record["data"].get("avatar_url") in (None, "")

    old = await _upload(client, "/api/upload/avatar", headers, "me.png", PNG, "image/png")
    assert old.status_code == status.HTTP_200_OK
    old_body = old.json()
    old_file = upload_root / "avatars" / uid / old_body["filename"]

    async def failing_update(*args, **kwargs):
        return {"success": False, "error": "db down"}

    monkeypatch.setattr(db_manager.db, "update", failing_update)
    failed = await _upload(client, "/api/upload/avatar", headers, "me2.jpg", JPEG, "image/jpeg")
    assert failed.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "头像保存失败" in failed.json()["detail"]
    # 回滚：新文件清掉，旧头像文件与 DB 都保持原样
    assert _stored_files(upload_root, uid, "avatars") == [old_body["filename"]]
    assert old_file.exists()
    record = await db_manager.db.get("users", uid)
    assert record["data"]["avatar_url"] == old_body["url"]


@pytest.mark.asyncio
async def test_upload_attachment_valid_types(client: AsyncClient, upload_root, make_user):
    uid, headers = await make_user()
    cases = [
        ("notes.txt", b"hello plain text", "text/plain", "text/plain", ".txt"),
        ("readme.md", b"# Title\n\nbody", "text/markdown", "text/markdown", ".md"),
        ("doc.pdf", PDF, "application/pdf", "application/pdf", ".pdf"),
        ("pic.png", PNG, "image/png", "image/png", ".png"),
        ("noext", b"plain", "text/plain", "text/plain", ".txt"),
    ]
    for name, content, declared, expected_type, ext in cases:
        response = await _upload(client, "/api/upload/attachment", headers, name, content, declared)
        assert response.status_code == status.HTTP_200_OK, (name, response.text)
        body = response.json()
        assert body["success"] is True
        assert body["content_type"] == expected_type
        assert body["filename"].endswith(ext)
        assert body["original_name"] == name
        assert body["size"] == len(content)
        saved = upload_root / "attachments" / uid / body["filename"]
        assert saved.read_bytes() == content
        download = await client.get(body["url"])
        assert download.status_code == status.HTTP_200_OK and download.content == content


@pytest.mark.asyncio
async def test_upload_attachment_rejects_fake_content_bad_extensions_and_names(
    client: AsyncClient, upload_root, make_user
):
    uid, headers = await make_user()
    content_cases = [
        ("doc.pdf", b"%PDF-fake", "application/pdf"),
        ("doc.pdf", PNG, "application/pdf"),
        ("page.txt", b"<html><script>alert(1)</script></html>", "text/plain"),
        ("icon.txt", b"<svg onload=alert(1)></svg>", "text/plain"),
        ("run.sh", b"#!/bin/sh\nid\n", "text/plain"),
        ("run.txt", b"\x7fELF\x02\x01\x01\x00", "text/plain"),
        ("bin.txt", PNG, "text/plain"),
        ("archive.zip", b"PK\x03\x04", "application/zip"),
        ("empty.txt", b"", "text/plain"),
    ]
    for name, content, content_type in content_cases:
        response = await _upload(client, "/api/upload/attachment", headers, name, content, content_type)
        assert response.status_code == status.HTTP_400_BAD_REQUEST, (name, response.text)

    name_cases = [
        ("evil.exe", b"plain", "text/plain"),
        ("page.html", b"plain", "text/plain"),
        ("pic.jpg", PNG, "image/png"),
        ("../evil.png", PNG, "image/png"),
        ("..\\evil.png", PNG, "image/png"),
        ("/etc/passwd", PNG, "image/png"),
        ("sub/dir.png", PNG, "image/png"),
        ("..", PNG, "image/png"),
        ("a..b.png", PNG, "image/png"),
    ]
    for name, content, content_type in name_cases:
        response = await _upload(client, "/api/upload/attachment", headers, name, content, content_type)
        assert response.status_code == status.HTTP_400_BAD_REQUEST, (name, response.text)

    assert _stored_files(upload_root, uid, "attachments") == []
    assert list(upload_root.rglob("evil*")) == []
    assert list(upload_root.rglob("a..b*")) == []


@pytest.mark.asyncio
async def test_upload_size_limit_streaming_boundary_and_empty(
    client: AsyncClient, upload_root, make_user, monkeypatch
):
    uid, headers = await make_user()
    settings = get_settings()
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE", 8)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))

    too_big = await _upload(client, "/api/upload/attachment", headers, "a.txt", b"123456789", "text/plain")
    assert too_big.status_code == status.HTTP_413_CONTENT_TOO_LARGE, too_big.text
    assert "超过限制" in too_big.json()["detail"]
    assert _stored_files(upload_root, uid, "attachments") == []

    # 文件恰好 8 字节（multipart 总 body 大于 8）：按文件内容计数，不能被边界开销误伤
    ok = await _upload(client, "/api/upload/attachment", headers, "a.txt", b"12345678", "text/plain")
    assert ok.status_code == status.HTTP_200_OK, ok.text
    assert ok.json()["size"] == 8
    assert (upload_root / "attachments" / uid / ok.json()["filename"]).read_bytes() == b"12345678"

    empty = await _upload(client, "/api/upload/attachment", headers, "e.txt", b"", "text/plain")
    assert empty.status_code == status.HTTP_400_BAD_REQUEST
    assert "为空" in empty.json()["detail"]

    oversized_image = await _upload(client, "/api/upload/image", headers, "p.png", PNG, "image/png")
    assert oversized_image.status_code == status.HTTP_413_CONTENT_TOO_LARGE


@pytest.mark.asyncio
async def test_upload_rejects_symlinked_media_directory(
    client: AsyncClient, upload_root, make_user, tmp_path
):
    uid, headers = await make_user()
    outside = tmp_path / "outside_upload"
    outside.mkdir()
    upload_root.mkdir(parents=True, exist_ok=True)
    (upload_root / "images").symlink_to(outside, target_is_directory=True)

    response = await _upload(client, "/api/upload/image", headers, "p.png", PNG, "image/png")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert list(outside.iterdir()) == []


# ────────────────────────── 下载 / 删除 ──────────────────────────


@pytest.mark.asyncio
async def test_download_rejects_traversal_symlink_directory_and_unsafe_media(
    client: AsyncClient, upload_root, tmp_path
):
    uid = "dl-user"
    user_dir = upload_root / "images" / uid
    user_dir.mkdir(parents=True)
    real = user_dir / "real.png"
    real.write_bytes(PNG)
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    link = user_dir / "link.png"
    link.symlink_to(secret)
    (user_dir / "dir.png").mkdir()
    (user_dir / "legacy.html").write_text("<script>alert(1)</script>", encoding="utf-8")

    ok = await client.get(f"/api/download/{uid}/images/real.png")
    assert ok.status_code == status.HTTP_200_OK and ok.content == PNG

    for path in [
        f"/api/download/{uid}/images/link.png",
        f"/api/download/{uid}/images/dir.png",
        f"/api/download/{uid}/images/missing.png",
        "/api/download/%2e%2e/images/real.png",
        f"/api/download/{uid}/images/%2e%2e",
        f"/api/download/{uid}/images/a%2Fb.png",
        f"/api/download/{uid}/other/real.png",
    ]:
        response = await client.get(path)
        assert response.status_code in {
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_404_NOT_FOUND,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        }, (path, response.status_code)
        assert "TOP SECRET" not in response.text

    # 未知扩展名不按 HTML 猜类型（防存储型 XSS）
    legacy = await client.get(f"/api/download/{uid}/images/legacy.html")
    assert legacy.status_code == status.HTTP_200_OK
    assert legacy.headers["content-type"].startswith("application/octet-stream")
    assert "attachment" in legacy.headers["content-disposition"]


@pytest.mark.asyncio
async def test_delete_permissions_and_path_safety(client: AsyncClient, upload_root, make_user, tmp_path):
    owner_id, owner_headers = await make_user()
    other_id, other_headers = await make_user()
    boss_id, boss_headers = await make_user(is_superuser=True)

    own_dir = upload_root / "images" / owner_id
    own_dir.mkdir(parents=True)
    (own_dir / "own.png").write_bytes(PNG)
    other_dir = upload_root / "images" / other_id
    other_dir.mkdir(parents=True)
    (other_dir / "other.png").write_bytes(PNG)
    outside = tmp_path / "outside_del.txt"
    outside.write_text("KEEP", encoding="utf-8")
    (own_dir / "link.png").symlink_to(outside)

    no_auth = await client.delete(f"/api/download/{owner_id}/images/own.png")
    assert no_auth.status_code == status.HTTP_401_UNAUTHORIZED

    forbidden = await client.delete(
        f"/api/download/{owner_id}/images/own.png", headers=other_headers
    )
    assert forbidden.status_code == status.HTTP_403_FORBIDDEN
    assert (own_dir / "own.png").exists()

    bad_segment = await client.delete(
        f"/api/download/{owner_id}/images/%2e%2e", headers=owner_headers
    )
    assert bad_segment.status_code == status.HTTP_400_BAD_REQUEST

    symlink_del = await client.delete(
        f"/api/download/{owner_id}/images/link.png", headers=owner_headers
    )
    assert symlink_del.status_code == status.HTTP_404_NOT_FOUND
    assert outside.exists()

    deleted = await client.delete(
        f"/api/download/{owner_id}/images/own.png", headers=owner_headers
    )
    assert deleted.status_code == status.HTTP_200_OK, deleted.text
    assert deleted.json()["success"] is True
    assert not (own_dir / "own.png").exists()
    missing = await client.get(f"/api/download/{owner_id}/images/own.png")
    assert missing.status_code == status.HTTP_404_NOT_FOUND

    by_boss = await client.delete(
        f"/api/download/{other_id}/images/other.png", headers=boss_headers
    )
    assert by_boss.status_code == status.HTTP_200_OK
    assert not (other_dir / "other.png").exists()
