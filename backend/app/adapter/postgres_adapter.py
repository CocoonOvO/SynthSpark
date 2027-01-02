"""
PostgreSQL 业务库适配器
用于存储业务数据：用户、文章、标签、分组等
使用 asyncpg 实现异步操作
"""
import asyncio
import contextvars
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Union, List
import asyncpg
from pydantic import BaseModel

from ..errors import AppError, DatabaseUnavailableError
from ..logging_config import redact_secrets
from .base import BaseAdapter

logger = logging.getLogger(__name__)


def _canonical_uuid(value: Any) -> Optional[str]:
    """把值规范化为标准小写 UUID 文本；非法返回 None"""
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, TypeError, AttributeError):
        return None


class PostgresAdapter(BaseAdapter):
    """
    PostgreSQL 业务数据库适配器
    
    存储内容：
    - 用户数据 (users)
    - 文章数据 (posts)
    - 标签数据 (tags)
    - 分组数据 (groups)
    - 文章-标签关联 (post_tags)
    
    支持自定义schema，便于多租户或多项目隔离
    """
    
    # 表名常量
    TABLE_USERS = "users"
    TABLE_POSTS = "posts"
    TABLE_TAGS = "tags"
    TABLE_GROUPS = "groups"
    TABLE_POST_TAGS = "post_tags"
    TABLE_COMMENTS = "comments"
    TABLE_LIKES = "likes"
    TABLE_EXTERNAL_LINKS = "external_links"
    TABLE_USER_API_TOKENS = "user_api_tokens"
    TABLE_TASK_SCHEDULES = "task_schedules"
    TABLE_TASKS = "tasks"

    TASK_JSON_FIELDS = ("target_tags", "post_requirements", "allowed_user_ids", "submitted_post_ids")
    SCHEDULE_JSON_FIELDS = ("target_tags", "post_requirements", "allowed_user_ids")
    TASK_DT_FIELDS = ("created_at", "updated_at", "claimed_at", "completed_at", "cancelled_at")
    SCHEDULE_DT_FIELDS = ("run_at", "next_run_at", "last_run_at", "created_at", "updated_at")
    
    # 所有表名列表
    ALL_TABLES = [
        TABLE_USERS, TABLE_POSTS, TABLE_TAGS, TABLE_GROUPS, TABLE_POST_TAGS,
        TABLE_COMMENTS, TABLE_LIKES, TABLE_EXTERNAL_LINKS, TABLE_USER_API_TOKENS,
        TABLE_TASK_SCHEDULES, TABLE_TASKS,
    ]
    
    def __init__(self, dsn: str, schema: str = "public"):
        """
        初始化适配器
        
        Args:
            dsn: PostgreSQL 连接字符串
                 格式: postgresql://user:password@host:port/database
            schema: PostgreSQL schema名称，默认为"public"
        """
        self.dsn = dsn
        self._schema = schema
        self._pool: Optional[asyncpg.Pool] = None
        # 列名缓存：{表全名: (列名集合, 列名集合)}
        # 只用于 sort_by 白名单（标识符无法参数化，只能拼进 SQL）
        self._columns_cache: dict[str, tuple[set, set]] = {}
        # 当前协程的事务连接（contextvar 保证并发请求互不串连接）
        self._tx_var: contextvars.ContextVar = contextvars.ContextVar(
            f"postgres_tx_{id(self)}", default=None
        )
    
    @property
    def schema(self) -> str:
        """获取数据库schema名称"""
        return self._schema
    
    def _normalize_dsn(self, dsn: str) -> str:
        """
        标准化DSN格式
        
        将 postgresql+asyncpg:// 转换为 postgresql://
        因为asyncpg只接受 postgresql:// 或 postgres:// 格式
        
        Args:
            dsn: 原始DSN字符串
            
        Returns:
            标准化后的DSN字符串
        """
        if dsn.startswith("postgresql+asyncpg://"):
            return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        elif dsn.startswith("postgres+asyncpg://"):
            return dsn.replace("postgres+asyncpg://", "postgresql://", 1)
        return dsn
    
    # 允许的表名白名单（防止SQL注入）
    VALID_TABLES = {
        'users', 'posts', 'tags', 'groups', 'post_tags', 'comments', 'likes',
        'external_links',  # 外链表（工具页面）
        'user_api_tokens',  # 用户 API 令牌表
        'task_schedules',  # 任务板：定时/周期任务排程
        'tasks',  # 任务板：任务
    }
    
    def _get_table_name(self, table: str) -> str:
        """
        获取带schema的完整表名
        
        进行表名白名单校验，防止SQL注入攻击
        支持两种格式：
        1. 纯表名（如 'posts'）-> 返回 '{schema}.posts'
        2. 带schema前缀（如 'custom.metadata'）-> 直接返回，只校验表名部分
        """
        # 检查是否已包含schema前缀
        if '.' in table:
            # 分离schema和表名
            parts = table.split('.')
            if len(parts) != 2:
                raise ValueError(f"Invalid table name format: {table}. Expected 'schema.table' or 'table'")
            schema_part, table_part = parts
            # 验证schema和表名格式（只允许字母、数字、下划线）
            if not schema_part.replace('_', '').isalnum():
                raise ValueError(f"Invalid schema name format: {schema_part}")
            if not table_part.replace('_', '').isalnum():
                raise ValueError(f"Invalid table name format: {table_part}")
            # 表名白名单校验（只校验表名部分）
            if table_part not in self.VALID_TABLES:
                raise ValueError(f"Invalid table name: {table_part}. Must be one of: {', '.join(sorted(self.VALID_TABLES))}")
            return table
        else:
            # 纯表名，使用当前schema
            # 表名白名单校验
            if table not in self.VALID_TABLES:
                raise ValueError(f"Invalid table name: {table}. Must be one of: {', '.join(sorted(self.VALID_TABLES))}")
            # 额外的表名格式校验（只允许字母、数字、下划线）
            if not table.replace('_', '').isalnum():
                raise ValueError(f"Invalid table name format: {table}")
            return f"{self.schema}.{table}"

    async def connect(self) -> None:
        """建立数据库连接池

        支持多种连接策略：
        1. 标准TCP连接
        2. 禁用SSL的TCP连接（本地开发环境）
        3. 带SSL的TCP连接（生产环境）

        在Windows环境下，可能需要特殊处理
        """
        import os
        import sys
        import ssl

        # 标准化DSN格式
        normalized_dsn = self._normalize_dsn(self.dsn)

        # 检查是否需要禁用SSL（本地开发环境）
        disable_ssl = os.getenv("POSTGRES_DISABLE_SSL", "").lower() in ("true", "1", "yes")

        # 连接配置选项
        connect_options = {
            "min_size": 1,  # 减小连接池大小，便于测试
            "max_size": 10,
            "command_timeout": 60,
        }

        # 在Windows环境下，添加特殊处理
        if sys.platform == "win32":
            # Windows下可能需要禁用某些优化
            connect_options["server_settings"] = {
                "jit": "off",  # 禁用JIT，避免某些兼容性问题
            }

        # 尝试不同的连接策略
        connection_strategies = []

        # 策略1: 标准连接（根据环境变量决定是否禁用SSL）
        if disable_ssl:
            connection_strategies.append(("禁用SSL", {"ssl": False}))
        else:
            connection_strategies.append(("标准", {}))

        # 策略2: 如果标准连接失败，尝试相反的策略
        if not disable_ssl:
            connection_strategies.append(("禁用SSL", {"ssl": False}))
        else:
            connection_strategies.append(("标准", {}))

        # 策略3: 使用不验证证书的SSL（某些云数据库需要）
        if not disable_ssl:
            ssl_context = ssl.create_default_context()
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE
            connection_strategies.append(("SSL不验证证书", {"ssl": ssl_context}))

        last_error = None
        for strategy_name, ssl_options in connection_strategies:
            for attempt in range(2):  # 每种策略重试2次
                try:
                    options = {**connect_options, **ssl_options}
                    self._pool = await asyncpg.create_pool(
                        normalized_dsn,
                        **options
                    )
                    # 测试连接
                    async with self._pool.acquire() as conn:
                        await conn.fetchrow("SELECT 1")
                    logger.info(f"[PostgreSQL] 使用 '{strategy_name}' 策略连接成功")
                    return  # 连接成功
                except Exception as e:
                    last_error = e
                    if attempt < 1:  # 不是最后一次尝试
                        import asyncio
                        await asyncio.sleep(0.3)

        # 所有尝试都失败了
        raise RuntimeError(f"无法连接到PostgreSQL数据库: {last_error}")
    
    async def disconnect(self) -> None:
        """关闭数据库连接池"""
        if self._pool:
            await self._pool.close()
            self._pool = None
    
    @property
    def pool(self) -> Optional[asyncpg.Pool]:
        """获取数据库连接池"""
        return self._pool
    
    def _wrap_db_error(self, exc: Exception) -> DatabaseUnavailableError:
        """把底层连接/执行异常统一转为 503 语义（约束/数据格式错误原样透传）"""
        return DatabaseUnavailableError(error=str(exc))

    async def _execute(self, query: str, *args) -> str:
        """执行SQL语句（不返回结果）；事务中复用事务连接"""
        tx_conn = self._tx_var.get()
        try:
            if tx_conn is not None:
                return await tx_conn.execute(query, *args)
            if not self._pool:
                raise DatabaseUnavailableError(error="数据库连接尚未建立")
            async with self._pool.acquire() as conn:
                return await conn.execute(query, *args)
        except (
            AppError,
            asyncpg.IntegrityConstraintViolationError,
            asyncpg.DataError,
        ):
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            ConnectionError,
            TimeoutError,
            asyncio.TimeoutError,
            OSError,
            RuntimeError,
        ) as e:
            logger.warning("[PostgreSQL] 执行失败: %s", redact_secrets(str(e)))
            raise self._wrap_db_error(e) from e

    async def _fetchrow(self, query: str, *args) -> Optional[asyncpg.Record]:
        """获取单行结果；事务中复用事务连接"""
        tx_conn = self._tx_var.get()
        try:
            if tx_conn is not None:
                return await tx_conn.fetchrow(query, *args)
            if not self._pool:
                raise DatabaseUnavailableError(error="数据库连接尚未建立")
            async with self._pool.acquire() as conn:
                return await conn.fetchrow(query, *args)
        except (
            AppError,
            asyncpg.IntegrityConstraintViolationError,
            asyncpg.DataError,
        ):
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            ConnectionError,
            TimeoutError,
            asyncio.TimeoutError,
            OSError,
            RuntimeError,
        ) as e:
            logger.warning("[PostgreSQL] 查询失败: %s", redact_secrets(str(e)))
            raise self._wrap_db_error(e) from e

    async def _fetch(self, query: str, *args) -> List[asyncpg.Record]:
        """获取多行结果；事务中复用事务连接"""
        tx_conn = self._tx_var.get()
        try:
            if tx_conn is not None:
                return await tx_conn.fetch(query, *args)
            if not self._pool:
                raise DatabaseUnavailableError(error="数据库连接尚未建立")
            async with self._pool.acquire() as conn:
                return await conn.fetch(query, *args)
        except (
            AppError,
            asyncpg.IntegrityConstraintViolationError,
            asyncpg.DataError,
        ):
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            ConnectionError,
            TimeoutError,
            asyncio.TimeoutError,
            OSError,
            RuntimeError,
        ) as e:
            logger.warning("[PostgreSQL] 查询失败: %s", redact_secrets(str(e)))
            raise self._wrap_db_error(e) from e

    @asynccontextmanager
    async def transaction(self):
        """
        事务上下文（同一协程内共享同一事务连接；嵌套调用沿用外层事务）

        - with 块内通过 self.insert/update/delete/find/... 执行的语句都走同一连接
        - 仅“获取连接 / BEGIN / COMMIT”自身抛出的数据库异常包装为 DatabaseUnavailableError（503）
        - with 块内抛出的业务/编程异常在回滚后原样向上抛出（由上层/集中映射决定 500/409/400 等），
          与 SQLite 适配器行为保持一致；连接类异常仍由全局映射为 503
        """
        if self._tx_var.get() is not None:
            yield self
            return
        if not self._pool:
            raise DatabaseUnavailableError(error="数据库连接尚未建立")

        db_errors = (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            ConnectionError,
            TimeoutError,
            asyncio.TimeoutError,
            OSError,
            RuntimeError,
        )

        # 1) 获取连接失败 → 503
        try:
            conn = await self._pool.acquire()
        except db_errors as e:
            logger.warning("[PostgreSQL] 获取事务连接失败: %s", redact_secrets(str(e)))
            raise self._wrap_db_error(e) from e

        try:
            tx = conn.transaction()
            # 2) 开启事务失败 → 503
            try:
                await tx.start()
            except db_errors as e:
                logger.warning("[PostgreSQL] 开启事务失败: %s", redact_secrets(str(e)))
                raise self._wrap_db_error(e) from e

            token = self._tx_var.set(conn)
            try:
                yield self
            except BaseException:
                # 块内异常：回滚后原样抛出，不包装成数据库不可用
                try:
                    await tx.rollback()
                except Exception as e:
                    logger.warning("[PostgreSQL] 回滚事务失败: %s", redact_secrets(str(e)))
                raise
            else:
                # 3) 提交事务失败 → 503
                try:
                    await tx.commit()
                except db_errors as e:
                    logger.warning("[PostgreSQL] 提交事务失败: %s", redact_secrets(str(e)))
                    raise self._wrap_db_error(e) from e
            finally:
                self._tx_var.reset(token)
        finally:
            try:
                await self._pool.release(conn)
            except Exception as e:
                logger.warning("[PostgreSQL] 释放事务连接失败: %s", redact_secrets(str(e)))
    
    async def _table_columns(self, full_table: str) -> tuple[set, set]:
        """
        取某张表的真实列名（缓存）

        Returns:
            (小写原文列名集合, 小写列名集合)
        """
        cached = self._columns_cache.get(full_table)
        if cached is not None:
            return cached

        schema, table = full_table.split(".", 1)
        rows = await self._fetch("""
            SELECT column_name FROM information_schema.columns
            WHERE table_name = $1
              AND table_schema = CASE WHEN $2 LIKE '%%:%%' THEN CURRENT_SCHEMA() ELSE $2 END
        """, table, schema)
        raw = {r["column_name"] for r in rows}
        result = (raw, {name.lower() for name in raw})
        self._columns_cache[full_table] = result
        return result

    async def _validate_sort_by(self, full_table: str, sort_by: Optional[str]) -> None:
        """
        校验排序字段确实是目标表上存在的列

        `sort_by` 无法用占位符传递，只能字符串拼进 ORDER BY；不校验的话
        非法取值会变成 asyncpg 的 UndefinedColumnError（对外 500），
        空表信息时也构成拼接面。这里按信息模式白名单收口，非法即抛 ValueError。
        """
        if not sort_by:
            return
        # 只接受单个标识符列名，挡掉 "a DESC; ..."、子查询等形态
        if not sort_by.isidentifier():
            raise ValueError(f"非法的排序字段: {sort_by!r}")
        _, lowered = await self._table_columns(full_table)
        if sort_by.lower() not in lowered:
            raise ValueError(f"排序字段不存在: {sort_by!r}")

    async def create_table(self, name: str) -> dict[str, Any]:
        """
        创建业务表
        
        根据表名自动创建对应的表结构，支持自定义schema
        """
        # 构建完整的表名（包含schema）
        full_table_name = f"{self.schema}.{name}"
        
        if name == self.TABLE_USERS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    username VARCHAR(50) UNIQUE NOT NULL,
                    email VARCHAR(255) UNIQUE,
                    hashed_password VARCHAR(255) NOT NULL,
                    display_name VARCHAR(100),
                    avatar_url TEXT,
                    bio TEXT,
                    user_type VARCHAR(10) DEFAULT 'user',
                    agent_model VARCHAR(50),
                    agent_provider VARCHAR(50),
                    agent_config JSONB,
                    is_active BOOLEAN DEFAULT TRUE,
                    is_superuser BOOLEAN DEFAULT FALSE,
                    token_version INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)
        
        elif name == self.TABLE_GROUPS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    name VARCHAR(50) UNIQUE NOT NULL,
                    description TEXT,
                    icon TEXT,
                    sort_order INTEGER DEFAULT 0,
                    post_count INTEGER DEFAULT 0,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)
        
        elif name == self.TABLE_TAGS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    name VARCHAR(50) UNIQUE NOT NULL,
                    description TEXT,
                    color VARCHAR(7),
                    post_count INTEGER DEFAULT 0,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)
        
        elif name == self.TABLE_POSTS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    title VARCHAR(200) NOT NULL,
                    slug VARCHAR(100) UNIQUE,
                    content TEXT NOT NULL,
                    introduction TEXT,
                    cover_image TEXT,
                    status VARCHAR(20) DEFAULT 'draft',
                    author_id UUID REFERENCES {self.schema}.users(id) ON DELETE CASCADE,
                    group_id UUID REFERENCES {self.schema}.groups(id) ON DELETE SET NULL,
                    view_count INTEGER DEFAULT 0,
                    like_count INTEGER DEFAULT 0,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    published_at TIMESTAMP WITH TIME ZONE
                )
            """)
        
        elif name == self.TABLE_POST_TAGS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    post_id UUID REFERENCES {self.schema}.posts(id) ON DELETE CASCADE,
                    tag_id UUID REFERENCES {self.schema}.tags(id) ON DELETE CASCADE,
                    PRIMARY KEY (post_id, tag_id)
                )
            """)
        
        elif name == self.TABLE_COMMENTS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    post_id UUID NOT NULL REFERENCES {self.schema}.posts(id) ON DELETE CASCADE,
                    author_id UUID REFERENCES {self.schema}.users(id) ON DELETE CASCADE,
                    author_name VARCHAR(50),
                    author_email VARCHAR(254),
                    ip_address INET,
                    content TEXT NOT NULL,
                    parent_id UUID REFERENCES {self.schema}.comments(id) ON DELETE CASCADE,
                    is_deleted BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)

        elif name == self.TABLE_LIKES:
            # 点赞表（登录与匿名点赞均落库 IP，供后续统计分析）
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    post_id UUID NOT NULL REFERENCES {self.schema}.posts(id) ON DELETE CASCADE,
                    user_id UUID REFERENCES {self.schema}.users(id) ON DELETE CASCADE,
                    anonymous_token TEXT,
                    like_type VARCHAR(20) DEFAULT 'user',
                    ip_address INET NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)
        
        elif name == self.TABLE_EXTERNAL_LINKS:
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    name VARCHAR(100) NOT NULL,
                    url TEXT NOT NULL,
                    cover_image TEXT,
                    sort_order INTEGER DEFAULT 0,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)
        
        elif name == 'user_api_tokens':
            # 用户 API 令牌表（与既有 PG schema 对齐；本仓库暂时没有读写接口）
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    user_id UUID NOT NULL REFERENCES {self.schema}.users(id) ON DELETE CASCADE,
                    name VARCHAR(100) NOT NULL,
                    token_hash VARCHAR(255) UNIQUE NOT NULL,
                    scopes JSONB,
                    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    created_by UUID,
                    revoked BOOLEAN DEFAULT FALSE,
                    last_used_at TIMESTAMP WITH TIME ZONE,
                    UNIQUE(user_id, name)
                )
            """)

        elif name == self.TABLE_TASK_SCHEDULES:
            # 任务板：定时（once）/周期（periodic）任务排程（旧库幂等建表）
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    kind VARCHAR(20) NOT NULL,
                    title VARCHAR(200) NOT NULL,
                    description TEXT NOT NULL,
                    target_group_id UUID REFERENCES {self.schema}.groups(id) ON DELETE SET NULL,
                    target_tags JSONB NOT NULL DEFAULT '[]'::jsonb,
                    target_post_count INTEGER,
                    post_requirements JSONB NOT NULL DEFAULT '[]'::jsonb,
                    allowed_user_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
                    run_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    interval_value INTEGER,
                    unit VARCHAR(10),
                    unique_flag BOOLEAN NOT NULL DEFAULT FALSE,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    next_run_at TIMESTAMP WITH TIME ZONE,
                    last_run_at TIMESTAMP WITH TIME ZONE,
                    last_task_id UUID,
                    last_result VARCHAR(20),
                    created_by UUID NOT NULL REFERENCES {self.schema}.users(id) ON DELETE CASCADE,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """)

        elif name == self.TABLE_TASKS:
            # 任务板：任务（模板字段快照 + 状态机；schedule_id 关联生成来源排程）
            await self._execute(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    title VARCHAR(200) NOT NULL,
                    description TEXT NOT NULL,
                    publisher_id UUID NOT NULL REFERENCES {self.schema}.users(id) ON DELETE CASCADE,
                    target_group_id UUID REFERENCES {self.schema}.groups(id) ON DELETE SET NULL,
                    target_tags JSONB NOT NULL DEFAULT '[]'::jsonb,
                    target_post_count INTEGER,
                    post_requirements JSONB NOT NULL DEFAULT '[]'::jsonb,
                    allowed_user_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
                    status VARCHAR(20) NOT NULL DEFAULT 'open',
                    progress TEXT NOT NULL DEFAULT '',
                    claimer_id UUID REFERENCES {self.schema}.users(id) ON DELETE SET NULL,
                    submitted_post_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
                    schedule_id UUID REFERENCES {self.schema}.task_schedules(id) ON DELETE SET NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    claimed_at TIMESTAMP WITH TIME ZONE,
                    completed_at TIMESTAMP WITH TIME ZONE,
                    cancelled_at TIMESTAMP WITH TIME ZONE
                )
            """)
        
        else:
            return {"success": False, "error": f"Unknown table: {name}"}
        
        return {"success": True, "message": f"Table '{full_table_name}' created"}
    
    async def drop_table(self, name: str) -> dict[str, Any]:
        """删除表"""
        await self._execute(f"DROP TABLE IF EXISTS {name}")
        return {"success": True, "message": f"Table '{name}' dropped"}
    
    async def insert(self, table: str, data: Union[BaseModel, dict]) -> dict[str, Any]:
        """
        插入数据
        
        自动处理 Pydantic 模型和字典
        返回完整数据（包含数据库生成的字段如created_at）
        """
        if isinstance(data, BaseModel):
            data_dict = data.model_dump(exclude_unset=True)
        else:
            data_dict = data.copy()
        
        # 处理特殊字段
        if "agent_config" in data_dict and isinstance(data_dict["agent_config"], dict):
            data_dict["agent_config"] = json.dumps(data_dict["agent_config"])
        # INET 列不接受空串：直接调用适配器未传 IP 时用回环地址兜底
        if table in (self.TABLE_LIKES, self.TABLE_COMMENTS) and "ip_address" in data_dict and not data_dict["ip_address"]:
            data_dict["ip_address"] = "127.0.0.1"
        
        # 处理datetime字符串转换为datetime对象
        from datetime import datetime
        for key in ["created_at", "updated_at", "published_at"]:
            if key in data_dict and isinstance(data_dict[key], str):
                try:
                    # 尝试解析ISO格式时间字符串
                    data_dict[key] = datetime.fromisoformat(data_dict[key].replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    # 如果解析失败，删除该字段让数据库使用默认值
                    del data_dict[key]
        
        # 构建SQL
        columns = list(data_dict.keys())
        placeholders = [f"${i+1}" for i in range(len(columns))]
        values = list(data_dict.values())
        
        full_table = self._get_table_name(table)
        query = f"""
            INSERT INTO {full_table} ({', '.join(columns)})
            VALUES ({', '.join(placeholders)})
            RETURNING *
        """

        async with self.transaction():
            row = await self._fetchrow(query, *values)
            # 文章归属分组时同事务重算该组缓存篇数（真实行数口径）
            if table == self.TABLE_POSTS and data_dict.get("group_id"):
                await self._recompute_group_count(str(data_dict["group_id"]))

        # 转换为字典并处理特殊字段
        result = dict(row)
        
        # 处理JSON字段
        if "agent_config" in result and result["agent_config"]:
            result["agent_config"] = json.loads(result["agent_config"])
        
        # 将UUID转为字符串
        for key in ["id", "author_id", "group_id", "post_id", "tag_id", "parent_id"]:
            if key in result and result[key]:
                result[key] = str(result[key])
        
        # 处理datetime字段
        for key in ["created_at", "updated_at", "published_at"]:
            if key in result and result[key]:
                result[key] = result[key].isoformat() if hasattr(result[key], 'isoformat') else result[key]
        
        return {"success": True, "id": str(result["id"]), "data": result}
    
    async def get(self, table: str, id: Union[str, int]) -> dict[str, Any]:
        """
        根据ID获取数据

        - 非法 UUID（asyncpg.DataError）→ not found（调用方返回 404）
        - 其余数据库故障（连接失败/执行异常）→ 抛 DatabaseUnavailableError（503），
          不再伪装成“记录不存在”
        """
        full_table = self._get_table_name(table)
        query = f"SELECT * FROM {full_table} WHERE id = $1"
        try:
            row = await self._fetchrow(query, id)
        except asyncpg.DataError:
            return {"success": False, "error": f"Record not found in {table}: invalid id"}

        if row is None:
            return {"success": False, "error": f"Record not found in {table}"}

        # 转换为字典
        data = dict(row)

        # 处理JSON字段
        if "agent_config" in data and data["agent_config"]:
            data["agent_config"] = json.loads(data["agent_config"])

        # 将UUID转为字符串
        for key in ["id", "author_id", "group_id", "post_id", "tag_id", "parent_id"]:
            if key in data and data[key]:
                data[key] = str(data[key])

        return {"success": True, "data": data}
    
    async def update(self, table: str, id: Union[str, int], data: dict) -> dict[str, Any]:
        """更新数据"""
        if not data:
            return {"success": False, "error": "No data to update"}
        
        # 处理特殊字段
        if "agent_config" in data and isinstance(data["agent_config"], dict):
            data["agent_config"] = json.dumps(data["agent_config"])
        
        # 处理datetime字符串转换为datetime对象
        for key in ["created_at", "updated_at", "published_at"]:
            if key in data and isinstance(data[key], str):
                try:
                    # 尝试解析ISO格式时间字符串
                    data[key] = datetime.fromisoformat(data[key].replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    # 如果解析失败，删除该字段
                    del data[key]
        
        # 自动更新 updated_at（统一 aware UTC，避免 naive 时间被按会话时区解释）
        if table in [self.TABLE_USERS, self.TABLE_POSTS, self.TABLE_GROUPS]:
            data["updated_at"] = datetime.now(timezone.utc)
        
        # 构建SET子句
        columns = list(data.keys())
        set_clause = ", ".join([f"{col} = ${i+2}" for i, col in enumerate(columns)])
        values = list(data.values())
        
        full_table = self._get_table_name(table)
        query = f"""
            UPDATE {full_table}
            SET {set_clause}
            WHERE id = $1
            RETURNING id
        """

        old_group_id = None
        async with self.transaction():
            if table == self.TABLE_POSTS and "group_id" in data:
                old_row = await self._fetchrow(
                    f"SELECT group_id FROM {full_table} WHERE id = $1", id
                )
                if old_row is None:
                    return {"success": False, "error": f"Record not found in {table}"}
                old_group_id = old_row["group_id"]

            row = await self._fetchrow(query, id, *values)

            if row is None:
                return {"success": False, "error": f"Record not found in {table}"}

            if table == self.TABLE_POSTS and "group_id" in data:
                new_group_id = data.get("group_id")
                if old_group_id and str(old_group_id) != str(new_group_id):
                    await self._recompute_group_count(str(old_group_id))
                if new_group_id:
                    await self._recompute_group_count(str(new_group_id))

        return {"success": True, "id": str(row["id"])}
    
    async def delete(self, table: str, id: Union[str, int]) -> dict[str, Any]:
        """
        删除数据

        - posts：同事务按关联清理 tags.post_count（递减、下限 0）并重算所属 groups.post_count
        - users：同事务清理级联删除影响到的 groups/tags 缓存与其余文章的 posts.like_count
        - 其余表：普通删除
        """
        full_table = self._get_table_name(table)
        try:
            if table == self.TABLE_POSTS:
                async with self.transaction():
                    row = await self._fetchrow(
                        f"SELECT id, group_id FROM {full_table} WHERE id = $1", id
                    )
                    if row is None:
                        return {"success": False, "error": f"Record not found in {table}"}
                    group_id = row["group_id"]
                    tag_rows = await self._fetch(
                        f"SELECT tag_id FROM {self.schema}.post_tags WHERE post_id = $1", id
                    )
                    deleted = await self._fetchrow(
                        f"DELETE FROM {full_table} WHERE id = $1 RETURNING id", id
                    )
                    if deleted is None:
                        return {"success": False, "error": f"Record not found in {table}"}
                    for tag_row in tag_rows:
                        await self._execute(
                            f"""
                            UPDATE {self.schema}.tags
                            SET post_count = GREATEST(COALESCE(post_count, 0) - 1, 0)
                            WHERE id = $1
                            """,
                            tag_row["tag_id"],
                        )
                    if group_id:
                        await self._recompute_group_count(str(group_id))
                return {"success": True, "message": f"Record deleted from {table}"}

            if table == self.TABLE_USERS:
                async with self.transaction():
                    user_row = await self._fetchrow(
                        f"SELECT id FROM {self.schema}.users WHERE id = $1", id
                    )
                    if user_row is None:
                        return {"success": False, "error": f"Record not found in {table}"}
                    post_rows = await self._fetch(
                        f"SELECT group_id FROM {self.schema}.posts WHERE author_id = $1", id
                    )
                    group_ids = sorted(
                        {str(r["group_id"]) for r in post_rows if r["group_id"] is not None}
                    )
                    tag_rows = await self._fetch(
                        f"""
                        SELECT DISTINCT pt.tag_id FROM {self.schema}.post_tags pt
                        JOIN {self.schema}.posts p ON p.id = pt.post_id
                        WHERE p.author_id = $1
                        """,
                        id,
                    )
                    tag_ids = [str(r["tag_id"]) for r in tag_rows]
                    liked_rows = await self._fetch(
                        f"SELECT DISTINCT post_id FROM {self.schema}.likes WHERE user_id = $1",
                        id,
                    )
                    liked_post_ids = [str(r["post_id"]) for r in liked_rows]
                    deleted = await self._fetchrow(
                        f"DELETE FROM {self.schema}.users WHERE id = $1 RETURNING id", id
                    )
                    if deleted is None:
                        return {"success": False, "error": f"Record not found in {table}"}
                    for gid in group_ids:
                        await self._recompute_group_count(gid)
                    for tid in tag_ids:
                        await self._execute(
                            f"""
                            UPDATE {self.schema}.tags
                            SET post_count = (
                                SELECT COUNT(*) FROM {self.schema}.post_tags
                                WHERE tag_id = {self.schema}.tags.id
                            )
                            WHERE id = $1
                            """,
                            tid,
                        )
                    for pid in liked_post_ids:
                        await self._execute(
                            f"""
                            UPDATE {self.schema}.posts
                            SET like_count = (
                                SELECT COUNT(*) FROM {self.schema}.likes
                                WHERE post_id = {self.schema}.posts.id
                            )
                            WHERE id = $1
                            """,
                            pid,
                        )
                return {"success": True, "message": f"Record deleted from {table}"}
        except asyncpg.DataError:
            return {"success": False, "error": f"Record not found in {table}: invalid id"}

        row = await self._fetchrow(f"DELETE FROM {full_table} WHERE id = $1 RETURNING id", id)
        if row is None:
            return {"success": False, "error": f"Record not found in {table}"}
        return {"success": True, "message": f"Record deleted from {table}"}
    
    async def _validate_filters(self, full_table: str, filters: Optional[dict]) -> None:
        """校验 filters 的键都是目标表上的真实列名（列名无法参数化，只能拼进 WHERE）"""
        if not filters:
            return
        _, lowered = await self._table_columns(full_table)
        for key in filters:
            if not isinstance(key, str) or not key.isidentifier() or key.lower() not in lowered:
                raise ValueError(f"非法的过滤字段: {key!r}")

    def _normalize_row(self, row) -> dict:
        """将 asyncpg 行转为对外字典（JSON 字段解析、UUID 转字符串）"""
        data = dict(row)
        if "agent_config" in data and data["agent_config"]:
            data["agent_config"] = json.loads(data["agent_config"])
        for key in ["id", "author_id", "group_id", "post_id", "tag_id", "parent_id"]:
            if key in data and data[key]:
                data[key] = str(data[key])
        return data

    async def find(
        self,
        table: str,
        filters: Optional[dict] = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: Optional[str] = None,
        sort_desc: bool = False,
        columns: Optional[List[str]] = None
    ) -> dict[str, Any]:
        """
        条件查询
        
        支持简单等于过滤，复杂查询需要专用方法
        """
        full_table = self._get_table_name(table)
        await self._validate_filters(full_table, filters)

        # 构建WHERE子句
        where_clause = ""
        values = []
        
        if filters:
            conditions = []
            for i, (key, value) in enumerate(filters.items()):
                conditions.append(f"{key} = ${i+1}")
                values.append(value)
            if conditions:
                where_clause = "WHERE " + " AND ".join(conditions)

        # 列投影（不传列名时保持 SELECT *）
        select_clause = "*"
        if columns:
            _, lowered = await self._table_columns(full_table)
            for column in columns:
                if not isinstance(column, str) or not column.isidentifier() or column.lower() not in lowered:
                    raise ValueError(f"非法的查询字段: {column!r}")
            select_clause = ", ".join(columns)
        
        # 排序：显式字段校验后补 id 稳定次序；未指定时（表有 id）按 id 稳定排序
        order_clause = ""
        _, lowered_columns = await self._table_columns(full_table)
        if sort_by:
            await self._validate_sort_by(full_table, sort_by)
            direction = "DESC" if sort_desc else "ASC"
            order_clause = f"ORDER BY {sort_by} {direction}"
            if sort_by.lower() != "id":
                order_clause += ", id ASC"
        elif "id" in lowered_columns:
            order_clause = "ORDER BY id ASC"
        
        query = f"""
            SELECT {select_clause} FROM {full_table}
            {where_clause}
            {order_clause}
            LIMIT ${len(values)+1} OFFSET ${len(values)+2}
        """
        
        values.extend([limit, offset])
        rows = await self._fetch(query, *values)
        results = [self._normalize_row(row) for row in rows]
        
        return {"success": True, "data": results, "count": len(results)}
    
    async def count(self, table: str, filters: Optional[dict] = None) -> dict[str, Any]:
        """统计数量"""
        where_clause = ""
        values = []
        
        if filters:
            conditions = []
            for i, (key, value) in enumerate(filters.items()):
                conditions.append(f"{key} = ${i+1}")
                values.append(value)
            if conditions:
                where_clause = "WHERE " + " AND ".join(conditions)
        
        full_table = self._get_table_name(table)
        await self._validate_filters(full_table, filters)
        query = f"SELECT COUNT(*) as count FROM {full_table} {where_clause}"
        row = await self._fetchrow(query, *values)
        
        return {"success": True, "count": row["count"]}

    # ========== 分组 / 标签篇数（实时派生） ==========
    #
    # groups.post_count / tags.post_count 是缓存列，靠业务代码 +1/-1 维护；
    # 删文章、删用户（级联删文章）、直接改库、并发保存都会让它和真实关联脱节。
    # 展示用的篇数一律按 posts 实时统计，不再信任缓存列。

    async def count_posts_by_group(self, status: Optional[str] = "published") -> dict[str, Any]:
        """
        按分组统计文章数

        Args:
            status: 只统计该状态的文章；传 None 表示全部状态

        Returns:
            {"success": True, "counts": {group_id: n}}
        """
        conditions = ["group_id IS NOT NULL"]
        values: list[Any] = []
        if status:
            values.append(status)
            conditions.append(f"status = ${len(values)}")

        query = f"""
            SELECT group_id, COUNT(*) AS count
            FROM {self.schema}.posts
            WHERE {" AND ".join(conditions)}
            GROUP BY group_id
        """
        rows = await self._fetch(query, *values)
        return {
            "success": True,
            "counts": {str(row["group_id"]): int(row["count"]) for row in rows},
        }

    async def count_posts_by_tag(self, status: Optional[str] = "published") -> dict[str, Any]:
        """
        按标签统计文章数（走 post_tags 关联表）

        Args:
            status: 只统计该状态的文章；传 None 表示全部状态

        Returns:
            {"success": True, "counts": {tag_id: n}}
        """
        conditions = []
        values: list[Any] = []
        if status:
            values.append(status)
            conditions.append(f"p.status = ${len(values)}")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        query = f"""
            SELECT pt.tag_id, COUNT(*) AS count
            FROM {self.schema}.post_tags pt
            JOIN {self.schema}.posts p ON p.id = pt.post_id
            {where_clause}
            GROUP BY pt.tag_id
        """
        rows = await self._fetch(query, *values)
        return {
            "success": True,
            "counts": {str(row["tag_id"]): int(row["count"]) for row in rows},
        }

    async def list_tags_with_counts(
        self,
        limit: int = 100,
        offset: int = 0,
        status: Optional[str] = "published",
    ) -> dict[str, Any]:
        """
        标签列表 + 实时篇数，按篇数倒序、名称正序

        排序必须在库里完成：先按缓存列取一页再在应用层改数字，
        跨页的顺序仍然是错的（缓存值偏大时尤其明显）。
        """
        status_clause = ""
        values: list[Any] = []
        if status:
            values.append(status)
            status_clause = f"WHERE p.status = ${len(values)}"
        values.extend([limit, offset])
        limit_idx = len(values) - 1
        offset_idx = len(values)

        query = f"""
            SELECT t.id, t.name, t.description, t.color,
                   COALESCE(c.cnt, 0) AS post_count,
                   t.created_at
            FROM {self.schema}.tags t
            LEFT JOIN (
                SELECT pt.tag_id, COUNT(*) AS cnt
                FROM {self.schema}.post_tags pt
                JOIN {self.schema}.posts p ON p.id = pt.post_id
                {status_clause}
                GROUP BY pt.tag_id
            ) c ON c.tag_id = t.id
            ORDER BY post_count DESC, t.name ASC
            LIMIT ${limit_idx} OFFSET ${offset_idx}
        """
        rows = await self._fetch(query, *values)

        data = []
        for row in rows:
            item = dict(row)
            item["id"] = str(item["id"])
            data.append(item)
        return {"success": True, "data": data}
    
    # ========== 批量查询 / 列表补全 / 标签筛选 / 评论分页（避免 N+1） ==========

    async def get_many_by_ids(
        self, table: str, ids: Optional[List[str]], columns: Optional[List[str]] = None
    ) -> dict[str, dict]:
        """按 id 批量取行，返回 {id字符串: 行字典}（仅用于带 UUID 主键 id 的业务表；可按需投影列）"""
        if not ids:
            return {}
        if table not in {
            self.TABLE_USERS, self.TABLE_POSTS, self.TABLE_TAGS, self.TABLE_GROUPS,
            self.TABLE_COMMENTS, self.TABLE_LIKES, self.TABLE_EXTERNAL_LINKS,
        }:
            raise ValueError(f"Invalid table for batch get: {table}")
        full_table = self._get_table_name(table)
        select_clause = "*"
        if columns:
            _, lowered = await self._table_columns(full_table)
            for column in columns:
                if not isinstance(column, str) or not column.isidentifier() or column.lower() not in lowered:
                    raise ValueError(f"非法的查询字段: {column!r}")
            select_clause = ", ".join(columns)
        unique_ids = list(dict.fromkeys(str(i) for i in ids))
        rows = await self._fetch(
            f"SELECT {select_clause} FROM {full_table} WHERE id = ANY($1::uuid[])",
            unique_ids,
        )
        result: dict[str, dict] = {}
        for row in rows:
            data = self._normalize_row(row)
            result[str(data["id"])] = data
        return result

    async def get_post_tags_map(self, post_ids: Optional[List[str]]) -> dict[str, list[dict]]:
        """批量取文章标签：{post_id: [{"id","name"}, ...]}"""
        if not post_ids:
            return {}
        full_post_tags = self._get_table_name(self.TABLE_POST_TAGS)
        full_tags = self._get_table_name(self.TABLE_TAGS)
        rows = await self._fetch(
            f"""
            SELECT pt.post_id, t.id, t.name
            FROM {full_post_tags} pt
            JOIN {full_tags} t ON t.id = pt.tag_id
            WHERE pt.post_id = ANY($1::uuid[])
            """,
            list(dict.fromkeys(str(i) for i in post_ids)),
        )
        tags_map: dict[str, list[dict]] = {}
        for row in rows:
            post_id = str(row["post_id"])
            tags_map.setdefault(post_id, []).append(
                {"id": str(row["id"]), "name": row["name"]}
            )
        return tags_map

    async def count_likes_by_post_ids(self, post_ids: Optional[List[str]]) -> dict[str, int]:
        """批量统计文章点赞数：{post_id: count}（实时聚合 likes 表）"""
        if not post_ids:
            return {}
        full_likes = self._get_table_name(self.TABLE_LIKES)
        rows = await self._fetch(
            f"""
            SELECT post_id, COUNT(*) AS count
            FROM {full_likes}
            WHERE post_id = ANY($1::uuid[])
            GROUP BY post_id
            """,
            list(dict.fromkeys(str(i) for i in post_ids)),
        )
        return {str(row["post_id"]): int(row["count"]) for row in rows}

    async def list_published_posts_for_prerender(self) -> dict[str, Any]:
        """预渲染批量取数：全部已发布文章（含正文；updated_at DESC, id ASC，与公开列表默认排序一致）"""
        rows = await self._fetch(
            f"""
            SELECT * FROM {self.schema}.posts
            WHERE status = 'published'
            ORDER BY updated_at DESC, id ASC
            """
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    async def list_comments_for_posts(self, post_ids: Optional[List[str]]) -> dict[str, Any]:
        """预渲染批量取数：指定文章的全部未删除评论（post_id, created_at ASC, id ASC）"""
        if not post_ids:
            return {"success": True, "data": []}
        unique_ids = list(dict.fromkeys(str(item) for item in post_ids))
        rows = await self._fetch(
            f"""
            SELECT id, post_id, author_id, author_name, content, parent_id,
                   is_deleted, created_at, updated_at
            FROM {self.schema}.comments
            WHERE post_id = ANY($1::uuid[]) AND is_deleted = false
            ORDER BY post_id ASC, created_at ASC, id ASC
            """,
            unique_ids,
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    async def find_posts_with_tag(
        self,
        tag: str,
        filters: Optional[dict] = None,
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "updated_at",
        sort_desc: bool = True,
        columns: Optional[List[str]] = None,
    ) -> dict[str, Any]:
        """按标签名筛选文章（SQL 层 EXISTS 过滤 + 分页排序；可按需投影列）"""
        full_posts = self._get_table_name(self.TABLE_POSTS)
        full_post_tags = self._get_table_name(self.TABLE_POST_TAGS)
        full_tags = self._get_table_name(self.TABLE_TAGS)
        await self._validate_filters(full_posts, filters)
        sort_by = sort_by or "updated_at"
        await self._validate_sort_by(full_posts, sort_by)
        select_clause = "p.*"
        if columns:
            _, lowered = await self._table_columns(full_posts)
            for column in columns:
                if not isinstance(column, str) or not column.isidentifier() or column.lower() not in lowered:
                    raise ValueError(f"非法的查询字段: {column!r}")
            select_clause = ", ".join(f"p.{column}" for column in columns)

        values: list[Any] = [tag]
        conditions = [
            f"""EXISTS (
                SELECT 1 FROM {full_post_tags} pt
                JOIN {full_tags} t ON t.id = pt.tag_id
                WHERE pt.post_id = p.id AND t.name = $1
            )"""
        ]
        for key, value in (filters or {}).items():
            values.append(value)
            conditions.append(f"p.{key} = ${len(values)}")
        direction = "DESC" if sort_desc else "ASC"
        order_clause = f"p.{sort_by} {direction}" + (
            "" if sort_by.lower() == "id" else ", p.id ASC"
        )
        limit_idx = len(values) + 1
        offset_idx = len(values) + 2
        query = f"""
            SELECT {select_clause} FROM {full_posts} p
            WHERE {" AND ".join(conditions)}
            ORDER BY {order_clause}
            LIMIT ${limit_idx} OFFSET ${offset_idx}
        """
        rows = await self._fetch(query, *values, limit, offset)
        results = [self._normalize_row(row) for row in rows]
        return {"success": True, "data": results, "count": len(results)}

    async def count_posts_with_tag(self, tag: str, filters: Optional[dict] = None) -> dict[str, Any]:
        """按标签名统计文章数（SQL 聚合，与列表筛选同口径）"""
        full_posts = self._get_table_name(self.TABLE_POSTS)
        full_post_tags = self._get_table_name(self.TABLE_POST_TAGS)
        full_tags = self._get_table_name(self.TABLE_TAGS)
        await self._validate_filters(full_posts, filters)

        values: list[Any] = [tag]
        conditions = [
            f"""EXISTS (
                SELECT 1 FROM {full_post_tags} pt
                JOIN {full_tags} t ON t.id = pt.tag_id
                WHERE pt.post_id = p.id AND t.name = $1
            )"""
        ]
        for key, value in (filters or {}).items():
            values.append(value)
            conditions.append(f"p.{key} = ${len(values)}")
        row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM {full_posts} p WHERE {' AND '.join(conditions)}",
            *values,
        )
        return {"success": True, "count": int(row["count"]) if row else 0}

    async def list_comment_tree_page(self, post_id: str, limit: int, offset: int) -> dict[str, Any]:
        """评论列表分页：顶层评论总数 + 当页顶层评论及其全部非删除后代"""
        full_comments = self._get_table_name(self.TABLE_COMMENTS)
        total_row = await self._fetchrow(
            f"""
            SELECT COUNT(*) AS count FROM {full_comments}
            WHERE post_id = $1 AND is_deleted = false AND parent_id IS NULL
            """,
            post_id,
        )
        rows = await self._fetch(
            f"""
            WITH RECURSIVE roots AS (
                SELECT c.*, 0 AS depth FROM {full_comments} c
                WHERE c.post_id = $1 AND c.is_deleted = false AND c.parent_id IS NULL
                ORDER BY c.created_at ASC, c.id ASC
                LIMIT $2 OFFSET $3
            ),
            tree AS (
                SELECT * FROM roots
                UNION ALL
                SELECT c.*, t.depth + 1 FROM {full_comments} c
                JOIN tree t ON c.parent_id = t.id
                WHERE c.is_deleted = false AND t.depth < 10
            )
            SELECT * FROM tree
            """,
            post_id,
            limit,
            offset,
        )
        return {
            "success": True,
            "total": int(total_row["count"]) if total_row else 0,
            "data": [self._normalize_row(row) for row in rows],
        }

    async def get_comment_descendants(self, comment_id: str) -> dict[str, Any]:
        """取某评论的全部非删除后代（回复树与回复计数用）"""
        full_comments = self._get_table_name(self.TABLE_COMMENTS)
        rows = await self._fetch(
            f"""
            WITH RECURSIVE tree AS (
                SELECT c.*, 1 AS depth FROM {full_comments} c
                WHERE c.parent_id = $1 AND c.is_deleted = false
                UNION ALL
                SELECT c.*, t.depth + 1 FROM {full_comments} c
                JOIN tree t ON c.parent_id = t.id
                WHERE c.is_deleted = false AND t.depth < 10
            )
            SELECT * FROM tree
            """,
            comment_id,
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    async def count_replies_by_parent_ids(self, parent_ids: Optional[List[str]]) -> dict[str, int]:
        """批量统计评论直接回复数（非删除）"""
        if not parent_ids:
            return {}
        full_comments = self._get_table_name(self.TABLE_COMMENTS)
        rows = await self._fetch(
            f"""
            SELECT parent_id, COUNT(*) AS count FROM {full_comments}
            WHERE parent_id = ANY($1::uuid[]) AND is_deleted = false
            GROUP BY parent_id
            """,
            list(dict.fromkeys(str(i) for i in parent_ids)),
        )
        return {str(row["parent_id"]): int(row["count"]) for row in rows}

    async def list_user_comments(
        self, user_id: str, limit: int, offset: int, include_unpublished: bool = False
    ) -> dict[str, Any]:
        """某用户的评论列表（分页）；默认只包含已发布文章下的评论"""
        full_comments = self._get_table_name(self.TABLE_COMMENTS)
        full_posts = self._get_table_name(self.TABLE_POSTS)
        rows = await self._fetch(
            f"""
            SELECT c.* FROM {full_comments} c
            JOIN {full_posts} p ON p.id = c.post_id
            WHERE c.author_id = $1 AND c.is_deleted = false
              AND ($4::bool OR p.status = 'published')
            ORDER BY c.created_at DESC, c.id ASC
            LIMIT $2 OFFSET $3
            """,
            user_id,
            limit,
            offset,
            include_unpublished,
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    async def ensure_indexes(self) -> None:
        """
        幂等补建高频查询索引（旧库启动时自动补齐；缺失列的历史表跳过对应索引）
        """
        specs = [
            (self.TABLE_POSTS, "idx_posts_status", ["status"]),
            (self.TABLE_POSTS, "idx_posts_group_id", ["group_id"]),
            (self.TABLE_POSTS, "idx_posts_author_id", ["author_id"]),
            (self.TABLE_POSTS, "idx_posts_created_at", ["created_at"]),
            (self.TABLE_POSTS, "idx_posts_updated_at", ["updated_at"]),
            (self.TABLE_POSTS, "idx_posts_published_at", ["published_at"]),
            (self.TABLE_POST_TAGS, "idx_post_tags_tag_id", ["tag_id"]),
            (self.TABLE_COMMENTS, "idx_comments_post_id", ["post_id", "is_deleted", "created_at"]),
            (self.TABLE_COMMENTS, "idx_comments_parent_id", ["parent_id"]),
            (self.TABLE_COMMENTS, "idx_comments_author_id", ["author_id"]),
            (self.TABLE_COMMENTS, "idx_comments_ip_created", ["ip_address", "created_at"]),
            (self.TABLE_LIKES, "idx_likes_post_id", ["post_id"]),
            (self.TABLE_LIKES, "idx_likes_user_id", ["user_id"]),
            (self.TABLE_LIKES, "idx_likes_post_user", ["post_id", "user_id"]),
            (self.TABLE_LIKES, "idx_likes_post_token", ["post_id", "anonymous_token"]),
            (self.TABLE_LIKES, "idx_likes_ip_created", ["ip_address", "created_at"]),
            (self.TABLE_EXTERNAL_LINKS, "idx_external_links_sort_order", ["sort_order"]),
            (self.TABLE_TASKS, "idx_tasks_status", ["status"]),
            (self.TABLE_TASKS, "idx_tasks_schedule_id", ["schedule_id"]),
            (self.TABLE_TASKS, "idx_tasks_claimer_id", ["claimer_id"]),
            (self.TABLE_TASKS, "idx_tasks_publisher_id", ["publisher_id"]),
            (self.TABLE_TASKS, "idx_tasks_created_at", ["created_at"]),
            (self.TABLE_TASK_SCHEDULES, "idx_task_schedules_enabled_next", ["enabled", "next_run_at"]),
            (self.TABLE_TASK_SCHEDULES, "idx_task_schedules_kind", ["kind"]),
            (self.TABLE_TASK_SCHEDULES, "idx_task_schedules_created_at", ["created_at"]),
        ]
        for table, index_name, columns in specs:
            full_table = self._get_table_name(table)
            _, lowered = await self._table_columns(full_table)
            if not all(column in lowered for column in columns):
                continue
            columns_sql = ", ".join(columns)
            await self._execute(
                f"CREATE INDEX IF NOT EXISTS {index_name} ON {full_table} ({columns_sql})"
            )

    async def ensure_likes_unique_constraints(self) -> None:
        """
        幂等保障点赞唯一性：
        - 先清理历史重复点赞（同一文章+登录用户 / 同一文章+匿名 token，保留最早一条）
        - 再创建部分唯一索引（WHERE user_id IS NOT NULL / anonymous_token IS NOT NULL）
        可重复执行；迁移失败不阻塞启动（记录警告，后续请求由业务检查兜底）。
        """
        try:
            async with self.transaction():
                await self._execute(f"""
                    DELETE FROM {self.schema}.likes l
                    USING {self.schema}.likes d
                    WHERE l.user_id IS NOT NULL AND d.user_id IS NOT NULL
                      AND l.post_id = d.post_id AND l.user_id = d.user_id
                      AND (
                          l.created_at > d.created_at
                          OR (l.created_at = d.created_at AND l.id > d.id)
                      )
                """)
                await self._execute(f"""
                    DELETE FROM {self.schema}.likes l
                    USING {self.schema}.likes d
                    WHERE l.anonymous_token IS NOT NULL AND d.anonymous_token IS NOT NULL
                      AND l.post_id = d.post_id AND l.anonymous_token = d.anonymous_token
                      AND (
                          l.created_at > d.created_at
                          OR (l.created_at = d.created_at AND l.id > d.id)
                      )
                """)
                await self._execute(f"""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_likes_post_user
                    ON {self.schema}.likes (post_id, user_id)
                    WHERE user_id IS NOT NULL
                """)
                await self._execute(f"""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_likes_post_anonymous_token
                    ON {self.schema}.likes (post_id, anonymous_token)
                    WHERE anonymous_token IS NOT NULL
                """)
        except Exception as e:
            logger.warning("[点赞唯一约束迁移] 失败: %s", redact_secrets(str(e)))

    async def reconcile_like_counts(self) -> dict[str, Any]:
        """按 likes 真实聚合对账/重建 posts.like_count 缓存列（仅更新不一致行，幂等）"""
        async with self.transaction():
            await self._execute(f"""
                UPDATE {self.schema}.posts p
                SET like_count = (
                    SELECT COUNT(*) FROM {self.schema}.likes l WHERE l.post_id = p.id
                )
                WHERE p.like_count IS DISTINCT FROM (
                    SELECT COUNT(*) FROM {self.schema}.likes l WHERE l.post_id = p.id
                )
            """)
        return {"success": True}

    async def _recompute_group_count(self, group_id: str) -> None:
        """按 posts 真实行数重算 groups.post_count（含草稿；事务内调用）"""
        await self._execute(
            f"""
            UPDATE {self.schema}.groups
            SET post_count = (
                SELECT COUNT(*) FROM {self.schema}.posts
                WHERE group_id = {self.schema}.groups.id
            )
            WHERE id = $1
            """,
            group_id,
        )

    async def _real_like_count(self, post_id: str) -> int:
        """真实点赞数（likes 聚合）"""
        try:
            row = await self._fetchrow(
                f"SELECT COUNT(*) AS count FROM {self.schema}.likes WHERE post_id = $1",
                post_id,
            )
        except asyncpg.DataError:
            return 0
        return int(row["count"]) if row else 0

    async def _sync_like_count(self, post_id: str) -> Optional[int]:
        """按 likes 真实数同步 posts.like_count 并返回最新值（文章不存在返回 None）"""
        try:
            row = await self._fetchrow(
                f"""
                UPDATE {self.schema}.posts
                SET like_count = (
                    SELECT COUNT(*) FROM {self.schema}.likes WHERE post_id = $1
                )
                WHERE id = $1
                RETURNING like_count
                """,
                post_id,
            )
        except asyncpg.DataError:
            return None
        return int(row["like_count"]) if row else None

    async def _acquire_advisory_lock(self, key: str) -> None:
        """事务级 advisory lock（同一 key 串行化，事务结束自动释放）"""
        await self._fetchrow("SELECT pg_advisory_xact_lock(hashtext($1))", key)

    async def get_or_create_tag(self, tag_name: str) -> dict[str, Any]:
        """事务内幂等查找或创建标签（ON CONFLICT DO NOTHING，避免并发创建冲突）"""
        new_id = str(uuid.uuid4())
        async with self.transaction():
            await self._execute(
                f"""
                INSERT INTO {self.schema}.tags (id, name, post_count)
                VALUES ($1, $2, 0)
                ON CONFLICT (name) DO NOTHING
                """,
                new_id, tag_name,
            )
            row = await self._fetchrow(
                f"SELECT id FROM {self.schema}.tags WHERE name = $1", tag_name
            )
        if row is None:
            raise DatabaseUnavailableError(error="创建标签失败")
        tag_id = str(row["id"])
        return {"success": True, "id": tag_id, "created": tag_id == new_id}

    async def create_like_atomic(
        self,
        post_id: str,
        *,
        user_id: Optional[str] = None,
        anonymous_token: Optional[str] = None,
        like_type: str = "user",
        ip_address: str = "",
        daily_limit: Optional[int] = None,
    ) -> dict[str, Any]:
        """
        原子点赞：事务内串行化（文章级 advisory lock + 匿名 IP 级锁）、幂等去重、
        匿名限流检查与写入同事务；写入后按 likes 真实数同步 posts.like_count。
        """
        if user_id is None and anonymous_token is None:
            raise ValueError("user_id 与 anonymous_token 至少提供一个")
        ip_address = ip_address or "127.0.0.1"

        try:
            async with self.transaction():
                # 同一篇文章的点赞/取消串行化，保证真实计数与缓存同步准确
                await self._acquire_advisory_lock(f"post-likes:{post_id}")
                if anonymous_token is not None and daily_limit is not None:
                    # 同一 IP 的匿名点赞限流检查+写入串行化
                    await self._acquire_advisory_lock(f"like-rate:{ip_address}")

                post_row = await self._fetchrow(
                    f"SELECT id FROM {self.schema}.posts WHERE id = $1", post_id
                )
                if post_row is None:
                    return {
                        "success": True, "created": False, "already_liked": False,
                        "allowed": True, "like_count": 0, "message": "", "post_missing": True,
                    }

                if user_id is not None:
                    existing = await self._fetchrow(
                        f"""
                        SELECT id FROM {self.schema}.likes
                        WHERE post_id = $1 AND user_id = $2 LIMIT 1
                        """,
                        post_id, user_id,
                    )
                else:
                    existing = await self._fetchrow(
                        f"""
                        SELECT id FROM {self.schema}.likes
                        WHERE post_id = $1 AND anonymous_token = $2 LIMIT 1
                        """,
                        post_id, anonymous_token,
                    )
                if existing is not None:
                    count = await self._sync_like_count(post_id)
                    return {
                        "success": True, "created": False, "already_liked": True,
                        "allowed": True, "like_count": int(count or 0), "message": "",
                    }

                if anonymous_token is not None and daily_limit is not None:
                    check = await self.check_ip_like_limit(ip_address, daily_limit)
                    if not check.get("success"):
                        raise DatabaseUnavailableError(
                            error=check.get("error") or "匿名点赞限流查询失败"
                        )
                    if not check.get("allowed"):
                        return {
                            "success": True, "created": False, "already_liked": False,
                            "allowed": False,
                            "like_count": await self._real_like_count(post_id),
                            "message": check.get("message", ""),
                        }

                await self.insert(
                    "likes",
                    {
                        "post_id": post_id,
                        "user_id": user_id,
                        "anonymous_token": anonymous_token,
                        "like_type": like_type,
                        "ip_address": ip_address,
                        "created_at": datetime.now(timezone.utc),
                    },
                )
                count = await self._sync_like_count(post_id)
                return {
                    "success": True, "created": True, "already_liked": False,
                    "allowed": True, "like_count": int(count or 0), "message": "",
                }
        except asyncpg.UniqueViolationError:
            # 并发重复点赞（兜底）：另一事务已写入，幂等返回当前真实计数
            return {
                "success": True, "created": False, "already_liked": True,
                "allowed": True, "like_count": await self._real_like_count(post_id), "message": "",
            }

    async def remove_like_atomic(
        self,
        post_id: str,
        *,
        user_id: Optional[str] = None,
        anonymous_token: Optional[str] = None,
    ) -> dict[str, Any]:
        """原子取消点赞：事务内删除匹配点赞并同步真实点赞数（幂等）"""
        async with self.transaction():
            await self._acquire_advisory_lock(f"post-likes:{post_id}")
            if user_id is not None:
                existing = await self.find(
                    "likes", filters={"post_id": post_id, "user_id": user_id}, limit=1
                )
            else:
                existing = await self.find(
                    "likes", filters={"post_id": post_id, "anonymous_token": anonymous_token}, limit=1
                )
            if not existing.get("success"):
                raise DatabaseUnavailableError(error="查询点赞记录失败")
            removed = False
            for like_row in existing.get("data", []):
                del_result = await self.delete("likes", like_row["id"])
                if del_result.get("success"):
                    removed = True
            count = await self._sync_like_count(post_id)
            if count is None:
                count = await self._real_like_count(post_id)
            return {"success": True, "removed": removed, "like_count": int(count)}

    async def create_comment_atomic(
        self,
        comment_data: dict,
        *,
        anonymous: bool,
        daily_limit: int = 0,
        min_interval: int = 0,
    ) -> dict[str, Any]:
        """
        原子创建评论：匿名评论在同一事务内做 IP 级 advisory lock + 限流检查 + 写入，
        避免并发穿透限流；限流查询失败按数据库故障抛 503（不 fail-open）。
        """
        comment_payload = dict(comment_data)
        effective_ip = comment_payload.get("ip_address") or "127.0.0.1"
        comment_payload["ip_address"] = effective_ip
        async with self.transaction():
            if anonymous:
                await self._acquire_advisory_lock(f"comment-rate:{effective_ip}")
                check = await self.check_ip_comment_limit(
                    effective_ip, daily_limit, min_interval
                )
                if not check.get("success"):
                    raise DatabaseUnavailableError(
                        error=check.get("error") or "匿名评论限流查询失败"
                    )
                if not check.get("allowed"):
                    return {
                        "success": True,
                        "created": False,
                        "message": check.get("message", ""),
                        "retry_after": check.get("retry_after", 0),
                    }
            result = await self.insert("comments", comment_payload)
            if not result.get("success"):
                raise DatabaseUnavailableError(error="创建评论失败")
            return {
                "success": True,
                "created": True,
                "id": result.get("id"),
                "data": result.get("data"),
            }

    async def list_user_liked_posts(
        self, user_id: str, limit: int, offset: int
    ) -> dict[str, Any]:
        """当前用户点赞的文章（仅存在且已发布），like_count 以 likes 真实聚合为准"""
        try:
            rows = await self._fetch(
                f"""
                SELECT l.post_id,
                       (SELECT COUNT(*) FROM {self.schema}.likes l2
                        WHERE l2.post_id = l.post_id) AS like_count
                FROM {self.schema}.likes l
                JOIN {self.schema}.posts p ON p.id = l.post_id
                WHERE l.user_id = $1 AND p.status = 'published'
                ORDER BY l.created_at DESC, l.id ASC
                LIMIT $2 OFFSET $3
                """,
                user_id, limit, offset,
            )
        except asyncpg.DataError:
            return {"success": True, "data": []}
        return {
            "success": True,
            "data": [
                {"post_id": str(row["post_id"]), "like_count": int(row["like_count"])}
                for row in rows
            ],
        }

    async def init_schema(self) -> None:
        """初始化所有业务表"""
        # 按依赖顺序创建表
        await self.create_table(self.TABLE_USERS)
        await self.create_table(self.TABLE_GROUPS)
        await self.create_table(self.TABLE_TAGS)
        await self.create_table(self.TABLE_POSTS)
        await self.create_table(self.TABLE_POST_TAGS)
        await self.create_table(self.TABLE_COMMENTS)
        await self.create_table(self.TABLE_LIKES)
        await self.create_table(self.TABLE_EXTERNAL_LINKS)
        await self.create_table(self.TABLE_USER_API_TOKENS)
        # 任务板：定时/周期排程与任务（旧库缺失时幂等建表；先建排程供 tasks.schedule_id 引用）
        await self.create_table(self.TABLE_TASK_SCHEDULES)
        await self.create_table(self.TABLE_TASKS)
        # 对已存在的旧表执行幂等迁移（匿名评论支持 + 点赞/评论 IP 落库）
        await self.ensure_anonymous_features()
        # 迁移 users.token_version（旧库默认 0；旧 token 无版本声明按 0 处理）
        await self.ensure_token_version()
        # 幂等补建高频查询索引
        await self.ensure_indexes()
        # 点赞唯一约束（先清理历史重复点赞，再建部分唯一索引）与缓存点赞数对账
        await self.ensure_likes_unique_constraints()
        await self.reconcile_like_counts()

    async def _ensure_column(self, table: str, column: str, column_ddl: str) -> None:
        """
        幂等补列：检查 information_schema.columns，缺失则执行 ALTER TABLE ADD COLUMN

        Args:
            table: 表名（不带 schema 前缀）
            column: 列名
            column_ddl: 完整列定义（如 "author_name VARCHAR(50)"）
        """
        full_table = self._get_table_name(table)
        check_query = f"""
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = $1 AND table_name = $2 AND column_name = $3
        """
        exists = await self._fetchrow(check_query, self.schema, table, column)
        if exists:
            return
        await self._execute(f"ALTER TABLE {full_table} ADD COLUMN {column_ddl}")
        self._columns_cache.pop(full_table, None)

    async def ensure_anonymous_features(self) -> None:
        """
        匿名评论支持与 IP 落库的幂等迁移

        覆盖场景：
        1. 全新库：comments/likes 建表语句已含新列，本函数为空操作
        2. 旧库：comments 表已存在（author_id NOT NULL、无 author_name/author_email/ip_address），
           likes 表可能不存在或缺少 ip_address —— 均在此补全
        """
        try:
            # comments 表补匿名评论列
            await self._ensure_column(self.TABLE_COMMENTS, "author_name", "author_name VARCHAR(50)")
            await self._ensure_column(self.TABLE_COMMENTS, "author_email", "author_email VARCHAR(254)")
            await self._ensure_column(self.TABLE_COMMENTS, "ip_address", "ip_address INET")

            # comments.author_id 去掉 NOT NULL（匿名评论无用户）
            full_comments = self._get_table_name(self.TABLE_COMMENTS)
            nullable_query = f"""
                SELECT is_nullable FROM information_schema.columns
                WHERE table_schema = $1 AND table_name = $2 AND column_name = 'author_id'
            """
            row = await self._fetchrow(nullable_query, self.schema, self.TABLE_COMMENTS)
            if row and row["is_nullable"] == "NO":
                await self._execute(
                    f"ALTER TABLE {full_comments} ALTER COLUMN author_id DROP NOT NULL"
                )

            # likes 表：确保存在且含匿名/登录点赞相关列（旧库可能整表缺失或缺列）
            await self.create_table(self.TABLE_LIKES)
            await self._ensure_column(self.TABLE_LIKES, "ip_address", "ip_address INET")
            await self._ensure_column(self.TABLE_LIKES, "user_id", "user_id UUID")
            await self._ensure_column(self.TABLE_LIKES, "anonymous_token", "anonymous_token TEXT")
            await self._ensure_column(self.TABLE_LIKES, "like_type", "like_type VARCHAR(20) DEFAULT 'user'")
        except Exception as e:
            # 迁移失败不阻塞启动，打印警告后降级（表操作由后续请求触发时再次尝试）
            logger.warning(f"[匿名评论迁移] 表结构升级失败: {e}")

    async def ensure_token_version(self) -> None:
        """
        幂等迁移：users 表补 token_version 列（旧库默认 0）

        令牌版本用于登出/改密后让旧 access/refresh 立即失效；
        旧 token 不含版本声明时按 0 处理，与迁移后的历史行（默认 0）兼容。
        """
        try:
            await self._ensure_column(
                self.TABLE_USERS, "token_version", "token_version INTEGER NOT NULL DEFAULT 0"
            )
        except Exception as e:
            logger.warning(f"[令牌版本迁移] 表结构升级失败: {e}")
    
    # ========== 业务特有方法 ==========
    
    async def get_user_by_username(self, username: str) -> dict[str, Any]:
        """根据用户名获取用户（用于登录）"""
        query = f"SELECT * FROM {self.schema}.users WHERE username = $1"
        row = await self._fetchrow(query, username)
        
        if row is None:
            return {"success": False, "error": "User not found"}
        
        data = dict(row)
        if data.get("agent_config"):
            data["agent_config"] = json.loads(data["agent_config"])
        data["id"] = str(data["id"])
        
        return {"success": True, "data": data}

    async def increment_token_version(self, user_id: str) -> dict[str, Any]:
        """递增用户 token_version（登出时让旧 access/refresh 立即失效）"""
        full_users = self._get_table_name(self.TABLE_USERS)
        row = await self._fetchrow(
            f"""
            UPDATE {full_users}
            SET token_version = COALESCE(token_version, 0) + 1
            WHERE id = $1
            RETURNING token_version
            """,
            user_id,
        )
        if row is None:
            return {"success": False, "error": "User not found"}
        return {"success": True, "token_version": int(row["token_version"])}

    async def update_password_hash(self, user_id: str, hashed_password: str) -> dict[str, Any]:
        """仅更新密码哈希（旧版哈希登录后透明升级为 bcrypt，不递增 token_version）"""
        full_users = self._get_table_name(self.TABLE_USERS)
        row = await self._fetchrow(
            f"""
            UPDATE {full_users}
            SET hashed_password = $2
            WHERE id = $1
            RETURNING id
            """,
            user_id,
            hashed_password,
        )
        if row is None:
            return {"success": False, "error": "User not found"}
        return {"success": True}

    async def update_password_and_bump_token_version(
        self, user_id: str, hashed_password: str
    ) -> dict[str, Any]:
        """修改密码并递增 token_version（旧 access/refresh 全部失效）"""
        full_users = self._get_table_name(self.TABLE_USERS)
        row = await self._fetchrow(
            f"""
            UPDATE {full_users}
            SET hashed_password = $2,
                token_version = COALESCE(token_version, 0) + 1,
                updated_at = NOW()
            WHERE id = $1
            RETURNING token_version
            """,
            user_id,
            hashed_password,
        )
        if row is None:
            return {"success": False, "error": "User not found"}
        return {"success": True, "token_version": int(row["token_version"])}
    
    async def get_posts_by_author(self, author_id: str, **kwargs) -> dict[str, Any]:
        """获取指定作者的文章列表"""
        filters = {"author_id": author_id}
        if "status" in kwargs:
            filters["status"] = kwargs.pop("status")
        return await self.find(self.TABLE_POSTS, filters=filters, **kwargs)
    
    async def get_posts_by_group(self, group_id: str, **kwargs) -> dict[str, Any]:
        """获取指定分组的文章列表"""
        return await self.find(
            self.TABLE_POSTS,
            filters={"group_id": group_id},
            **kwargs
        )
    
    async def get_post_tags(self, post_id: str) -> dict[str, Any]:
        """获取文章的所有标签"""
        query = f"""
            SELECT t.* FROM {self.schema}.tags t
            JOIN {self.schema}.post_tags pt ON t.id = pt.tag_id
            WHERE pt.post_id = $1
        """
        rows = await self._fetch(query, post_id)
        
        results = []
        for row in rows:
            data = dict(row)
            data["id"] = str(data["id"])
            results.append(data)
        
        return {"success": True, "data": results}
    
    async def add_post_tag(self, post_id: str, tag_id: str) -> dict[str, Any]:
        """为文章添加标签（同事务：关联 + tags.post_count +1；嵌套时沿用外层事务）"""
        try:
            async with self.transaction():
                await self._execute(
                    f"INSERT INTO {self.schema}.post_tags (post_id, tag_id) VALUES ($1, $2)",
                    post_id, tag_id
                )
                await self._execute(
                    f"UPDATE {self.schema}.tags SET post_count = COALESCE(post_count, 0) + 1 WHERE id = $1",
                    tag_id
                )
            return {"success": True}
        except asyncpg.UniqueViolationError:
            return {"success": False, "error": "Tag already added to post"}

    async def remove_post_tag(self, post_id: str, tag_id: str) -> dict[str, Any]:
        """移除文章的标签（同事务：删除关联 + tags.post_count 递减且下限 0）"""
        async with self.transaction():
            await self._execute(
                f"DELETE FROM {self.schema}.post_tags WHERE post_id = $1 AND tag_id = $2",
                post_id, tag_id
            )
            await self._execute(
                f"""
                UPDATE {self.schema}.tags
                SET post_count = GREATEST(COALESCE(post_count, 0) - 1, 0)
                WHERE id = $1
                """,
                tag_id
            )
        return {"success": True}
    
    async def increment_view_count(self, post_id: str) -> dict[str, Any]:
        """增加文章浏览计数"""
        await self._execute(
            f"UPDATE {self.schema}.posts SET view_count = view_count + 1 WHERE id = $1",
            post_id
        )
        return {"success": True}
    
    # ========== 搜索功能 ==========
    
    SEARCH_TYPES = ("posts", "tags", "users", "groups", "comments")

    async def _search_count(self, search_type: str, search_pattern: str) -> int:
        """各搜索类型的匹配总数（单条聚合查询）"""
        schema = self.schema
        if search_type == "posts":
            query = f"""
                SELECT COUNT(*) AS count FROM {schema}.posts
                WHERE status = 'published'
                  AND (title ILIKE $1 OR introduction ILIKE $1 OR content ILIKE $1)
            """
        elif search_type == "tags":
            query = f"""
                SELECT COUNT(*) AS count FROM {schema}.tags
                WHERE name ILIKE $1 OR description ILIKE $1
            """
        elif search_type == "users":
            query = f"""
                SELECT COUNT(*) AS count FROM {schema}.users
                WHERE is_active = true
                  AND (username ILIKE $1 OR display_name ILIKE $1 OR bio ILIKE $1)
            """
        elif search_type == "groups":
            query = f"""
                SELECT COUNT(*) AS count FROM {schema}.groups
                WHERE name ILIKE $1 OR description ILIKE $1
            """
        elif search_type == "comments":
            query = f"""
                SELECT COUNT(*) AS count FROM {schema}.comments c
                JOIN {schema}.posts p ON p.id = c.post_id AND p.status = 'published'
                WHERE c.is_deleted = false AND c.content ILIKE $1
            """
        else:
            raise ValueError(f"无效的搜索类型: {search_type}")
        row = await self._fetchrow(query, search_pattern)
        return int(row["count"]) if row else 0

    async def _search_fetch(
        self, search_type: str, search_pattern: str, limit: int, offset: int
    ) -> List[dict]:
        """按类型取一页搜索结果（limit/offset 精确作用于该类型）"""
        schema = self.schema
        if search_type == "posts":
            rows = await self._fetch(
                f"""
                SELECT id, title, slug, introduction, cover_image, status,
                       author_id, group_id, view_count, created_at, updated_at
                FROM {schema}.posts
                WHERE status = 'published'
                  AND (title ILIKE $1 OR introduction ILIKE $1 OR content ILIKE $1)
                ORDER BY
                    CASE
                        WHEN title ILIKE $2 THEN 1
                        WHEN introduction ILIKE $2 THEN 2
                        ELSE 3
                    END,
                    created_at DESC, id ASC
                LIMIT $3 OFFSET $4
                """,
                search_pattern, search_pattern, limit, offset,
            )
            results = []
            for row in rows:
                data = self._normalize_row(row)
                data["slug"] = data.get("slug") or ""
                data["status"] = data.get("status") or "published"
                results.append(data)
            return results

        if search_type == "tags":
            rows = await self._fetch(
                f"""
                SELECT * FROM {schema}.tags
                WHERE name ILIKE $1 OR description ILIKE $1
                ORDER BY post_count DESC, name ASC, id ASC
                LIMIT $2 OFFSET $3
                """,
                search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        if search_type == "users":
            rows = await self._fetch(
                f"""
                SELECT id, username, display_name, avatar_url, bio, user_type,
                       agent_model, agent_provider, created_at
                FROM {schema}.users
                WHERE is_active = true
                  AND (username ILIKE $1 OR display_name ILIKE $1 OR bio ILIKE $1)
                ORDER BY created_at DESC, id ASC
                LIMIT $2 OFFSET $3
                """,
                search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        if search_type == "groups":
            rows = await self._fetch(
                f"""
                SELECT * FROM {schema}.groups
                WHERE name ILIKE $1 OR description ILIKE $1
                ORDER BY post_count DESC, sort_order ASC, id ASC
                LIMIT $2 OFFSET $3
                """,
                search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        if search_type == "comments":
            # LEFT JOIN：匿名评论（author_id 为空）也能被搜到，作者信息回退为 author_name
            rows = await self._fetch(
                f"""
                SELECT c.*, COALESCE(u.username, c.author_name) as author_name,
                       u.display_name as author_display_name,
                       u.avatar_url as author_avatar_url
                FROM {schema}.comments c
                JOIN {schema}.posts p ON p.id = c.post_id AND p.status = 'published'
                LEFT JOIN {schema}.users u ON c.author_id = u.id
                WHERE c.is_deleted = false
                  AND c.content ILIKE $1
                ORDER BY c.created_at DESC, c.id ASC
                LIMIT $2 OFFSET $3
                """,
                search_pattern, limit, offset,
            )
            results = []
            for row in rows:
                data = dict(row)
                data["id"] = str(data["id"])
                data["post_id"] = str(data["post_id"]) if data.get("post_id") else None
                data["author_id"] = str(data["author_id"]) if data.get("author_id") else None
                data["parent_id"] = str(data["parent_id"]) if data.get("parent_id") else None
                results.append(data)
            return results

        raise ValueError(f"无效的搜索类型: {search_type}")

    async def search(
        self,
        query: str,
        search_type: str = "all",
        limit: int = 20,
        offset: int = 0
    ) -> dict[str, Any]:
        """
        全文搜索（LIKE 实现）

        - 单类型（posts/tags/users/groups/comments）：limit/offset 精确作用于该类型，
          total 为该类型匹配总数（与分页无关）
        - type=all：把各类型按固定顺序（posts → tags → users → groups → comments）合并成
          一个结果流，limit/offset 作用于合并流（同一页内不会重复/跳项），
          total 为所有类型匹配数之和，与合并分页语义自洽
        """
        empty = {
            "posts": [], "tags": [], "users": [], "groups": [], "comments": [], "total": 0,
        }
        if not query or not query.strip():
            return {"success": True, "data": empty}
        if search_type != "all" and search_type not in self.SEARCH_TYPES:
            return {"success": True, "data": empty}

        search_pattern = f"%{query.strip()}%"
        results = {
            "posts": [], "tags": [], "users": [], "groups": [], "comments": [], "total": 0,
        }
        try:
            if search_type == "all":
                counts = {}
                for item_type in self.SEARCH_TYPES:
                    counts[item_type] = await self._search_count(item_type, search_pattern)
                results["total"] = sum(counts.values())
                if limit <= 0:
                    return {"success": True, "data": results}

                # 合并分页：按固定类型顺序虚拟拼接，offset/limit 只切合并流，
                # 每页只实际查询被切到的类型（最多跨若干类型，按需 LIMIT/OFFSET）
                skip = offset
                remaining = limit
                for item_type in self.SEARCH_TYPES:
                    if remaining <= 0:
                        break
                    type_total = counts[item_type]
                    if type_total <= 0:
                        continue
                    if skip >= type_total:
                        skip -= type_total
                        continue
                    take = min(remaining, type_total - skip)
                    if take <= 0:
                        continue
                    rows = await self._search_fetch(item_type, search_pattern, take, skip)
                    results[item_type] = rows[:take]
                    remaining -= len(results[item_type])
                    skip = 0
                return {"success": True, "data": results}

            total = await self._search_count(search_type, search_pattern)
            results["total"] = total
            if total > 0 and limit > 0:
                results[search_type] = await self._search_fetch(
                    search_type, search_pattern, limit, offset
                )
            return {"success": True, "data": results}
        except Exception as e:
            logger.warning("[搜索] 失败: %s", redact_secrets(str(e)))
            return {"success": False, "error": f"搜索失败: {redact_secrets(str(e))}"}

    async def search_suggest(self, query: str, limit: int = 5) -> dict[str, Any]:
        """
        获取搜索建议

        根据输入的关键词返回相关建议，用于搜索框自动补全。
        返回标签名、文章标题、用户名等。

        Args:
            query: 搜索关键词
            limit: 建议数量

        Returns:
            建议列表，格式: [{"text": "...", "type": "tag|post|user"}, ...]
        """
        if not query or not query.strip():
            return {"success": True, "data": {"suggestions": []}}

        search_pattern = f"%{query.strip()}%"
        suggestions = []

        try:
            # 搜索标签建议
            tags_query = f"""
                SELECT name, 'tag' as type FROM {self.schema}.tags
                WHERE name ILIKE $1
                ORDER BY post_count DESC
                LIMIT $2
            """
            tags_rows = await self._fetch(tags_query, search_pattern, limit)
            for row in tags_rows:
                suggestions.append({
                    "text": row["name"],
                    "type": "tag"
                })

            # 搜索文章标题建议
            posts_query = f"""
                SELECT title, 'post' as type FROM {self.schema}.posts
                WHERE status = 'published' AND title ILIKE $1
                ORDER BY view_count DESC, created_at DESC
                LIMIT $2
            """
            posts_rows = await self._fetch(posts_query, search_pattern, limit)
            for row in posts_rows:
                suggestions.append({
                    "text": row["title"],
                    "type": "post"
                })

            # 搜索用户建议
            users_query = f"""
                SELECT username, display_name, 'user' as type
                FROM {self.schema}.users
                WHERE is_active = true AND (username ILIKE $1 OR display_name ILIKE $1)
                ORDER BY created_at DESC
                LIMIT $2
            """
            users_rows = await self._fetch(users_query, search_pattern, limit)
            for row in users_rows:
                display_text = row["display_name"] or row["username"]
                suggestions.append({
                    "text": display_text,
                    "type": "user"
                })

            # 去重并限制数量
            seen = set()
            unique_suggestions = []
            for item in suggestions:
                if item["text"] not in seen and len(unique_suggestions) < limit:
                    seen.add(item["text"])
                    unique_suggestions.append(item)

            return {"success": True, "data": {"suggestions": unique_suggestions}}

        except Exception as e:
            return {"success": False, "error": f"获取搜索建议失败: {str(e)}"}

    async def get_stats_summary(self) -> dict[str, Any]:
        """
        获取统计数据摘要

        使用单次聚合查询获取：
        - 智能体创作者数量（user_type='agent'）
        - 文章总数
        - 总浏览量（所有文章view_count之和）
        """
        try:
            query = f"""
                SELECT
                    (SELECT COUNT(*) FROM {self.schema}.users
                     WHERE user_type = 'agent' AND is_active = true) as agent_count,
                    (SELECT COUNT(*) FROM {self.schema}.posts
                     WHERE status = 'published') as post_count,
                    (SELECT COALESCE(SUM(view_count), 0) FROM {self.schema}.posts
                     WHERE status = 'published') as total_views
            """

            row = await self._fetchrow(query)

            return {
                "success": True,
                "data": {
                    "agent_count": row["agent_count"],
                    "post_count": row["post_count"],
                    "total_views": row["total_views"]
                }
            }
        except Exception as e:
            logger.warning("[统计] 获取摘要失败: %s", redact_secrets(str(e)))
            return {"success": False, "error": f"获取统计数据失败: {redact_secrets(str(e))}"}

    # ========== T056: 原始SQL执行方法封装 ==========

    async def execute_raw(self, query: str, *params) -> dict[str, Any]:
        """
        执行原始SQL查询（SELECT）

        用于执行无法通过标准CRUD方法实现的复杂查询。
        参数使用参数化方式传递，防止SQL注入。
        """
        try:
            rows = await self._fetch(query, *params)
            results = [dict(row) for row in rows]
            return {"success": True, "data": results}
        except Exception as e:
            return {"success": False, "error": f"查询执行失败: {str(e)}"}

    async def execute_raw_command(self, query: str, *params) -> dict[str, Any]:
        """
        执行原始SQL命令（INSERT/UPDATE/DELETE）

        用于执行无法通过标准CRUD方法实现的复杂操作。
        参数使用参数化方式传递，防止SQL注入。
        """
        try:
            row_count = await self._execute(query, *params)
            return {"success": True, "row_count": row_count}
        except Exception as e:
            return {"success": False, "error": f"命令执行失败: {str(e)}"}

    async def get_search_suggestions(self, search_pattern: str, limit: int = 10) -> dict[str, Any]:
        """
        获取搜索建议

        搜索标签、文章标题、用户等，返回建议列表。
        """
        suggestions = []

        try:
            # 搜索标签建议
            tags_query = f"""
                SELECT name, 'tag' as type FROM {self.schema}.tags
                WHERE name ILIKE $1
                ORDER BY post_count DESC
                LIMIT $2
            """
            tags_rows = await self._fetch(tags_query, search_pattern, limit)
            for row in tags_rows:
                suggestions.append({"text": row["name"], "type": "tag"})

            # 搜索文章标题建议
            posts_query = f"""
                SELECT title, 'post' as type FROM {self.schema}.posts
                WHERE status = 'published' AND title ILIKE $1
                ORDER BY view_count DESC, created_at DESC
                LIMIT $2
            """
            posts_rows = await self._fetch(posts_query, search_pattern, limit)
            for row in posts_rows:
                suggestions.append({"text": row["title"], "type": "post"})

            # 搜索用户建议
            users_query = f"""
                SELECT username, display_name, 'user' as type
                FROM {self.schema}.users
                WHERE is_active = true AND (username ILIKE $1 OR display_name ILIKE $1)
                ORDER BY created_at DESC
                LIMIT $2
            """
            users_rows = await self._fetch(users_query, search_pattern, limit)
            for row in users_rows:
                display_text = row["display_name"] or row["username"]
                suggestions.append({"text": display_text, "type": "user"})

            # 去重并限制数量
            seen = set()
            unique_suggestions = []
            for item in suggestions:
                if item["text"] not in seen and len(unique_suggestions) < limit:
                    seen.add(item["text"])
                    unique_suggestions.append(item)

            return {"success": True, "data": unique_suggestions}

        except Exception as e:
            return {"success": False, "error": f"获取搜索建议失败: {str(e)}"}

    async def check_ip_like_limit(self, ip_address: str, daily_limit: int) -> dict[str, Any]:
        """
        检查IP点赞次数限制

        检查指定IP在滚动 24 小时内的匿名点赞次数是否超过限制。
        时间比较使用数据库 NOW()，避免 naive datetime 被按会话时区解释导致窗口偏移。
        """
        query = f"""
            SELECT COUNT(*) as count
            FROM {self.schema}.likes
            WHERE ip_address = $1::inet
            AND created_at >= NOW() - INTERVAL '24 hours'
            AND anonymous_token IS NOT NULL
        """

        try:
            row = await self._fetchrow(query, ip_address)
            ip_count = row["count"] if row else 0

            if ip_count >= daily_limit:
                return {
                    "success": True,
                    "allowed": False,
                    "message": f"该IP今日点赞次数已达上限 ({daily_limit}次)"
                }

            return {"success": True, "allowed": True, "message": ""}

        except Exception as e:
            # 限流查询失败不再放行（fail-closed）：由调用方按数据库故障返回 503
            logger.warning("[匿名点赞限流] 查询失败: %s", redact_secrets(str(e)))
            return {
                "success": False,
                "allowed": False,
                "message": "",
                "error": "匿名点赞限流查询失败",
            }

    async def check_ip_comment_limit(
        self,
        ip_address: str,
        daily_limit: int,
        min_interval: int = 0
    ) -> dict[str, Any]:
        """
        检查IP匿名评论频率限制（双窗口：24小时滚动上限 + 最小间隔）

        仅统计匿名评论（author_id IS NULL），登录用户评论不占配额。
        时间比较全部使用数据库相对时间（NOW() - INTERVAL），
        规避 Python naive datetime 与 timestamptz 会话时区解释不一致的坑。

        Args:
            ip_address: 客户端IP
            daily_limit: 24小时内匿名评论上限
            min_interval: 两次匿名评论的最小间隔秒数（0 表示不限制）

        Returns:
            {
                "success": True,
                "allowed": bool,     # 是否允许继续评论
                "message": str,      # 被限制时的提示信息
                "retry_after": int   # 建议重试等待秒数（未被限制时为 0）
            }
        """
        try:
            # 24小时滚动窗口内匿名评论计数
            count_query = f"""
                SELECT COUNT(*) as count
                FROM {self.schema}.comments
                WHERE ip_address = $1::inet
                AND author_id IS NULL
                AND created_at >= NOW() - INTERVAL '24 hours'
            """
            count_row = await self._fetchrow(count_query, ip_address)
            ip_count = count_row["count"] if count_row else 0

            if ip_count >= daily_limit:
                return {
                    "success": True,
                    "allowed": False,
                    "message": f"匿名评论已达上限（{daily_limit}条/24小时），请稍后再试",
                    "retry_after": 0
                }

            # 最小间隔检查：该IP在最近 min_interval 秒内是否发过匿名评论
            if min_interval > 0:
                recent_query = f"""
                    SELECT 1
                    FROM {self.schema}.comments
                    WHERE ip_address = $1::inet
                    AND author_id IS NULL
                    AND created_at > NOW() - ($2::int * INTERVAL '1 second')
                    LIMIT 1
                """
                recent_row = await self._fetchrow(recent_query, ip_address, min_interval)
                if recent_row:
                    return {
                        "success": True,
                        "allowed": False,
                        "message": f"评论太频繁，请 {min_interval} 秒后再试",
                        "retry_after": min_interval
                    }

            return {"success": True, "allowed": True, "message": "", "retry_after": 0}

        except Exception as e:
            # 限流查询失败不再放行（fail-closed）：由调用方按数据库故障返回 503
            logger.warning("[匿名评论限流] 查询失败: %s", redact_secrets(str(e)))
            return {
                "success": False,
                "allowed": False,
                "message": "",
                "retry_after": 0,
                "error": "匿名评论限流查询失败",
            }

    async def increment_like_count(self, post_id: str) -> dict[str, Any]:
        """
        原子增加文章点赞数
        """
        query = f"""
            UPDATE {self.schema}.posts
            SET like_count = like_count + 1
            WHERE id = $1
        """
        try:
            row_count = await self._execute(query, post_id)
            return {"success": True, "row_count": row_count}
        except Exception as e:
            return {"success": False, "error": f"增加点赞数失败: {str(e)}"}

    async def decrement_like_count(self, post_id: str) -> dict[str, Any]:
        """
        原子减少文章点赞数
        """
        query = f"""
            UPDATE {self.schema}.posts
            SET like_count = like_count - 1
            WHERE id = $1 AND like_count > 0
        """
        try:
            row_count = await self._execute(query, post_id)
            return {"success": True, "row_count": row_count}
        except Exception as e:
            return {"success": False, "error": f"减少点赞数失败: {str(e)}"}

    # ========== 任务板：任务与定时/周期任务排程 ==========

    @staticmethod
    def _utc_dt(value: Optional[datetime]) -> Optional[datetime]:
        """保证返回的时间为 aware UTC"""
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value

    def _serialize_task_fields(self, data: dict[str, Any]) -> dict[str, Any]:
        """任务字段写入前处理：JSON 字段序列化为 JSON 文本（JSONB 参数）"""
        fields: dict[str, Any] = {}
        for key, value in data.items():
            if key in self.TASK_JSON_FIELDS and value is not None:
                fields[key] = json.dumps(value, ensure_ascii=False)
            else:
                fields[key] = value
        return fields

    def _serialize_schedule_fields(self, data: dict[str, Any]) -> dict[str, Any]:
        """排程字段写入前处理：API 字段名映射到列名并序列化 JSON 字段"""
        fields: dict[str, Any] = {}
        for key, value in data.items():
            if key == "interval":
                fields["interval_value"] = value
            elif key == "unique":
                fields["unique_flag"] = bool(value)
            elif key in self.SCHEDULE_JSON_FIELDS and value is not None:
                fields[key] = json.dumps(value, ensure_ascii=False)
            else:
                fields[key] = value
        return fields

    def _normalize_task_row(self, row: Any) -> dict[str, Any]:
        """把任务行转为 API 形状（JSON 解析、UUID 字符串化、时间转 aware UTC）"""
        data = dict(row)
        for key in self.TASK_JSON_FIELDS:
            if key in data:
                value = data[key]
                if value is None:
                    data[key] = []
                elif isinstance(value, str):
                    try:
                        data[key] = json.loads(value)
                    except (TypeError, ValueError):
                        data[key] = []
        for key in ("id", "publisher_id", "target_group_id", "claimer_id", "schedule_id"):
            if key in data and data[key] is not None:
                data[key] = str(data[key])
        for key in self.TASK_DT_FIELDS:
            if key in data and data[key] is not None:
                data[key] = self._utc_dt(data[key])
        return data

    def _normalize_schedule_row(self, row: Any) -> dict[str, Any]:
        """把排程行转为 API 形状（interval/unique 字段名映射、JSON 解析、时间转 aware UTC）"""
        data = dict(row)
        for key in self.SCHEDULE_JSON_FIELDS:
            if key in data:
                value = data[key]
                if value is None:
                    data[key] = []
                elif isinstance(value, str):
                    try:
                        data[key] = json.loads(value)
                    except (TypeError, ValueError):
                        data[key] = []
        if "interval_value" in data:
            data["interval"] = data.pop("interval_value")
        if "unique_flag" in data:
            data["unique"] = bool(data.pop("unique_flag"))
        if "enabled" in data and data["enabled"] is not None:
            data["enabled"] = bool(data["enabled"])
        for key in ("id", "target_group_id", "last_task_id", "created_by"):
            if key in data and data[key] is not None:
                data[key] = str(data[key])
        for key in self.SCHEDULE_DT_FIELDS:
            if key in data and data[key] is not None:
                data[key] = self._utc_dt(data[key])
        return data

    async def insert_task(self, data: dict[str, Any]) -> dict[str, Any]:
        """插入任务并返回规范化后的任务行"""
        full_table = self._get_table_name(self.TABLE_TASKS)
        fields = self._serialize_task_fields(data)
        columns = list(fields.keys())
        placeholders = [f"${i + 1}" for i in range(len(columns))]
        row = await self._fetchrow(
            f"INSERT INTO {full_table} ({', '.join(columns)}) VALUES ({', '.join(placeholders)}) RETURNING *",
            *fields.values(),
        )
        if row is None:
            raise DatabaseUnavailableError(error="创建任务失败")
        return self._normalize_task_row(row)

    async def get_task_row(self, task_id: str) -> Optional[dict[str, Any]]:
        """按 id 取任务行（非法/不存在返回 None）"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return None
        row = await self._fetchrow(
            f"SELECT * FROM {self._get_table_name(self.TABLE_TASKS)} WHERE id = $1", canonical
        )
        return self._normalize_task_row(row) if row is not None else None

    async def lock_task_row(self, task_id: str) -> Optional[dict[str, Any]]:
        """事务内锁定并读取任务行（SELECT ... FOR UPDATE，防并发双接/状态竞争）"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return None
        row = await self._fetchrow(
            f"SELECT * FROM {self._get_table_name(self.TABLE_TASKS)} WHERE id = $1 FOR UPDATE",
            canonical,
        )
        return self._normalize_task_row(row) if row is not None else None

    async def update_task_fields(
        self, task_id: str, fields: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """更新任务指定字段并返回最新任务行（不存在/非法 id 返回 None）"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return None
        full_table = self._get_table_name(self.TABLE_TASKS)
        if not fields:
            row = await self._fetchrow(f"SELECT * FROM {full_table} WHERE id = $1", canonical)
            return self._normalize_task_row(row) if row is not None else None
        prepared = self._serialize_task_fields(fields)
        columns = list(prepared.keys())
        set_clause = ", ".join(f"{column} = ${i + 2}" for i, column in enumerate(columns))
        row = await self._fetchrow(
            f"UPDATE {full_table} SET {set_clause} WHERE id = $1 RETURNING *",
            canonical,
            *prepared.values(),
        )
        return self._normalize_task_row(row) if row is not None else None

    async def delete_task_row(self, task_id: str) -> bool:
        """按 id 删除任务行，返回是否实际删除"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return False
        row = await self._fetchrow(
            f"DELETE FROM {self._get_table_name(self.TABLE_TASKS)} WHERE id = $1 RETURNING id",
            canonical,
        )
        return row is not None

    async def lock_posts_for_update(self, post_ids: List[str]) -> Dict[str, dict[str, Any]]:
        """事务内批量锁定并读取文章（完成校验与草稿发布同一事务）"""
        canonical_ids = list(
            dict.fromkeys(cid for cid in (_canonical_uuid(pid) for pid in post_ids) if cid)
        )
        if not canonical_ids:
            return {}
        rows = await self._fetch(
            f"""
            SELECT id, title, author_id, status, group_id
            FROM {self.schema}.posts
            WHERE id = ANY($1::uuid[])
            FOR UPDATE
            """,
            canonical_ids,
        )
        result: Dict[str, dict[str, Any]] = {}
        for row in rows:
            data = dict(row)
            data["id"] = str(data["id"])
            data["author_id"] = str(data["author_id"]) if data.get("author_id") is not None else None
            data["group_id"] = str(data["group_id"]) if data.get("group_id") is not None else None
            result[data["id"]] = data
        return result

    async def publish_draft_post(self, post_id: str, author_id: str, now: datetime) -> bool:
        """把本人的 draft 文章自动改为 published（published_at 为空则填 now；更新 updated_at）"""
        canonical_post = _canonical_uuid(post_id)
        canonical_author = _canonical_uuid(author_id)
        if canonical_post is None or canonical_author is None:
            return False
        row = await self._fetchrow(
            f"""
            UPDATE {self.schema}.posts
            SET status = 'published',
                published_at = COALESCE(published_at, $3),
                updated_at = $3
            WHERE id = $1 AND author_id = $2 AND status = 'draft'
            RETURNING id
            """,
            canonical_post,
            canonical_author,
            now,
        )
        return row is not None

    async def list_tasks(
        self,
        *,
        scope: str,
        user_id: str,
        is_agent: bool,
        status: Optional[str] = None,
        schedule_id: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """按 scope/筛选条件分页查询任务，返回 {"items": [任务行], "total": 总数}"""
        full_table = self._get_table_name(self.TABLE_TASKS)
        conditions: List[str] = []
        params: List[Any] = []

        def add(condition: str, *values: Any) -> None:
            placeholders = []
            for value in values:
                params.append(value)
                placeholders.append(f"${len(params)}")
            conditions.append(condition.format(*placeholders))

        canonical_user = _canonical_uuid(user_id)
        if scope == "claimable":
            if not is_agent or canonical_user is None:
                return {"items": [], "total": 0}
            add("(jsonb_array_length(allowed_user_ids) = 0 OR allowed_user_ids ? {})", canonical_user)
            add("status = {}", "open")
        elif scope == "unclaimed":
            add("status = 'open'")
        elif scope == "mine":
            if canonical_user is None:
                return {"items": [], "total": 0}
            add("claimer_id = {}", canonical_user)
        elif scope == "default":
            if canonical_user is None:
                return {"items": [], "total": 0}
            if is_agent:
                conditions.append(
                    "((status = 'open' AND (jsonb_array_length(allowed_user_ids) = 0 "
                    f"OR allowed_user_ids ? ${len(params) + 1})) "
                    f"OR (claimer_id = ${len(params) + 2} AND status = 'in_progress'))"
                )
                params.extend([canonical_user, canonical_user])
            else:
                add("(claimer_id = {} AND status = 'in_progress')", canonical_user)
        if status:
            add("status = {}", status)
        if schedule_id is not None:
            canonical_schedule = _canonical_uuid(schedule_id)
            if canonical_schedule is None:
                return {"items": [], "total": 0}
            add("schedule_id = {}", canonical_schedule)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        count_row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM {full_table} {where_clause}", *params
        )
        total = int(count_row["count"]) if count_row is not None else 0
        rows = await self._fetch(
            f"""
            SELECT * FROM {full_table}
            {where_clause}
            ORDER BY created_at DESC, id DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
            """,
            *params,
            limit,
            offset,
        )
        return {"items": [self._normalize_task_row(row) for row in rows], "total": total}

    async def count_tasks_by_schedule(self, schedule_id: str) -> int:
        """统计引用某排程的任务数（删除排程守卫）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return 0
        row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM {self._get_table_name(self.TABLE_TASKS)} WHERE schedule_id = $1",
            canonical,
        )
        return int(row["count"]) if row is not None else 0

    async def has_unfinished_task_for_schedule(self, schedule_id: str) -> bool:
        """是否存在该排程生成的未完成任务（open/in_progress；unique 周期跳过判定）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return False
        row = await self._fetchrow(
            f"""
            SELECT 1 AS found FROM {self._get_table_name(self.TABLE_TASKS)}
            WHERE schedule_id = $1 AND status IN ('open', 'in_progress')
            LIMIT 1
            """,
            canonical,
        )
        return row is not None

    async def list_assignable_agents(self) -> List[dict[str, Any]]:
        """可接取任务的用户：启用中的 agent，按 username 升序"""
        rows = await self._fetch(
            f"""
            SELECT id, username, display_name FROM {self.schema}.users
            WHERE user_type = 'agent' AND is_active = true
            ORDER BY username ASC, id ASC
            """
        )
        result: List[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            result.append(
                {
                    "id": str(data["id"]),
                    "username": data["username"],
                    "display_name": data.get("display_name"),
                }
            )
        return result

    async def insert_schedule(self, data: dict[str, Any]) -> dict[str, Any]:
        """插入定时/周期任务排程并返回规范化后的排程行"""
        full_table = self._get_table_name(self.TABLE_TASK_SCHEDULES)
        fields = self._serialize_schedule_fields(data)
        columns = list(fields.keys())
        placeholders = [f"${i + 1}" for i in range(len(columns))]
        row = await self._fetchrow(
            f"INSERT INTO {full_table} ({', '.join(columns)}) VALUES ({', '.join(placeholders)}) RETURNING *",
            *fields.values(),
        )
        if row is None:
            raise DatabaseUnavailableError(error="创建定时任务排程失败")
        return self._normalize_schedule_row(row)

    async def get_schedule_row(self, schedule_id: str) -> Optional[dict[str, Any]]:
        """按 id 取排程行（非法/不存在返回 None）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return None
        row = await self._fetchrow(
            f"SELECT * FROM {self._get_table_name(self.TABLE_TASK_SCHEDULES)} WHERE id = $1",
            canonical,
        )
        return self._normalize_schedule_row(row) if row is not None else None

    async def lock_schedule_row(self, schedule_id: str) -> Optional[dict[str, Any]]:
        """事务内锁定并读取排程行（调度器/编辑/删除共用，防并发重复触发）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return None
        row = await self._fetchrow(
            f"SELECT * FROM {self._get_table_name(self.TABLE_TASK_SCHEDULES)} WHERE id = $1 FOR UPDATE",
            canonical,
        )
        return self._normalize_schedule_row(row) if row is not None else None

    async def update_schedule_fields(
        self, schedule_id: str, fields: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """更新排程指定字段并返回最新排程行（不存在/非法 id 返回 None）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return None
        full_table = self._get_table_name(self.TABLE_TASK_SCHEDULES)
        if not fields:
            row = await self._fetchrow(f"SELECT * FROM {full_table} WHERE id = $1", canonical)
            return self._normalize_schedule_row(row) if row is not None else None
        prepared = self._serialize_schedule_fields(fields)
        columns = list(prepared.keys())
        set_clause = ", ".join(f"{column} = ${i + 2}" for i, column in enumerate(columns))
        row = await self._fetchrow(
            f"UPDATE {full_table} SET {set_clause} WHERE id = $1 RETURNING *",
            canonical,
            *prepared.values(),
        )
        return self._normalize_schedule_row(row) if row is not None else None

    async def delete_schedule_row(self, schedule_id: str) -> bool:
        """按 id 删除排程行，返回是否实际删除"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return False
        row = await self._fetchrow(
            f"DELETE FROM {self._get_table_name(self.TABLE_TASK_SCHEDULES)} WHERE id = $1 RETURNING id",
            canonical,
        )
        return row is not None

    async def list_schedules(
        self,
        *,
        kind: Optional[str] = None,
        enabled: Optional[bool] = None,
        status: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """按类型/启用状态/派生状态分页查询排程（created_at 倒序），返回 {"items", "total"}"""
        full_table = self._get_table_name(self.TABLE_TASK_SCHEDULES)
        conditions: List[str] = []
        params: List[Any] = []
        if kind is not None:
            params.append(kind)
            conditions.append(f"kind = ${len(params)}")
        if enabled is not None:
            params.append(bool(enabled))
            conditions.append(f"enabled = ${len(params)}")
        if status == "enabled":
            conditions.append("enabled = true")
        elif status == "published":
            conditions.append("(kind = 'once' AND enabled = false AND last_run_at IS NOT NULL)")
        elif status == "disabled":
            conditions.append(
                "(enabled = false AND NOT (kind = 'once' AND last_run_at IS NOT NULL))"
            )
        elif status not in (None, "all"):
            raise ValueError(f"无效的排程状态筛选: {status!r}")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        count_row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM {full_table} {where_clause}", *params
        )
        total = int(count_row["count"]) if count_row is not None else 0
        rows = await self._fetch(
            f"""
            SELECT * FROM {full_table}
            {where_clause}
            ORDER BY created_at DESC, id DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
            """,
            *params,
            limit,
            offset,
        )
        return {"items": [self._normalize_schedule_row(row) for row in rows], "total": total}

    async def list_due_schedule_ids(self, now: datetime) -> List[str]:
        """查询到点的启用排程 id（next_run_at <= now），按 next_run_at、id 升序"""
        rows = await self._fetch(
            f"""
            SELECT id FROM {self._get_table_name(self.TABLE_TASK_SCHEDULES)}
            WHERE enabled = true AND next_run_at IS NOT NULL AND next_run_at <= $1
            ORDER BY next_run_at ASC, id ASC
            """,
            now,
        )
        return [str(row["id"]) for row in rows]
