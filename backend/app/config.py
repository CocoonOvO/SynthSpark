"""
配置管理模块
使用 Pydantic Settings 管理配置，支持环境变量与 .env

配置真相约定：
- 进程/启动级配置（DEBUG、CORS、上传上限与目录、限流、JWT、可信代理、日志级别）统一由本模块（环境变量）提供
- 运行期内容配置（站点配置 site_config、配置库超管 JWT 密钥 jwt_secret_key）由配置库 config.db 提供
"""
import json
from functools import lru_cache
from typing import Annotated, List
from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """应用配置类"""
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )
    
    # 应用基础配置
    APP_NAME: str = "SynthSpark"
    DEBUG_MODE: bool = False  # 默认关闭；生产/本地需显式在 .env 设 DEBUG_MODE=true 才开放 /api/docs
    VERSION: str = "0.1.0"
    LOG_LEVEL: str = "INFO"
    
    # 安全配置
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30 * 24 * 60  # 30天
    # 可信反向代理列表（逗号分隔的 IP/CIDR，如 "127.0.0.1,10.0.0.0/8"）；
    # 默认空 = 不信任任何转发头，客户端 IP 只取直连对端地址
    TRUSTED_PROXIES: str = ""
    
    # CORS 允许来源：可用环境变量覆盖（逗号分隔字符串或 JSON 数组）；默认保留本地开发端口
    ALLOWED_ORIGINS: Annotated[List[str], NoDecode] = [
        "http://localhost:5173",
        "http://localhost:5174",
        "http://localhost:5175",
        "http://localhost:5176",
        "http://localhost:5177",
        "http://localhost:5178",
        "http://localhost:5179",
        "http://localhost:5180",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
        "http://127.0.0.1:5175",
        "http://127.0.0.1:5176",
        "http://127.0.0.1:5177",
        "http://127.0.0.1:5178",
        "http://127.0.0.1:5179",
        "http://127.0.0.1:5180",
        "http://127.0.0.1:3000"
    ]

    @field_validator("ALLOWED_ORIGINS", mode="before")
    @classmethod
    def _parse_allowed_origins(cls, value):
        """支持逗号分隔字符串或 JSON 数组字符串（NoDecode 关闭 pydantic-settings 的自动 JSON 解码）"""
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        return [str(item).strip() for item in parsed if str(item).strip()]
                except ValueError:
                    pass
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value
    
    # 文件上传配置（upload 路由与 utils.files 统一从 Settings 读取）
    MAX_UPLOAD_SIZE: int = 10 * 1024 * 1024  # 10MB
    UPLOAD_DIR: str = "./uploads"
    
    # 限流配置 (slowapi格式: "次数/时间单位")
    RATE_LIMIT_LOGIN: str = "5/minute"           # 登录接口限流
    RATE_LIMIT_REGISTER: str = "3/minute"        # 注册接口限流
    RATE_LIMIT_EXEMPT_IPS: List[str] = ["127.0.0.1", "::1"]  # 不受限流的IP列表

    # 任务板进程内调度器检查间隔（秒；随应用 lifespan 启停）
    TASK_SCHEDULER_INTERVAL_SECONDS: int = 60


@lru_cache
def get_settings() -> Settings:
    """获取配置单例"""
    return Settings()
