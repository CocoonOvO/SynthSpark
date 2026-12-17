"""
配置库超管认证模块
独立于博客用户认证，专门用于配置库超管登录和权限验证
"""
import asyncio
import logging
import threading
from datetime import datetime, timedelta, UTC
from typing import Optional, Dict, Any
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from pydantic import BaseModel

from .manager import config_db_manager
from .models import ConfigAdmin, SystemConfig
from ..utils.security import verify_password, hash_password, needs_password_rehash

logger = logging.getLogger(__name__)


class ConfigAdminToken(BaseModel):
    """超管登录响应模型"""
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    admin_id: int
    username: str
    is_default_password: bool = False  # 标记是否使用默认密码
    security_warning: Optional[str] = None  # 安全警告信息


class ConfigAdminAuth:
    """
    配置库超管认证类
    
    职责：
    1. 超管登录验证
    2. JWT令牌生成和验证
    3. 依赖注入验证
    
    注意：与博客用户认证完全分离，使用不同的密钥和机制
    """
    
    # 使用不同的密钥前缀，避免与博客用户认证冲突
    TOKEN_TYPE = "config_admin"
    ALGORITHM = "HS256"
    ACCESS_TOKEN_EXPIRE_DAYS = 7  # 超管令牌7天过期
    
    def __init__(self):
        self.security = HTTPBearer(auto_error=False)
        # jwt_secret_key 进程内缓存：配置库切换/重新初始化/密钥变更（config_version 变化）时自动刷新
        self._secret_lock = threading.Lock()
        self._secret_cache_identity = None
        self._secret_cache_value: Optional[str] = None

    def _secret_cache_key(self):
        """缓存标识：配置库实例 + db_path + 配置版本号"""
        manager = config_db_manager
        version = getattr(manager, "config_version", 0)
        db_path = str(getattr(manager, "db_path", ""))
        return (id(manager), db_path, version)

    def warm_secret_cache(self) -> None:
        """启动预热 jwt 密钥缓存（避免首个受保护请求触发冷加载）"""
        self._get_secret_key()
    
    def _get_secret_key(self) -> str:
        """
        从配置库获取JWT密钥（进程内缓存，减少每请求磁盘 I/O）

        - 首次调用从配置库读取并缓存；缺失/为空时生成并持久化后缓存
        - 配置库切换（db_path 变化）、重新初始化或 jwt 密钥变更（config_version 变化）后自动刷新
        """
        lock = getattr(self, "_secret_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._secret_lock = lock
        with lock:
            cache_key = self._secret_cache_key()
            cached_value = getattr(self, "_secret_cache_value", None)
            if cached_value and getattr(self, "_secret_cache_identity", None) == cache_key:
                return f"{self.TOKEN_TYPE}:{cached_value}"

            secret = config_db_manager.get_system_config_value("jwt_secret_key", "")
            if not secret:
                import secrets
                secret = secrets.token_urlsafe(32)
                existing = config_db_manager.get_system_config("jwt_secret_key")
                if existing is not None:
                    existing.value = secret
                    config_db_manager.set_system_config(existing)
                else:
                    config_db_manager.set_system_config(SystemConfig(
                        key="jwt_secret_key",
                        value=secret,
                        value_type="string",
                        description="JWT密钥(请修改)",
                        category="security",
                        is_secret=True
                    ))
            # 持久化可能递增了 config_version，缓存标识按最新版本记录
            self._secret_cache_identity = self._secret_cache_key()
            self._secret_cache_value = secret
            return f"{self.TOKEN_TYPE}:{secret}"
    
    def authenticate_admin(self, username: str, password: str) -> Optional[ConfigAdmin]:
        """
        验证超管账号密码
        
        Args:
            username: 用户名
            password: 明文密码
            
        Returns:
            验证成功返回ConfigAdmin对象，失败返回None
        """
        admin = config_db_manager.get_admin_by_username(username)
        
        if not admin:
            return None
        
        if not admin.is_active:
            return None
        
        if not verify_password(password, admin.password_hash):
            return None

        # 旧版 salt$sha256 哈希：验证成功后透明升级为 bcrypt（不改 is_default）
        if needs_password_rehash(admin.password_hash):
            try:
                config_db_manager.update_admin_password(
                    admin.id, hash_password(password), clear_default=False
                )
            except Exception:
                logger.warning("超管旧版密码哈希升级失败（admin_id=%s），下次登录重试", admin.id)

        return admin
    
    def create_access_token(
        self,
        admin_id: int,
        username: str,
        expires_delta: Optional[timedelta] = None
    ) -> str:
        """
        创建超管访问令牌
        
        Args:
            admin_id: 超管ID
            username: 用户名
            expires_delta: 过期时间增量
            
        Returns:
            JWT令牌字符串
        """
        if expires_delta:
            expire = datetime.now(UTC) + expires_delta
        else:
            expire = datetime.now(UTC) + timedelta(days=self.ACCESS_TOKEN_EXPIRE_DAYS)
        
        to_encode = {
            "sub": str(admin_id),
            "username": username,
            "type": self.TOKEN_TYPE,
            "exp": expire,
            "iat": datetime.now(UTC)
        }
        
        encoded_jwt = jwt.encode(
            to_encode,
            self._get_secret_key(),
            algorithm=self.ALGORITHM
        )
        
        return encoded_jwt
    
    def decode_token(self, token: str) -> Optional[Dict[str, Any]]:
        """
        解码并验证令牌
        
        Args:
            token: JWT令牌
            
        Returns:
            解码后的payload，验证失败返回None
        """
        try:
            payload = jwt.decode(
                token,
                self._get_secret_key(),
                algorithms=[self.ALGORITHM]
            )
            
            # 验证令牌类型
            if payload.get("type") != self.TOKEN_TYPE:
                return None
            
            return payload
            
        except JWTError:
            return None
    
    async def get_current_admin(
        self,
        request: Request,
        credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer(auto_error=False))
    ) -> ConfigAdmin:
        """
        获取当前登录的超管（FastAPI依赖）
        
        Usage:
            @router.get("/admin-only")
            async def admin_endpoint(admin: ConfigAdmin = Depends(config_admin_auth.get_current_admin)):
                return {"message": f"Hello {admin.username}"}
        
        Args:
            request: FastAPI请求对象
            credentials: HTTP认证凭证
            
        Returns:
            ConfigAdmin对象
            
        Raises:
            HTTPException: 认证失败时抛出401错误
        """
        credentials_exception = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的认证凭证",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
        # 检查是否有认证头
        if not credentials:
            raise credentials_exception
        
        token = credentials.credentials
        # 令牌解码（含密钥缓存读取）与查库放线程池，避免阻塞事件循环
        payload = await asyncio.to_thread(self.decode_token, token)
        
        if payload is None:
            raise credentials_exception
        
        # 获取管理员ID
        admin_id = payload.get("sub")
        if admin_id is None:
            raise credentials_exception
        try:
            admin_pk = int(admin_id)
        except (TypeError, ValueError):
            raise credentials_exception
        
        # 查询管理员
        admin = await asyncio.to_thread(config_db_manager.get_admin_by_id, admin_pk)
        if admin is None:
            raise credentials_exception
        
        if not admin.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="账号已被禁用"
            )
        
        return admin
    
    def login(
        self,
        username: str,
        password: str,
        ip_address: Optional[str] = None
    ) -> ConfigAdminToken:
        """
        超管登录
        
        Args:
            username: 用户名
            password: 密码
            ip_address: 登录IP地址
            
        Returns:
            ConfigAdminToken对象
            
        Raises:
            HTTPException: 登录失败时抛出401错误
        """
        admin = self.authenticate_admin(username, password)
        
        if not admin:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户名或密码错误",
                headers={"WWW-Authenticate": "Bearer"},
            )
        
        # 更新登录信息
        config_db_manager.update_admin_login(admin.id, ip_address or "")
        
        # 记录登录日志
        config_db_manager.add_audit_log(
            admin_id=admin.id,
            admin_username=admin.username,
            action="login",
            target_type="admin",
            target_id=str(admin.id),
            ip_address=ip_address
        )
        
        # 创建令牌
        access_token = self.create_access_token(
            admin_id=admin.id,
            username=admin.username
        )
        
        # 检查是否使用默认密码（以库中 is_default 标记为准；改密成功后会被清除）
        is_default = bool(getattr(admin, 'is_default', False))
        security_warning = None
        if is_default:
            security_warning = "警告：您正在使用默认密码，请立即修改密码以确保安全！"
        
        return ConfigAdminToken(
            access_token=access_token,
            token_type="bearer",
            expires_in=self.ACCESS_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
            admin_id=admin.id,
            username=admin.username,
            is_default_password=is_default,
            security_warning=security_warning
        )
    
    def logout(self, admin: ConfigAdmin, ip_address: Optional[str] = None) -> None:
        """
        超管登出
        
        记录登出日志（JWT令牌本身无法失效，只能等过期）
        
        Args:
            admin: 当前超管
            ip_address: IP地址
        """
        config_db_manager.add_audit_log(
            admin_id=admin.id,
            admin_username=admin.username,
            action="logout",
            target_type="admin",
            target_id=str(admin.id),
            ip_address=ip_address
        )

    def change_password(
        self,
        admin: ConfigAdmin,
        old_password: str,
        new_password: str,
        ip_address: Optional[str] = None,
    ) -> None:
        """
        超管修改自己的密码

        - 校验旧密码，错误返回 400
        - 新密码至少 8 位，不足返回 400
        - 成功后写 bcrypt 哈希、清除 is_default 标记，并记录审计日志（不记录任何口令值）
        """
        if not old_password or not verify_password(old_password, admin.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="旧密码错误"
            )
        if not new_password or len(new_password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="新密码长度不能少于8个字符"
            )
        new_hash = hash_password(new_password)
        config_db_manager.update_admin_password(admin.id, new_hash, clear_default=True)
        config_db_manager.add_audit_log(
            admin_id=admin.id,
            admin_username=admin.username,
            action="change_password",
            target_type="admin",
            target_id=str(admin.id),
            ip_address=ip_address,
        )


# 全局配置库超管认证实例
config_admin_auth = ConfigAdminAuth()


# 快捷依赖函数
def require_config_admin(
    admin: ConfigAdmin = Depends(config_admin_auth.get_current_admin)
) -> ConfigAdmin:
    """
    要求配置库超管权限的快捷依赖
    
    Usage:
        @router.post("/setup-database")
        async def setup_database(admin: ConfigAdmin = Depends(require_config_admin)):
            # 只有超管可以访问
            pass
    """
    return admin
