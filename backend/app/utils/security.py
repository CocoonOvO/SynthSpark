"""
安全工具模块
处理密码哈希、JWT令牌等安全相关功能
"""
from datetime import datetime, timedelta
from typing import Optional
from jose import JWTError, jwt
import hashlib
import secrets

import bcrypt

from ..config import get_settings

# bcrypt 算法上限 72 字节；超长口令显式截断，避免 bcrypt>=4.1 直接抛 ValueError
_BCRYPT_MAX_BYTES = 72
_BCRYPT_ROUNDS = 12
_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$", "$2x$")


def _password_bytes(password: str) -> bytes:
    """将明文口令转为 bcrypt 输入字节（超过 72 字节截断）"""
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    """
    生成 bcrypt 密码哈希（$2b$ 前缀）

    说明：当前环境 passlib 1.7.4 与 bcrypt 5.x 不兼容，这里直接使用已声明的
    bcrypt 依赖（passlib[bcrypt] 带入），不新增/修改依赖。
    """
    return bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode("utf-8")


def get_password_hash(password: str) -> str:
    """兼容旧调用名：生成 bcrypt 密码哈希"""
    return hash_password(password)


def is_legacy_password_hash(hashed_password: Optional[str]) -> bool:
    """是否为旧版 salt$sha256 哈希（格式：salt + '$' + 64 位十六进制摘要）"""
    if not hashed_password or not isinstance(hashed_password, str):
        return False
    if hashed_password.startswith(_BCRYPT_PREFIXES):
        return False
    if "$" not in hashed_password:
        return False
    salt, stored_hash = hashed_password.split("$", 1)
    if not salt or len(stored_hash) != 64:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in stored_hash)


def needs_password_rehash(hashed_password: Optional[str]) -> bool:
    """验证成功后是否需要透明升级为 bcrypt（仅旧版 salt$sha256 需要）"""
    return is_legacy_password_hash(hashed_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    验证密码

    - bcrypt 哈希：使用 bcrypt 校验
    - 旧版 salt$sha256：兼容校验（登录成功后调用方透明升级为 bcrypt）
    - 明文或未知格式：一律拒绝（已移除明文兼容回退）
    """
    if not hashed_password or not isinstance(hashed_password, str):
        return False

    try:
        if hashed_password.startswith(_BCRYPT_PREFIXES):
            return bcrypt.checkpw(_password_bytes(plain_password), hashed_password.encode("utf-8"))

        if is_legacy_password_hash(hashed_password):
            salt, stored_hash = hashed_password.split("$", 1)
            computed_hash = hashlib.sha256((salt + plain_password).encode()).hexdigest()
            return secrets.compare_digest(computed_hash, stored_hash)

        # 明文或未知格式不再放行
        return False
    except (ValueError, AttributeError, TypeError):
        return False


def create_access_token(
    data: dict, 
    expires_delta: Optional[timedelta] = None
) -> str:
    """
    创建JWT访问令牌
    
    Args:
        data: 要编码的数据
        expires_delta: 过期时间增量
    
    Returns:
        JWT令牌字符串
    """
    settings = get_settings()
    to_encode = data.copy()
    to_encode.setdefault("type", "access")
    
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(
            minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
        )
    
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(
        to_encode, 
        settings.SECRET_KEY, 
        algorithm=settings.ALGORITHM
    )
    
    return encoded_jwt


def decode_access_token(token: str) -> Optional[dict]:
    """
    解码JWT访问令牌
    
    Args:
        token: JWT令牌字符串
    
    Returns:
        解码后的数据，如果无效则返回None
    """
    settings = get_settings()
    try:
        payload = jwt.decode(
            token, 
            settings.SECRET_KEY, 
            algorithms=[settings.ALGORITHM]
        )
        return payload
    except JWTError:
        return None
