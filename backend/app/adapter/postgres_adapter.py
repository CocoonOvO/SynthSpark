"""
PostgreSQL 业务库适配器
用于存储业务数据：用户、文章、标签、分组等
使用 asyncpg 实现异步操作
"""
import asyncio
import contextvars
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional, Union, List
import asyncpg
from pydantic import BaseModel

from ..errors import AppError, DatabaseUnavailableError
from ..logging_config import redact_secrets
from .base import BaseAdapter

logger = logging.getLogger(__name__)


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
    
    # 所有表名列表
    ALL_TABLES = [TABLE_USERS, TABLE_POSTS, TABLE_TAGS, TABLE_GROUPS, TABLE_POST_TAGS, TABLE_COMMENTS, TABLE_LIKES, TABLE_EXTERNAL_LINKS, TABLE_USER_API_TOKENS]
    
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
        - 块内抛出异常时整体回滚并原样向上抛出（唯一/FK 冲突仍为对应异常类型）
        """
        if self._tx_var.get() is not None:
            yield self
            return
        if not self._pool:
            raise DatabaseUnavailableError(error="数据库连接尚未建立")
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    token = self._tx_var.set(conn)
                    try:
                        yield self
                    finally:
                        self._tx_var.reset(token)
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
            logger.warning("[PostgreSQL] 事务失败: %s", redact_secrets(str(e)))
            raise self._wrap_db_error(e) from e
    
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
        
        row = await self._fetchrow(query, *values)
        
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
        
        row = await self._fetchrow(query, id, *values)
        
        if row is None:
            return {"success": False, "error": f"Record not found in {table}"}
        
        return {"success": True, "id": str(row["id"])}
    
    async def delete(self, table: str, id: Union[str, int]) -> dict[str, Any]:
        """删除数据"""
        full_table = self._get_table_name(table)
        query = f"DELETE FROM {full_table} WHERE id = $1 RETURNING id"
        row = await self._fetchrow(query, id)
        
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
        # 对已存在的旧表执行幂等迁移（匿名评论支持 + 点赞/评论 IP 落库）
        await self.ensure_anonymous_features()
        # 迁移 users.token_version（旧库默认 0；旧 token 无版本声明按 0 处理）
        await self.ensure_token_version()
        # 幂等补建高频查询索引
        await self.ensure_indexes()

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

            # likes 表：确保存在且含 ip_address 列（旧库可能整表缺失）
            await self.create_table(self.TABLE_LIKES)
            await self._ensure_column(self.TABLE_LIKES, "ip_address", "ip_address INET")
            await self._ensure_column(self.TABLE_LIKES, "user_id", "user_id UUID")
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
        """为文章添加标签"""
        try:
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    # 添加关联
                    await conn.execute(
                        f"INSERT INTO {self.schema}.post_tags (post_id, tag_id) VALUES ($1, $2)",
                        post_id, tag_id
                    )
                    # 更新标签使用计数
                    await conn.execute(
                        f"UPDATE {self.schema}.tags SET post_count = post_count + 1 WHERE id = $1",
                        tag_id
                    )
            return {"success": True}
        except asyncpg.UniqueViolationError:
            return {"success": False, "error": "Tag already added to post"}

    async def remove_post_tag(self, post_id: str, tag_id: str) -> dict[str, Any]:
        """移除文章的标签"""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # 移除关联
                await conn.execute(
                    f"DELETE FROM {self.schema}.post_tags WHERE post_id = $1 AND tag_id = $2",
                    post_id, tag_id
                )
                # 更新标签使用计数（下限 0：历史脏数据可能已经偏小，
                # 单纯 -1 会把它压成负数，GREATEST 保证不会）
                await conn.execute(
                    f"UPDATE {self.schema}.tags SET post_count = GREATEST(post_count - 1, 0) WHERE id = $1",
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
    
    async def search(
        self,
        query: str,
        search_type: str = "all",
        limit: int = 20,
        offset: int = 0
    ) -> dict[str, Any]:
        """
        全文搜索
        
        使用PostgreSQL的tsvector进行全文搜索，支持中文。
        现阶段使用简单的LIKE查询作为基础实现，后续可升级为tsvector。
        
        Args:
            query: 搜索关键词
            search_type: 搜索类型 (all/posts/tags/users/groups/comments)
            limit: 返回数量
            offset: 偏移量
            
        Returns:
            搜索结果字典，包含各类型数据
        """
        if not query or not query.strip():
            return {
                "success": True,
                "data": {
                    "posts": [],
                    "tags": [],
                    "users": [],
                    "groups": [],
                    "comments": [],
                    "total": 0
                }
            }
        
        search_pattern = f"%{query.strip()}%"
        results = {
            "posts": [],
            "tags": [],
            "users": [],
            "groups": [],
            "comments": [],
            "total": 0
        }
        
        # BUG-028修复: 当type=all时，limit应该限制所有结果的总数
        # 使用remaining_limit来跟踪剩余可返回的结果数
        remaining_limit = limit
        
        try:
            # 搜索文章
            if search_type in ["all", "posts"] and remaining_limit > 0:
                posts_query = f"""
                    SELECT id, title, slug, introduction, cover_image, status,
                           author_id, group_id, view_count, created_at, updated_at
                    FROM {self.schema}.posts
                    WHERE status = 'published'
                    AND (title ILIKE $1 OR introduction ILIKE $1 OR content ILIKE $1)
                    ORDER BY 
                        CASE 
                            WHEN title ILIKE $2 THEN 1
                            WHEN introduction ILIKE $2 THEN 2
                            ELSE 3
                        END,
                        created_at DESC
                    LIMIT $3 OFFSET $4
                """
                posts_rows = await self._fetch(posts_query, search_pattern, search_pattern, remaining_limit, offset)
                
                for row in posts_rows:
                    if search_type == "all" and len(results["posts"]) >= remaining_limit:
                        break
                    data = dict(row)
                    data["id"] = str(data["id"])
                    data["author_id"] = str(data["author_id"]) if data.get("author_id") else None
                    data["group_id"] = str(data["group_id"]) if data.get("group_id") else None
                    # BUG-029修复: 确保slug和status字段存在
                    data["slug"] = data.get("slug", "")
                    data["status"] = data.get("status", "published")
                    results["posts"].append(data)
                
                if search_type == "all":
                    remaining_limit -= len(results["posts"])
                
                # 获取文章总数
                posts_count_query = f"""
                    SELECT COUNT(*) as count FROM {self.schema}.posts
                    WHERE status = 'published'
                    AND (title ILIKE $1 OR introduction ILIKE $1 OR content ILIKE $1)
                """
                posts_count_row = await self._fetchrow(posts_count_query, search_pattern)
                results["total"] += posts_count_row["count"] if posts_count_row else 0
            
            # 搜索标签
            if search_type in ["all", "tags"] and remaining_limit > 0:
                tags_query = f"""
                    SELECT * FROM {self.schema}.tags
                    WHERE name ILIKE $1 OR description ILIKE $1
                    ORDER BY post_count DESC, name ASC
                    LIMIT $2 OFFSET $3
                """
                tags_rows = await self._fetch(tags_query, search_pattern, remaining_limit, offset)
                
                for row in tags_rows:
                    if search_type == "all" and len(results["tags"]) >= remaining_limit:
                        break
                    data = dict(row)
                    data["id"] = str(data["id"])
                    results["tags"].append(data)
                
                if search_type == "all":
                    remaining_limit -= len(results["tags"])
                
                # 获取标签总数
                tags_count_query = f"""
                    SELECT COUNT(*) as count FROM {self.schema}.tags
                    WHERE name ILIKE $1 OR description ILIKE $1
                """
                tags_count_row = await self._fetchrow(tags_count_query, search_pattern)
                results["total"] += tags_count_row["count"] if tags_count_row else 0
            
            # 搜索用户
            if search_type in ["all", "users"] and remaining_limit > 0:
                users_query = f"""
                    SELECT id, username, display_name, avatar_url, bio, user_type, 
                           agent_model, agent_provider, created_at
                    FROM {self.schema}.users
                    WHERE is_active = true
                    AND (username ILIKE $1 OR display_name ILIKE $1 OR bio ILIKE $1)
                    ORDER BY created_at DESC
                    LIMIT $2 OFFSET $3
                """
                users_rows = await self._fetch(users_query, search_pattern, remaining_limit, offset)
                
                for row in users_rows:
                    if search_type == "all" and len(results["users"]) >= remaining_limit:
                        break
                    data = dict(row)
                    data["id"] = str(data["id"])
                    results["users"].append(data)
                
                if search_type == "all":
                    remaining_limit -= len(results["users"])
                
                # 获取用户总数
                users_count_query = f"""
                    SELECT COUNT(*) as count FROM {self.schema}.users
                    WHERE is_active = true
                    AND (username ILIKE $1 OR display_name ILIKE $1 OR bio ILIKE $1)
                """
                users_count_row = await self._fetchrow(users_count_query, search_pattern)
                results["total"] += users_count_row["count"] if users_count_row else 0
            
            # 搜索分组
            if search_type in ["all", "groups"] and remaining_limit > 0:
                groups_query = f"""
                    SELECT * FROM {self.schema}.groups
                    WHERE name ILIKE $1 OR description ILIKE $1
                    ORDER BY post_count DESC, sort_order ASC
                    LIMIT $2 OFFSET $3
                """
                groups_rows = await self._fetch(groups_query, search_pattern, remaining_limit, offset)
                
                for row in groups_rows:
                    if search_type == "all" and len(results["groups"]) >= remaining_limit:
                        break
                    data = dict(row)
                    data["id"] = str(data["id"])
                    results["groups"].append(data)
                
                if search_type == "all":
                    remaining_limit -= len(results["groups"])
                
                # 获取分组总数
                groups_count_query = f"""
                    SELECT COUNT(*) as count FROM {self.schema}.groups
                    WHERE name ILIKE $1 OR description ILIKE $1
                """
                groups_count_row = await self._fetchrow(groups_count_query, search_pattern)
                results["total"] += groups_count_row["count"] if groups_count_row else 0
            
            # 搜索评论
            if search_type in ["all", "comments"] and remaining_limit > 0:
                # LEFT JOIN：匿名评论（author_id 为空）也能被搜到，作者信息回退为 author_name
                comments_query = f"""
                    SELECT c.*, COALESCE(u.username, c.author_name) as author_name,
                           u.display_name as author_display_name,
                           u.avatar_url as author_avatar_url
                    FROM {self.schema}.comments c
                    JOIN {self.schema}.posts p ON p.id = c.post_id AND p.status = 'published'
                    LEFT JOIN {self.schema}.users u ON c.author_id = u.id
                    WHERE c.is_deleted = false
                    AND c.content ILIKE $1
                    ORDER BY c.created_at DESC
                    LIMIT $2 OFFSET $3
                """
                comments_rows = await self._fetch(comments_query, search_pattern, remaining_limit, offset)
                
                for row in comments_rows:
                    if search_type == "all" and len(results["comments"]) >= remaining_limit:
                        break
                    data = dict(row)
                    data["id"] = str(data["id"])
                    data["post_id"] = str(data["post_id"]) if data.get("post_id") else None
                    data["author_id"] = str(data["author_id"]) if data.get("author_id") else None
                    data["parent_id"] = str(data["parent_id"]) if data.get("parent_id") else None
                    results["comments"].append(data)
                
                if search_type == "all":
                    remaining_limit -= len(results["comments"])
                
                # 获取评论总数
                comments_count_query = f"""
                    SELECT COUNT(*) as count FROM {self.schema}.comments c
                    JOIN {self.schema}.posts p ON p.id = c.post_id AND p.status = 'published'
                    WHERE c.is_deleted = false
                    AND c.content ILIKE $1
                """
                comments_count_row = await self._fetchrow(comments_count_query, search_pattern)
                results["total"] += comments_count_row["count"] if comments_count_row else 0

            return {"success": True, "data": results}

        except Exception as e:
            return {"success": False, "error": f"搜索失败: {str(e)}"}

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
                    (SELECT COUNT(*) FROM {self.schema}.users WHERE user_type = 'agent') as agent_count,
                    (SELECT COUNT(*) FROM {self.schema}.posts) as post_count,
                    (SELECT COALESCE(SUM(view_count), 0) FROM {self.schema}.posts) as total_views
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
            return {"success": False, "error": f"获取统计数据失败: {str(e)}"}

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
