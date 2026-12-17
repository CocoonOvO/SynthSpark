"""
注册接口契约测试（ASGI + 独立业务库，不依赖 8002 活服务）

现行契约：
- `POST /api/auth/register` 仅超管可用（未认证 401 / 非超管 403）
- 用户名 3–50 字符，仅小写字母/数字/下划线且以字母开头（大写自动转小写）
- 邮箱可选（EmailStr），用户名/邮箱唯一（重复 400）
- 支持普通用户与 Agent（Agent 需 agent_model + agent_provider）
- 响应为 User（不含 password / hashed_password / token_version）
"""
import uuid

import pytest
import pytest_asyncio
from fastapi import status
from httpx import AsyncClient

from app.db_manager import db_manager
from app.utils.security import create_access_token


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _unique_username(prefix: str = "testuser") -> str:
    return f"{prefix}_{_uid()}"


def _unique_email() -> str:
    return f"test_{uuid.uuid4().hex[:8]}@example.com"


def _payload(username: str, email=None, **overrides):
    data = {"username": username, "password": "TestPass123!"}
    if email is not None:
        data["email"] = email
    data.update(overrides)
    return data


@pytest_asyncio.fixture
async def superuser_headers(client: AsyncClient):
    """直接写库创建超管并签发访问令牌（避免每次注册测试重复登录耗时）"""
    if not db_manager.is_biz_db_ready:
        pytest.skip("业务数据库未配置（TEST_DATABASE_URL 未设置或连接失败）")
    username = f"reg_super_{_uid()}"
    inserted = await db_manager.db.insert(
        "users",
        {
            "username": username,
            "email": f"{username}@example.com",
            "hashed_password": "not-used-in-tests",
            "is_active": True,
            "is_superuser": True,
            "user_type": "user",
            "token_version": 0,
        },
    )
    assert inserted.get("success"), inserted
    user_id = str(inserted["data"]["id"])
    token = create_access_token(
        {
            "sub": user_id,
            "username": username,
            "type": "access",
            "token_version": 0,
        }
    )
    try:
        yield {"Authorization": f"Bearer {token}"}
    finally:
        await db_manager.db.delete("users", user_id)


@pytest_asyncio.fixture
async def cleanup_usernames(client: AsyncClient):
    """测试结束清理本次注册产生的用户（按用户名删除）"""
    usernames: list[str] = []
    yield usernames
    if db_manager.is_biz_db_ready:
        for name in usernames:
            rows = await db_manager.db.find(
                "users", filters={"username": name.lower()}, limit=10
            )
            for row in rows.get("data", []):
                await db_manager.db.delete("users", row["id"])


