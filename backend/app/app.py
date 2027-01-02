"""
FastAPI 应用实例创建
"""
import asyncio
import time
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

from fastapi.responses import JSONResponse

from .config import get_settings
from .db_manager import db_manager
from .errors import build_error_payload, log_exception
from .logging_config import configure_logging, redact_secrets
from .utils.ip import get_client_ip

# 统一日志初始化（级别由 Settings.LOG_LEVEL 控制，默认 INFO）
configure_logging()
logger = logging.getLogger(__name__)

# 创建限流器
limiter = Limiter(key_func=get_remote_address)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    应用生命周期管理
    
    - 启动时: 初始化配置库(SQLite)
    - 关闭时: 清理资源
    
    注意：业务数据库(PostgreSQL/SQLite)不会自动初始化，
    需要通过 /api/admin 接口配置后才会连接
    """
    from .config_db import config_db_manager
    from .config_db.auth import config_admin_auth
    from .prerender import prerender_scheduler, prerender_service
    from .task_scheduler import task_scheduler
    
    settings = get_settings()
    
    # 1. 初始化SQLite配置库（内部放线程池，不阻塞事件循环）
    await config_db_manager.initialize()
    # 预热超管 jwt 密钥缓存（后续受保护请求不再每次读盘）
    await asyncio.to_thread(config_admin_auth.warm_secret_cache)
    logger.info("配置库(SQLite)初始化完成")
    
    # 2. 检查是否有业务数据库配置（配置库读取放线程池）
    if await asyncio.to_thread(config_db_manager.has_database_config):
        logger.info("检测到业务数据库配置，尝试连接...")
        try:
            # 获取数据库配置并创建适配器实例
            db_config = await asyncio.to_thread(config_db_manager.get_active_database_config)
            if db_config:
                from .db_manager import db_manager
                
                # 使用 db_manager 初始化业务数据库
                await db_manager.init_biz_db(
                    db_config.get_connection_string(),
                    schema=getattr(db_config, 'db_schema', 'public') or 'public'
                )
                
                # 更新连接状态
                await asyncio.to_thread(
                    config_db_manager.update_database_connection_status,
                    db_config.id,
                    is_connected=True,
                )
                
                logger.info("业务数据库连接成功")
        except Exception as e:
            logger.warning("业务数据库连接失败: %s", redact_secrets(str(e)))
            logger.info("请使用配置库超管账号访问 /api/admin/database 配置数据库")
    else:
        logger.info("业务数据库未配置，请访问 /api/admin/setup-status 查看状态")
        logger.info("请使用配置库超管账号登录后配置业务数据库")
    
    logger.info(f"应用 {settings.APP_NAME} v{settings.VERSION} 启动成功")

    # 启动任务板进程内调度器（业务库未就绪时自动跳过本轮，不阻塞启动）
    task_scheduler.start()
    # 启动独立 SEO 预渲染：触发后台合并扫描 + 周期扫描（SEO 开关默认关闭时只读配置即返回）
    prerender_service.start()
    prerender_scheduler.start()
    
    yield
    
    # 关闭时清理 - 统一使用 db_manager 关闭所有连接，并关闭配置库持久连接
    from .db_manager import db_manager
    await task_scheduler.stop()
    await prerender_scheduler.stop()
    await prerender_service.stop()
    await db_manager.close()
    await asyncio.to_thread(config_db_manager.close)
    logger.info("应用关闭，资源已清理")


def create_app() -> FastAPI:
    """
    创建FastAPI应用实例
    
    Returns:
        FastAPI应用实例
    """
    settings = get_settings()
    
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.VERSION,
        description="SynthSpark - AI辅助博客站点后端API",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.DEBUG_MODE else None,
        redoc_url="/api/redoc" if settings.DEBUG_MODE else None,
        openapi_url="/api/openapi.json" if settings.DEBUG_MODE else None,
    )
    
    # 配置CORS中间件
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 配置限流
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    
    # 请求日志中间件
    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        """
        记录请求日志
        
        - 记录请求方法和路径
        - 记录处理时间
        - 记录客户端IP
        """
        start_time = time.time()
        
        # 获取客户端IP（统一走可信代理校验逻辑，默认忽略可伪造的转发头）
        client_ip = get_client_ip(request)
        
        # 记录请求开始（DEBUG 级别，减少生产访问日志噪音）
        logger.debug(f"[{client_ip}] {request.method} {request.url.path} - 开始处理")
        
        try:
            response = await call_next(request)
            
            # 计算处理时间
            process_time = time.time() - start_time
            
            # 记录请求完成
            logger.info(
                f"[{client_ip}] {request.method} {request.url.path} - "
                f"状态: {response.status_code} - 耗时: {process_time:.3f}s"
            )
            
            # 添加处理时间到响应头
            response.headers["X-Process-Time"] = str(process_time)
            
            return response
            
        except Exception:
            # 统一由外层 error_handler 记录（脱敏 + 按错误语义映射状态码）
            raise

    # 错误处理中间件（集中异常映射：DB 故障 503 / 冲突 409/400 / 其余 500，DEBUG 才带详情）
    @app.middleware("http")
    async def error_handler(request: Request, call_next):
        """
        全局错误处理中间件

        - 集中映射数据库不可用 → 503、唯一/FK 冲突 → 409、数据格式 → 400、未预期异常 → 500
        - 生产模式返回通用错误；DEBUG 模式返回脱敏后的详细错误
        - 日志经 redact_secrets 脱敏，不泄露口令/连接串/密钥
        """
        try:
            return await call_next(request)
        except Exception as e:
            settings = get_settings()
            status_code, payload = build_error_payload(e, settings.DEBUG_MODE)
            prefix = f"[{get_client_ip(request)}] {request.method} {request.url.path} -"
            log_exception(e, status_code, prefix=prefix)
            return JSONResponse(status_code=status_code, content=payload)
    
    return app


# 创建应用实例
app = create_app()