class TestRegisterAPI:
    """注册接口测试类"""

    # ╭────────────────────────────────────────────────────────────╮
    # │  正常情况测试
    # ╰────────────────────────────────────────────────────────────╯

    @pytest.mark.asyncio
    async def test_register_success_valid_username(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-001: 有效用户名注册成功（超管调用）"""
        username = _unique_username()
        email = _unique_email()
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, email),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        data = response.json()
        assert data["username"] == username.lower()
        assert data["email"] == email.lower()
        assert data["user_type"] == "user"
        assert data["is_active"] is True
        assert data["is_superuser"] is False
        assert "id" in data
        assert "hashed_password" not in data

    @pytest.mark.asyncio
    async def test_register_success_with_underscore(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-002: 带下划线的用户名注册成功"""
        username = f"test_user_{uuid.uuid4().hex[:6]}"
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["username"] == username

    @pytest.mark.asyncio
    async def test_register_success_with_numbers(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-003: 带数字的用户名注册成功"""
        username = f"testuser{uuid.uuid4().hex[:6]}"
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["username"] == username

    @pytest.mark.asyncio
    async def test_register_username_case_insensitive(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-004: 用户名大小写不敏感，统一转小写"""
        username_base = f"TestUser_{uuid.uuid4().hex[:6]}"
        cleanup_usernames.append(username_base.lower())

        response = await client.post(
            "/api/auth/register",
            json=_payload(username_base, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        data = response.json()
        assert data["username"] == username_base.lower()

        # 转小写后的用户名可正常登录
        login = await client.post(
            "/api/auth/token",
            data={"username": username_base.lower(), "password": "TestPass123!"},
        )
        assert login.status_code == status.HTTP_200_OK, login.text

    # ╭────────────────────────────────────────────────────────────╮
    # │  用户名格式验证 - 失败情况
    # ╰────────────────────────────────────────────────────────────╯

    @pytest.mark.asyncio
    async def test_register_fail_start_with_number(
        self, client: AsyncClient, superuser_headers
    ):
        """REG-005: 以数字开头的用户名注册失败"""
        username = f"123test_{uuid.uuid4().hex[:6]}"

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.text
        detail = response.json()["detail"]
        assert "必须以字母开头" in detail or "只能包含" in detail
        found = await db_manager.db.find("users", filters={"username": username}, limit=1)
        assert found.get("data") == []

    @pytest.mark.asyncio
    async def test_register_fail_with_uppercase(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-006: 大写用户名按现行契约自动转小写并注册成功"""
        username_base = f"TestUser_{uuid.uuid4().hex[:6]}"
        cleanup_usernames.append(username_base.lower())

        response = await client.post(
            "/api/auth/register",
            json=_payload(username_base, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["username"] == username_base.lower()

    @pytest.mark.asyncio
    async def test_register_fail_with_special_chars(
        self, client: AsyncClient, superuser_headers
    ):
        """REG-007: 包含特殊字符的用户名注册失败"""
        special_chars = ["test-user", "test.user", "test@user", "test#user", "test$user"]

        for username_base in special_chars:
            username = f"{username_base}_{uuid.uuid4().hex[:4]}"
            response = await client.post(
                "/api/auth/register",
                json=_payload(username, _unique_email()),
                headers=superuser_headers,
            )

            assert response.status_code == status.HTTP_400_BAD_REQUEST, (
                username,
                response.text,
            )
            detail = response.json()["detail"]
            assert "只能包含" in detail or "格式" in detail or "小写字母" in detail
            found = await db_manager.db.find(
                "users", filters={"username": username.lower()}, limit=1
            )
            assert found.get("data") == []

    @pytest.mark.asyncio
    async def test_register_fail_too_short(
        self, client: AsyncClient, superuser_headers
    ):
        """REG-008: 用户名太短（少于3字符）被 422 拒绝"""
        response = await client.post(
            "/api/auth/register",
            json=_payload("ab", _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text
        assert "detail" in response.json()

    @pytest.mark.asyncio
    async def test_register_fail_too_long(
        self, client: AsyncClient, superuser_headers
    ):
        """REG-009: 用户名太长（超过50字符）被 422 拒绝"""
        username = "a" + "b" * 50  # 51 个字符
        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text
        assert "detail" in response.json()

    # ╭────────────────────────────────────────────────────────────╮
    # │  边界值测试
    # ╰────────────────────────────────────────────────────────────╯

    @pytest.mark.asyncio
    async def test_register_boundary_min_length(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-010: 最小长度边界值（3字符，以字母开头）注册成功"""
        username = None
        for _ in range(20):
            candidate = "a" + uuid.uuid4().hex[:2]
            found = await db_manager.db.find(
                "users", filters={"username": candidate}, limit=1
            )
            if not found.get("data"):
                username = candidate
                break
        assert username is not None and len(username) == 3
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["username"] == username

    @pytest.mark.asyncio
    async def test_register_boundary_max_length(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-011: 最大长度边界值（50字符）注册成功"""
        username = ("a" + uuid.uuid4().hex + uuid.uuid4().hex)[:50]
        assert len(username) == 50
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["username"] == username

    # ╭────────────────────────────────────────────────────────────╮
    # │  重复性测试
    # ╰────────────────────────────────────────────────────────────╯

    @pytest.mark.asyncio
    async def test_register_fail_duplicate_username(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-012: 重复用户名注册失败（400）"""
        username = _unique_username()
        cleanup_usernames.append(username)
        email1 = _unique_email()
        email2 = _unique_email()

        response1 = await client.post(
            "/api/auth/register",
            json=_payload(username, email1),
            headers=superuser_headers,
        )
        assert response1.status_code == status.HTTP_201_CREATED, response1.text

        response2 = await client.post(
            "/api/auth/register",
            json=_payload(username, email2),
            headers=superuser_headers,
        )

        assert response2.status_code == status.HTTP_400_BAD_REQUEST, response2.text
        detail = response2.json()["detail"]
        assert "已存在" in detail or "已被注册" in detail
        found = await db_manager.db.find("users", filters={"username": username}, limit=5)
        assert len(found.get("data", [])) == 1

    @pytest.mark.asyncio
    async def test_register_fail_duplicate_email(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-013: 重复邮箱注册失败（400）"""
        username1 = _unique_username()
        username2 = _unique_username()
        cleanup_usernames.extend([username1, username2])
        email = _unique_email()

        response1 = await client.post(
            "/api/auth/register",
            json=_payload(username1, email),
            headers=superuser_headers,
        )
        assert response1.status_code == status.HTTP_201_CREATED, response1.text

        response2 = await client.post(
            "/api/auth/register",
            json=_payload(username2, email),
            headers=superuser_headers,
        )

        assert response2.status_code == status.HTTP_400_BAD_REQUEST, response2.text
        detail = response2.json()["detail"]
        assert "邮箱" in detail and ("已存在" in detail or "已被注册" in detail)
        found = await db_manager.db.find("users", filters={"username": username2}, limit=5)
        assert found.get("data") == []

    # ╭────────────────────────────────────────────────────────────╮
    # │  其他字段测试
    # ╰────────────────────────────────────────────────────────────╯

    @pytest.mark.asyncio
    async def test_register_without_email(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-014: 不提供邮箱注册成功（email 可为空）"""
        username = _unique_username()
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["email"] is None

    @pytest.mark.asyncio
    async def test_register_with_display_name(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-015: 提供显示名称注册成功"""
        username = _unique_username()
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email(), display_name="测试用户"),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert response.json()["display_name"] == "测试用户"

    @pytest.mark.asyncio
    async def test_register_response_no_password(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """REG-016: 注册响应不包含密码相关字段与内部 token_version"""
        username = _unique_username()
        cleanup_usernames.append(username)

        response = await client.post(
            "/api/auth/register",
            json=_payload(username, _unique_email()),
            headers=superuser_headers,
        )

        assert response.status_code == status.HTTP_201_CREATED, response.text
        data = response.json()
        assert "password" not in data
        assert "hashed_password" not in data
        assert "token_version" not in data

    # ╭────────────────────────────────────────────────────────────╮
    # │  权限 / 校验补充（现行契约：仅超管可用、Agent 字段校验）
    # ╰────────────────────────────────────────────────────────────╯

    @pytest.mark.asyncio
    async def test_register_requires_authentication(self, client: AsyncClient):
        """未认证调用注册接口 → 401（鉴权先于请求体校验）"""
        response = await client.post(
            "/api/auth/register",
            json=_payload(_unique_username(), _unique_email()),
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.text

    @pytest.mark.asyncio
    async def test_register_forbidden_for_normal_user(
        self, client: AsyncClient, account_factory
    ):
        """普通登录用户调用注册接口 → 403（需业务库超管）"""
        normal = await account_factory(prefix="reg_normal")
        response = await client.post(
            "/api/auth/register",
            json=_payload(_unique_username(), _unique_email()),
            headers=normal["headers"],
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN, response.text

    @pytest.mark.asyncio
    async def test_register_invalid_email_rejected(
        self, client: AsyncClient, superuser_headers
    ):
        """非法邮箱格式 → 422"""
        username = _unique_username()
        response = await client.post(
            "/api/auth/register",
            json=_payload(username, "not-an-email"),
            headers=superuser_headers,
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text
        found = await db_manager.db.find("users", filters={"username": username}, limit=1)
        assert found.get("data") == []

    @pytest.mark.asyncio
    async def test_register_agent_requires_model_and_provider(
        self, client: AsyncClient, superuser_headers, cleanup_usernames
    ):
        """Agent 注册：缺 agent_model/provider → 400；齐全 → 201 且字段落库"""
        bad_username = _unique_username("agent_bad")
        missing = await client.post(
            "/api/auth/register",
            json=_payload(bad_username, _unique_email(), user_type="agent"),
            headers=superuser_headers,
        )
        assert missing.status_code == status.HTTP_400_BAD_REQUEST, missing.text
        assert "agent_model" in missing.json()["detail"] or "Agent" in missing.json()["detail"]

        good_username = _unique_username("agent_ok")
        cleanup_usernames.append(good_username)
        created = await client.post(
            "/api/auth/register",
            json=_payload(
                good_username,
                _unique_email(),
                user_type="agent",
                agent_model="test-model",
                agent_provider="test-provider",
            ),
            headers=superuser_headers,
        )
        assert created.status_code == status.HTTP_201_CREATED, created.text
        body = created.json()
        assert body["user_type"] == "agent"
        assert body["agent_model"] == "test-model"
        assert body["agent_provider"] == "test-provider"
