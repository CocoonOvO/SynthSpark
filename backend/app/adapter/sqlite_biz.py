"""
SQLite 业务库适配器
使用 aiosqlite 实现异步操作，接口与 PostgresAdapter 对齐（支持矩阵：PostgreSQL + SQLite）。

说明：
- 适用于单机/开发/测试场景；生产推荐 PostgreSQL
- 表结构、字段名、默认值与 PostgreSQL 保持一致（UUID 以 TEXT 存储、布尔以 0/1 存储、
  时间以 UTC 文本 "YYYY-MM-DD HH:MM:SS.ffffff" 存储，读出时统一转为 aware UTC datetime）
- 唯一约束冲突与 PostgreSQL 一样抛出 asyncpg.UniqueViolationError，供上层统一捕获
- 已知差异见交付说明（如无 schema/INET 类型、时间精度为微秒文本、SQLite 不支持并发写等）
"""
import asyncio
import contextvars
import json
import logging
import re
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

import aiosqlite
import asyncpg
from pydantic import BaseModel

from ..errors import AppError, DatabaseUnavailableError
from ..logging_config import redact_secrets
from .base import BaseAdapter

logger = logging.getLogger(__name__)

_DT_FIELDS = ("created_at", "updated_at", "published_at")
_UUID_FIELDS = ("id", "author_id", "group_id", "post_id", "tag_id", "parent_id", "created_by")


def _canonical_uuid(value: Any) -> Optional[str]:
    """把值规范化为标准小写 UUID 文本；非法返回 None"""
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, TypeError, AttributeError):
        return None


class SQLiteBizAdapter(BaseAdapter):
    """SQLite 业务数据库适配器（与 PostgresAdapter 同契约）"""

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

    ALL_TABLES = [
        TABLE_USERS,
        TABLE_GROUPS,
        TABLE_TAGS,
        TABLE_POSTS,
        TABLE_POST_TAGS,
        TABLE_COMMENTS,
        TABLE_LIKES,
        TABLE_EXTERNAL_LINKS,
        TABLE_USER_API_TOKENS,
        TABLE_TASK_SCHEDULES,
        TABLE_TASKS,
    ]

    def __init__(self, dsn: str = "sqlite+aiosqlite:///:memory:"):
        """
        初始化适配器

        Args:
            dsn: SQLite 连接字符串，支持 sqlite:///path、sqlite+aiosqlite:///path、
                 sqlite+aiosqlite:///:memory:（也兼容纯文件路径）
        """
        self.dsn = dsn or "sqlite+aiosqlite:///:memory:"
        self._conn: Optional[aiosqlite.Connection] = None
        self._columns_cache: dict[str, tuple[set, set]] = {}
        # 单连接串行化：写事务用可重入锁按协程串行，避免并发事务互相串改
        self._op_lock = asyncio.Lock()
        self._lock_owner = None
        self._lock_depth = 0
        self._tx_var: contextvars.ContextVar = contextvars.ContextVar(
            f"sqlite_tx_{id(self)}", default=None
        )

        if ":memory:" in self.dsn:
            self.db_path = ":memory:"
        elif "///" in self.dsn:
            self.db_path = self.dsn.split("///", 1)[1]
        elif "://" in self.dsn:
            self.db_path = self.dsn.split("://", 1)[1]
        else:
            self.db_path = self.dsn

    @property
    def schema(self) -> str:
        """SQLite 的默认 schema 名为 main"""
        return "main"

    # ========== 连接与基础执行 ==========

    async def connect(self) -> None:
        """建立数据库连接（启用外键约束；autocommit 模式便于显式事务）"""
        self._conn = await aiosqlite.connect(self.db_path, isolation_level=None)
        await self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.row_factory = aiosqlite.Row

    async def disconnect(self) -> None:
        """关闭数据库连接"""
        if self._conn:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise DatabaseUnavailableError(error="数据库连接尚未建立")
        return self._conn

    @asynccontextmanager
    async def _locked(self):
        """可重入协程锁：同一协程事务内嵌套调用可重入，其他协程等待其提交/回滚"""
        task = asyncio.current_task()
        if self._lock_owner is task and self._lock_depth > 0:
            self._lock_depth += 1
            try:
                yield
            finally:
                self._lock_depth -= 1
            return
        await self._op_lock.acquire()
        self._lock_owner = task
        self._lock_depth = 1
        try:
            yield
        finally:
            self._lock_depth -= 1
            if self._lock_depth == 0:
                self._lock_owner = None
                self._op_lock.release()

    async def _execute(self, query: str, *args) -> int:
        """执行 SQL 并返回受影响行数；事务中不自动提交（由事务上下文统一提交/回滚）"""
        async with self._locked():
            conn = self._require_conn()
            try:
                cursor = await conn.execute(query, args)
                if self._tx_var.get() is None:
                    await conn.commit()
                return cursor.rowcount
            except sqlite3.IntegrityError:
                raise
            except sqlite3.Error as e:
                logger.warning("[SQLite] 执行失败: %s", redact_secrets(str(e)))
                raise DatabaseUnavailableError(error=str(e)) from e

    async def _fetchrow(self, query: str, *args) -> Optional[dict]:
        """获取单行结果"""
        async with self._locked():
            conn = self._require_conn()
            try:
                async with conn.execute(query, args) as cursor:
                    row = await cursor.fetchone()
                    return dict(row) if row else None
            except sqlite3.Error as e:
                logger.warning("[SQLite] 查询失败: %s", redact_secrets(str(e)))
                raise DatabaseUnavailableError(error=str(e)) from e

    async def _fetch(self, query: str, *args) -> List[dict]:
        """获取多行结果"""
        async with self._locked():
            conn = self._require_conn()
            try:
                async with conn.execute(query, args) as cursor:
                    rows = await cursor.fetchall()
                    return [dict(row) for row in rows]
            except sqlite3.Error as e:
                logger.warning("[SQLite] 查询失败: %s", redact_secrets(str(e)))
                raise DatabaseUnavailableError(error=str(e)) from e

    @asynccontextmanager
    async def transaction(self):
        """
        事务上下文（BEGIN IMMEDIATE + 可重入协程锁）

        - 同一协程内嵌套调用沿用外层事务；其他协程在锁上等待，避免共享连接串事务
        - 块内异常整体回滚并原样向上抛出；提交/回滚失败转 DatabaseUnavailableError
        """
        async with self._locked():
            if self._tx_var.get() is not None:
                yield self
                return
            conn = self._require_conn()
            try:
                await conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as e:
                logger.warning("[SQLite] 开启事务失败: %s", redact_secrets(str(e)))
                raise DatabaseUnavailableError(error=str(e)) from e
            token = self._tx_var.set(True)
            try:
                yield self
                await conn.execute("COMMIT")
            except BaseException:
                try:
                    await conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._tx_var.reset(token)

    # ========== 值转换与校验 ==========

    @staticmethod
    def _to_db_datetime(value: Any) -> Any:
        """把 datetime / ISO 字符串转为 SQLite 存储的 UTC 文本（保留微秒）"""
        if value is None:
            return None
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str):
            try:
                dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except ValueError:
                return value
        else:
            return value
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt.strftime("%Y-%m-%d %H:%M:%S.%f")

    @staticmethod
    def _parse_db_datetime(value: Any) -> Any:
        """把 SQLite 时间文本转为 aware UTC datetime（与 PG 返回类型对齐）"""
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str) and value.strip():
            try:
                dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except ValueError:
                return value
        else:
            return value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _normalize_row(self, row: Any) -> dict:
        """将 SQLite 行转为对外字典（JSON 解析、时间转 aware UTC、UUID 字符串化）"""
        data = dict(row)
        if "agent_config" in data and data["agent_config"]:
            try:
                data["agent_config"] = json.loads(data["agent_config"])
            except (TypeError, ValueError):
                pass
        for key in _UUID_FIELDS:
            if key in data and data[key] is not None:
                data[key] = str(data[key])
        for key in ("created_at", "updated_at", "published_at", "expires_at", "last_used_at"):
            if key in data and data[key] is not None:
                data[key] = self._parse_db_datetime(data[key])
        return data

    def _row_to_insert_data(self, row: Any) -> dict:
        """insert 返回的 data：时间字段用 ISO 字符串（与 PG insert 行为对齐）"""
        data = self._normalize_row(row)
        for key in _DT_FIELDS:
            if isinstance(data.get(key), datetime):
                data[key] = data[key].isoformat()
        return data

    def _validate_table(self, table: str) -> str:
        if table not in self.ALL_TABLES:
            raise ValueError(f"Invalid table name: {table}")
        return table

    async def _table_columns(self, table: str) -> tuple[set, set]:
        """读取并缓存表的列名（原样集合 + 小写集合）"""
        if table in self._columns_cache:
            return self._columns_cache[table]
        if not isinstance(table, str) or not table.replace("_", "").isalnum():
            raise ValueError(f"Invalid table name: {table!r}")
        rows = await self._fetch(f"PRAGMA table_info({table})")
        raw = {row["name"] for row in rows}
        lowered = {name.lower() for name in raw}
        self._columns_cache[table] = (raw, lowered)
        return raw, lowered

    async def _validate_filters(self, table: str, filters: Optional[dict]) -> None:
        """校验 filters 的键都是目标表上的真实列名"""
        if not filters:
            return
        _, lowered = await self._table_columns(table)
        for key in filters:
            if not isinstance(key, str) or not key.isidentifier() or key.lower() not in lowered:
                raise ValueError(f"非法的过滤字段: {key!r}")

    async def _validate_sort_by(self, table: str, sort_by: Optional[str]) -> None:
        """校验排序字段确实是目标表上存在的列"""
        if not sort_by:
            return
        if not isinstance(sort_by, str) or not sort_by.isidentifier():
            raise ValueError(f"非法的排序字段: {sort_by!r}")
        _, lowered = await self._table_columns(table)
        if sort_by.lower() not in lowered:
            raise ValueError(f"排序字段不存在: {sort_by!r}")

    async def _ensure_column(self, table: str, column: str, column_ddl: str) -> None:
        """幂等补列：列不存在则 ALTER TABLE ADD COLUMN"""
        _, lowered = await self._table_columns(table)
        if column.lower() in lowered:
            return
        await self._execute(f"ALTER TABLE {table} ADD COLUMN {column_ddl}")
        self._columns_cache.pop(table, None)

    # ========== 表管理 ==========

    async def create_table(self, name: str) -> dict[str, Any]:
        """创建业务表（字段与 PostgresAdapter 对齐）"""
        if name == self.TABLE_USERS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    email TEXT UNIQUE,
                    hashed_password TEXT NOT NULL,
                    display_name TEXT,
                    avatar_url TEXT,
                    bio TEXT,
                    user_type TEXT DEFAULT 'user',
                    agent_model TEXT,
                    agent_provider TEXT,
                    agent_config TEXT,
                    is_active INTEGER DEFAULT 1,
                    is_superuser INTEGER DEFAULT 0,
                    token_version INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_GROUPS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS groups (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT,
                    icon TEXT,
                    sort_order INTEGER DEFAULT 0,
                    post_count INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_TAGS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS tags (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT,
                    color TEXT,
                    post_count INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_POSTS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS posts (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    slug TEXT UNIQUE,
                    content TEXT NOT NULL,
                    introduction TEXT,
                    cover_image TEXT,
                    status TEXT DEFAULT 'draft',
                    author_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    group_id TEXT REFERENCES groups(id) ON DELETE SET NULL,
                    view_count INTEGER DEFAULT 0,
                    like_count INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    published_at TEXT
                )
            """)
        elif name == self.TABLE_POST_TAGS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS post_tags (
                    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
                    PRIMARY KEY (post_id, tag_id)
                )
            """)
        elif name == self.TABLE_COMMENTS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS comments (
                    id TEXT PRIMARY KEY,
                    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    author_id TEXT REFERENCES users(id) ON DELETE CASCADE,
                    author_name TEXT,
                    author_email TEXT,
                    ip_address TEXT,
                    content TEXT NOT NULL,
                    parent_id TEXT REFERENCES comments(id) ON DELETE CASCADE,
                    is_deleted INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_LIKES:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS likes (
                    id TEXT PRIMARY KEY,
                    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
                    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
                    anonymous_token TEXT,
                    like_type TEXT DEFAULT 'user',
                    ip_address TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_EXTERNAL_LINKS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS external_links (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    cover_image TEXT,
                    sort_order INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_USER_API_TOKENS:
            await self._execute("""
                CREATE TABLE IF NOT EXISTS user_api_tokens (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    token_hash TEXT UNIQUE NOT NULL,
                    scopes TEXT,
                    expires_at TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    created_by TEXT,
                    revoked INTEGER DEFAULT 0,
                    last_used_at TEXT,
                    UNIQUE(user_id, name)
                )
            """)
        elif name == self.TABLE_TASK_SCHEDULES:
            # 任务板：定时（once）/周期（periodic）任务排程（旧库幂等建表）
            await self._execute("""
                CREATE TABLE IF NOT EXISTS task_schedules (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    target_group_id TEXT REFERENCES groups(id) ON DELETE SET NULL,
                    target_tags TEXT NOT NULL DEFAULT '[]',
                    target_post_count INTEGER,
                    post_requirements TEXT NOT NULL DEFAULT '[]',
                    allowed_user_ids TEXT NOT NULL DEFAULT '[]',
                    run_at TEXT NOT NULL,
                    interval_value INTEGER,
                    unit TEXT,
                    unique_flag INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    next_run_at TEXT,
                    last_run_at TEXT,
                    last_task_id TEXT,
                    last_result TEXT,
                    created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
        elif name == self.TABLE_TASKS:
            # 任务板：任务（模板字段快照 + 状态机；schedule_id 关联生成来源排程）
            await self._execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    publisher_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    target_group_id TEXT REFERENCES groups(id) ON DELETE SET NULL,
                    target_tags TEXT NOT NULL DEFAULT '[]',
                    target_post_count INTEGER,
                    post_requirements TEXT NOT NULL DEFAULT '[]',
                    allowed_user_ids TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'open',
                    progress TEXT NOT NULL DEFAULT '',
                    claimer_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                    submitted_post_ids TEXT NOT NULL DEFAULT '[]',
                    schedule_id TEXT REFERENCES task_schedules(id) ON DELETE SET NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    claimed_at TEXT,
                    completed_at TEXT,
                    cancelled_at TEXT
                )
            """)
        else:
            return {"success": False, "error": f"Unknown table: {name}"}

        self._columns_cache.pop(name, None)
        return {"success": True, "message": f"Table '{name}' created"}

    async def drop_table(self, name: str) -> dict[str, Any]:
        """删除数据表"""
        if not isinstance(name, str) or not name.replace("_", "").isalnum():
            return {"success": False, "error": f"Invalid table name: {name!r}"}
        await self._execute(f"DROP TABLE IF EXISTS {name}")
        self._columns_cache.pop(name, None)
        return {"success": True, "message": f"Table '{name}' dropped"}

    async def ensure_anonymous_features(self) -> None:
        """幂等迁移：评论/点赞的匿名与 IP 落库相关列"""
        await self._ensure_column(self.TABLE_COMMENTS, "author_name", "author_name TEXT")
        await self._ensure_column(self.TABLE_COMMENTS, "author_email", "author_email TEXT")
        await self._ensure_column(self.TABLE_COMMENTS, "ip_address", "ip_address TEXT")
        await self._ensure_column(self.TABLE_LIKES, "anonymous_token", "anonymous_token TEXT")
        await self._ensure_column(self.TABLE_LIKES, "like_type", "like_type TEXT DEFAULT 'user'")
        await self._ensure_column(self.TABLE_LIKES, "ip_address", "ip_address TEXT")
        await self._ensure_column(self.TABLE_LIKES, "user_id", "user_id TEXT")

    async def ensure_token_version(self) -> None:
        """幂等迁移：users.token_version（旧 token 无版本声明按 0 处理）"""
        await self._ensure_column(
            self.TABLE_USERS, "token_version", "token_version INTEGER NOT NULL DEFAULT 0"
        )

    async def _migrate_schema(self) -> None:
        """旧库幂等迁移（列补齐与数据回填）"""
        await self.ensure_token_version()
        await self.ensure_anonymous_features()

        # 旧版 SQLite posts 用 summary 存简介；迁移到 introduction 并回填
        await self._ensure_column(self.TABLE_POSTS, "introduction", "introduction TEXT")
        await self._ensure_column(self.TABLE_POSTS, "published_at", "published_at TEXT")
        await self._ensure_column(self.TABLE_POSTS, "cover_image", "cover_image TEXT")
        post_raw, _ = await self._table_columns(self.TABLE_POSTS)
        if "summary" in post_raw:
            await self._execute(
                "UPDATE posts SET introduction = summary "
                "WHERE introduction IS NULL AND summary IS NOT NULL"
            )

    async def ensure_indexes(self) -> None:
        """幂等补建高频查询索引（与 PostgresAdapter 同名同列；缺列的历史表跳过）"""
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
            _, lowered = await self._table_columns(table)
            if not all(column in lowered for column in columns):
                continue
            columns_sql = ", ".join(columns)
            await self._execute(
                f"CREATE INDEX IF NOT EXISTS {index_name} ON {table} ({columns_sql})"
            )

    async def init_schema(self) -> None:
        """初始化所有业务表并执行幂等迁移、索引补建、点赞唯一约束与计数对账"""
        for table in self.ALL_TABLES:
            await self.create_table(table)
        await self._migrate_schema()
        await self.ensure_indexes()
        await self.ensure_likes_unique_constraints()
        await self.reconcile_like_counts()

    async def ensure_likes_unique_constraints(self) -> None:
        """
        幂等保障点赞唯一性：先清理历史重复点赞，再建部分唯一索引
        （SQLite 支持带 WHERE 的部分唯一索引；可重复执行）
        """
        try:
            async with self.transaction():
                await self._execute("""
                    DELETE FROM likes
                    WHERE user_id IS NOT NULL AND rowid NOT IN (
                        SELECT MIN(rowid) FROM likes
                        WHERE user_id IS NOT NULL GROUP BY post_id, user_id
                    )
                """)
                await self._execute("""
                    DELETE FROM likes
                    WHERE anonymous_token IS NOT NULL AND rowid NOT IN (
                        SELECT MIN(rowid) FROM likes
                        WHERE anonymous_token IS NOT NULL GROUP BY post_id, anonymous_token
                    )
                """)
                await self._execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_likes_post_user
                    ON likes (post_id, user_id) WHERE user_id IS NOT NULL
                """)
                await self._execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_likes_post_anonymous_token
                    ON likes (post_id, anonymous_token) WHERE anonymous_token IS NOT NULL
                """)
        except Exception as e:
            logger.warning("[SQLite][点赞唯一约束迁移] 失败: %s", redact_secrets(str(e)))

    async def reconcile_like_counts(self) -> dict[str, Any]:
        """按 likes 真实聚合对账/重建 posts.like_count 缓存列（仅更新不一致行，幂等）"""
        async with self.transaction():
            await self._execute("""
                UPDATE posts
                SET like_count = (SELECT COUNT(*) FROM likes WHERE likes.post_id = posts.id)
                WHERE like_count IS NOT (SELECT COUNT(*) FROM likes WHERE likes.post_id = posts.id)
            """)
        return {"success": True}

    async def _recompute_group_count(self, group_id: str) -> None:
        """按 posts 真实行数重算 groups.post_count（含草稿；事务内调用）"""
        await self._execute(
            """
            UPDATE groups
            SET post_count = (SELECT COUNT(*) FROM posts WHERE group_id = groups.id)
            WHERE id = ?
            """,
            group_id,
        )

    async def _real_like_count(self, post_id: str) -> int:
        """真实点赞数（likes 聚合）"""
        row = await self._fetchrow(
            "SELECT COUNT(*) AS count FROM likes WHERE post_id = ?", post_id
        )
        return int(row["count"]) if row else 0

    async def _sync_like_count(self, post_id: str) -> Optional[int]:
        """按 likes 真实数同步 posts.like_count 并返回最新值（文章不存在返回 None）"""
        await self._execute(
            """
            UPDATE posts
            SET like_count = (SELECT COUNT(*) FROM likes WHERE post_id = ?)
            WHERE id = ?
            """,
            post_id, post_id,
        )
        row = await self._fetchrow("SELECT like_count FROM posts WHERE id = ?", post_id)
        return int(row["like_count"]) if row else None

    async def get_or_create_tag(self, tag_name: str) -> dict[str, Any]:
        """事务内幂等查找或创建标签（ON CONFLICT DO NOTHING，避免并发创建冲突）"""
        new_id = str(uuid.uuid4())
        async with self.transaction():
            await self._execute(
                "INSERT INTO tags (id, name, post_count) VALUES (?, ?, 0) ON CONFLICT(name) DO NOTHING",
                new_id, tag_name,
            )
            row = await self._fetchrow("SELECT id FROM tags WHERE name = ?", tag_name)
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
        """原子点赞：事务串行化 + 幂等去重 + 匿名额限流同事务 + 真实计数同步"""
        if user_id is None and anonymous_token is None:
            raise ValueError("user_id 与 anonymous_token 至少提供一个")
        ip_address = ip_address or "127.0.0.1"
        try:
            async with self.transaction():
                post_row = await self._fetchrow("SELECT id FROM posts WHERE id = ?", post_id)
                if post_row is None:
                    return {
                        "success": True, "created": False, "already_liked": False,
                        "allowed": True, "like_count": 0, "message": "", "post_missing": True,
                    }
                if user_id is not None:
                    existing = await self._fetchrow(
                        "SELECT id FROM likes WHERE post_id = ? AND user_id = ? LIMIT 1",
                        post_id, user_id,
                    )
                else:
                    existing = await self._fetchrow(
                        "SELECT id FROM likes WHERE post_id = ? AND anonymous_token = ? LIMIT 1",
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
        原子创建评论：匿名限流检查与写入在同一事务（BEGIN IMMEDIATE 串行化）；
        限流查询失败按数据库故障抛 503（不 fail-open）。
        """
        comment_payload = dict(comment_data)
        effective_ip = comment_payload.get("ip_address") or "127.0.0.1"
        comment_payload["ip_address"] = effective_ip
        async with self.transaction():
            if anonymous:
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
        rows = await self._fetch(
            """
            SELECT l.post_id,
                   (SELECT COUNT(*) FROM likes l2 WHERE l2.post_id = l.post_id) AS like_count
            FROM likes l
            JOIN posts p ON p.id = l.post_id
            WHERE l.user_id = ? AND p.status = 'published'
            ORDER BY l.created_at DESC, l.id ASC
            LIMIT ? OFFSET ?
            """,
            user_id, limit, offset,
        )
        return {
            "success": True,
            "data": [
                {"post_id": str(row["post_id"]), "like_count": int(row["like_count"])}
                for row in rows
            ],
        }

    # ========== 通用 CRUD ==========

    async def insert(self, table: str, data: Union[BaseModel, dict]) -> dict[str, Any]:
        """插入数据（事务内执行；文章归属分组时同事务重算该组缓存篇数）"""
        self._validate_table(table)
        if isinstance(data, BaseModel):
            data_dict = data.model_dump(exclude_unset=True)
        else:
            data_dict = dict(data)

        if not data_dict.get("id"):
            data_dict["id"] = str(uuid.uuid4())
        if "agent_config" in data_dict and isinstance(data_dict["agent_config"], (dict, list)):
            data_dict["agent_config"] = json.dumps(data_dict["agent_config"])
        for key in _DT_FIELDS:
            if key in data_dict:
                data_dict[key] = self._to_db_datetime(data_dict[key])

        columns = list(data_dict.keys())
        placeholders = ", ".join(["?" for _ in columns])
        query = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
        async with self.transaction():
            try:
                await self._execute(query, *data_dict.values())
            except sqlite3.IntegrityError as e:
                # 唯一约束冲突对齐 PG 异常类型，便于上层（如 slug 冲突处理）统一捕获
                if "UNIQUE constraint failed" in str(e):
                    raise asyncpg.UniqueViolationError(str(e)) from e
                raise
            if table == self.TABLE_POSTS and data_dict.get("group_id"):
                await self._recompute_group_count(str(data_dict["group_id"]))
            row = await self._fetchrow(f"SELECT * FROM {table} WHERE id = ?", data_dict["id"])
        if row is None:
            return {"success": False, "error": f"Insert failed in {table}"}
        result = self._row_to_insert_data(row)
        return {"success": True, "id": str(result["id"]), "data": result}

    async def get(self, table: str, id: Union[str, int]) -> dict[str, Any]:
        """根据 ID 获取数据（数据库故障抛 DatabaseUnavailableError，不再伪装成 not found）"""
        self._validate_table(table)
        row = await self._fetchrow(f"SELECT * FROM {table} WHERE id = ?", id)
        if row is None:
            return {"success": False, "error": f"Record not found in {table}"}
        return {"success": True, "data": self._normalize_row(row)}

    async def update(self, table: str, id: Union[str, int], data: dict) -> dict[str, Any]:
        """更新数据（事务内执行；posts.group_id 变更/置空时重算旧组与新组缓存篇数）"""
        self._validate_table(table)
        if not data:
            return {"success": False, "error": "No data to update"}

        data = dict(data)
        if "agent_config" in data and isinstance(data["agent_config"], (dict, list)):
            data["agent_config"] = json.dumps(data["agent_config"])
        for key in _DT_FIELDS:
            if key in data:
                data[key] = self._to_db_datetime(data[key])
        if table in (self.TABLE_USERS, self.TABLE_POSTS, self.TABLE_GROUPS):
            data["updated_at"] = self._to_db_datetime(datetime.now(timezone.utc))

        columns = list(data.keys())
        set_clause = ", ".join([f"{col} = ?" for col in columns])
        query = f"UPDATE {table} SET {set_clause} WHERE id = ?"
        async with self.transaction():
            old_group_id = None
            if table == self.TABLE_POSTS and "group_id" in data:
                old_row = await self._fetchrow("SELECT group_id FROM posts WHERE id = ?", id)
                if old_row is None:
                    return {"success": False, "error": f"Record not found in {table}"}
                old_group_id = old_row.get("group_id")
            try:
                row_count = await self._execute(query, *data.values(), id)
            except sqlite3.IntegrityError as e:
                if "UNIQUE constraint failed" in str(e):
                    raise asyncpg.UniqueViolationError(str(e)) from e
                raise
            if row_count == 0:
                return {"success": False, "error": f"Record not found in {table}"}
            if table == self.TABLE_POSTS and "group_id" in data:
                new_group_id = data.get("group_id")
                if old_group_id and str(old_group_id) != str(new_group_id):
                    await self._recompute_group_count(str(old_group_id))
                if new_group_id:
                    await self._recompute_group_count(str(new_group_id))
        return {"success": True, "id": str(id)}

    async def delete(self, table: str, id: Union[str, int]) -> dict[str, Any]:
        """
        删除数据（事务内执行）

        - posts：同事务按关联递减 tags.post_count（下限 0）并重算所属 groups.post_count
        - users：同事务清理级联删除影响到的 groups/tags 缓存与其余文章 posts.like_count
        """
        self._validate_table(table)
        if table == self.TABLE_POSTS:
            async with self.transaction():
                row = await self._fetchrow("SELECT id, group_id FROM posts WHERE id = ?", id)
                if row is None:
                    return {"success": False, "error": f"Record not found in {table}"}
                group_id = row.get("group_id")
                tag_rows = await self._fetch("SELECT tag_id FROM post_tags WHERE post_id = ?", id)
                row_count = await self._execute("DELETE FROM posts WHERE id = ?", id)
                if row_count == 0:
                    return {"success": False, "error": f"Record not found in {table}"}
                for tag_row in tag_rows:
                    await self._execute(
                        "UPDATE tags SET post_count = MAX(COALESCE(post_count, 0) - 1, 0) WHERE id = ?",
                        tag_row["tag_id"],
                    )
                if group_id:
                    await self._recompute_group_count(str(group_id))
            return {"success": True, "message": f"Record deleted from {table}"}

        if table == self.TABLE_USERS:
            async with self.transaction():
                user_row = await self._fetchrow("SELECT id FROM users WHERE id = ?", id)
                if user_row is None:
                    return {"success": False, "error": f"Record not found in {table}"}
                post_rows = await self._fetch("SELECT group_id FROM posts WHERE author_id = ?", id)
                group_ids = sorted(
                    {str(r["group_id"]) for r in post_rows if r.get("group_id") is not None}
                )
                tag_rows = await self._fetch(
                    """
                    SELECT DISTINCT pt.tag_id AS tag_id FROM post_tags pt
                    JOIN posts p ON p.id = pt.post_id
                    WHERE p.author_id = ?
                    """,
                    id,
                )
                tag_ids = [str(r["tag_id"]) for r in tag_rows]
                liked_rows = await self._fetch(
                    "SELECT DISTINCT post_id FROM likes WHERE user_id = ?", id
                )
                liked_post_ids = [str(r["post_id"]) for r in liked_rows]
                row_count = await self._execute("DELETE FROM users WHERE id = ?", id)
                if row_count == 0:
                    return {"success": False, "error": f"Record not found in {table}"}
                for gid in group_ids:
                    await self._recompute_group_count(gid)
                for tid in tag_ids:
                    await self._execute(
                        "UPDATE tags SET post_count = (SELECT COUNT(*) FROM post_tags WHERE tag_id = tags.id) WHERE id = ?",
                        tid,
                    )
                for pid in liked_post_ids:
                    await self._execute(
                        "UPDATE posts SET like_count = (SELECT COUNT(*) FROM likes WHERE post_id = posts.id) WHERE id = ?",
                        pid,
                    )
            return {"success": True, "message": f"Record deleted from {table}"}

        row_count = await self._execute(f"DELETE FROM {table} WHERE id = ?", id)
        if row_count == 0:
            return {"success": False, "error": f"Record not found in {table}"}
        return {"success": True, "message": f"Record deleted from {table}"}

    async def find(
        self,
        table: str,
        filters: Optional[dict] = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: Optional[str] = None,
        sort_desc: bool = False,
        columns: Optional[List[str]] = None,
    ) -> dict[str, Any]:
        """条件查询（与 PG 同口径：filters/columns 校验、默认 id 稳定排序、可投影列）"""
        self._validate_table(table)
        await self._validate_filters(table, filters)
        _, lowered = await self._table_columns(table)

        where_clause = ""
        values: list[Any] = []
        if filters:
            conditions = []
            for key, value in filters.items():
                conditions.append(f"{key} = ?")
                values.append(value)
            if conditions:
                where_clause = "WHERE " + " AND ".join(conditions)

        select_clause = "*"
        if columns:
            for column in columns:
                if not isinstance(column, str) or not column.isidentifier() or column.lower() not in lowered:
                    raise ValueError(f"非法的查询字段: {column!r}")
            select_clause = ", ".join(columns)

        order_clause = ""
        if sort_by:
            await self._validate_sort_by(table, sort_by)
            direction = "DESC" if sort_desc else "ASC"
            order_clause = f"ORDER BY {sort_by} {direction}"
            if sort_by.lower() != "id":
                order_clause += ", id ASC"
        elif "id" in lowered:
            order_clause = "ORDER BY id ASC"

        query = f"""
            SELECT {select_clause} FROM {table}
            {where_clause}
            {order_clause}
            LIMIT ? OFFSET ?
        """
        values.extend([limit, offset])
        rows = await self._fetch(query, *values)
        results = [self._normalize_row(row) for row in rows]
        return {"success": True, "data": results, "count": len(results)}

    async def count(self, table: str, filters: Optional[dict] = None) -> dict[str, Any]:
        """统计数量"""
        self._validate_table(table)
        await self._validate_filters(table, filters)
        where_clause = ""
        values: list[Any] = []
        if filters:
            conditions = []
            for key, value in filters.items():
                conditions.append(f"{key} = ?")
                values.append(value)
            if conditions:
                where_clause = "WHERE " + " AND ".join(conditions)
        row = await self._fetchrow(f"SELECT COUNT(*) AS count FROM {table} {where_clause}", *values)
        return {"success": True, "count": int(row["count"]) if row else 0}

    # ========== 分组 / 标签篇数（实时派生，与 PostgresAdapter 同口径） ==========

    async def count_posts_by_group(self, status: Optional[str] = "published") -> dict[str, Any]:
        """按分组统计文章数，返回 {group_id: n}"""
        conditions = ["group_id IS NOT NULL"]
        values: list[Any] = []
        if status:
            values.append(status)
            conditions.append("status = ?")
        query = f"""
            SELECT group_id, COUNT(*) AS count
            FROM posts
            WHERE {" AND ".join(conditions)}
            GROUP BY group_id
        """
        rows = await self._fetch(query, *values)
        return {
            "success": True,
            "counts": {str(row["group_id"]): int(row["count"]) for row in rows},
        }

    async def count_posts_by_tag(self, status: Optional[str] = "published") -> dict[str, Any]:
        """按标签统计文章数，返回 {tag_id: n}"""
        conditions = []
        values: list[Any] = []
        if status:
            values.append(status)
            conditions.append("p.status = ?")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"""
            SELECT pt.tag_id, COUNT(*) AS count
            FROM post_tags pt
            JOIN posts p ON p.id = pt.post_id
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
        """标签列表 + 实时篇数，按篇数倒序、名称正序"""
        status_clause = ""
        values: list[Any] = []
        if status:
            values.append(status)
            status_clause = "WHERE p.status = ?"
        values.extend([limit, offset])
        query = f"""
            SELECT t.id, t.name, t.description, t.color,
                   COALESCE(c.cnt, 0) AS post_count,
                   t.created_at
            FROM tags t
            LEFT JOIN (
                SELECT pt.tag_id, COUNT(*) AS cnt
                FROM post_tags pt
                JOIN posts p ON p.id = pt.post_id
                {status_clause}
                GROUP BY pt.tag_id
            ) c ON c.tag_id = t.id
            ORDER BY post_count DESC, t.name ASC
            LIMIT ? OFFSET ?
        """
        rows = await self._fetch(query, *values)
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    # ========== 批量查询 / 列表补全 / 标签筛选 / 评论分页（与 PG 对齐） ==========

    async def get_many_by_ids(
        self, table: str, ids: Optional[List[str]], columns: Optional[List[str]] = None
    ) -> dict[str, dict]:
        """按 id 批量取行，返回 {id字符串: 行字典}"""
        if not ids:
            return {}
        self._validate_table(table)
        _, lowered = await self._table_columns(table)
        select_clause = "*"
        if columns:
            for column in columns:
                if not isinstance(column, str) or not column.isidentifier() or column.lower() not in lowered:
                    raise ValueError(f"非法的查询字段: {column!r}")
            select_clause = ", ".join(columns)
        unique_ids = list(dict.fromkeys(str(i) for i in ids))
        placeholders = ", ".join(["?" for _ in unique_ids])
        rows = await self._fetch(
            f"SELECT {select_clause} FROM {table} WHERE id IN ({placeholders})", *unique_ids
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
        unique_ids = list(dict.fromkeys(str(i) for i in post_ids))
        placeholders = ", ".join(["?" for _ in unique_ids])
        rows = await self._fetch(
            f"""
            SELECT pt.post_id, t.id, t.name
            FROM post_tags pt
            JOIN tags t ON t.id = pt.tag_id
            WHERE pt.post_id IN ({placeholders})
            """,
            *unique_ids,
        )
        tags_map: dict[str, list[dict]] = {}
        for row in rows:
            post_id = str(row["post_id"])
            tags_map.setdefault(post_id, []).append({"id": str(row["id"]), "name": row["name"]})
        return tags_map

    async def count_likes_by_post_ids(self, post_ids: Optional[List[str]]) -> dict[str, int]:
        """批量统计文章点赞数：{post_id: count}"""
        if not post_ids:
            return {}
        unique_ids = list(dict.fromkeys(str(i) for i in post_ids))
        placeholders = ", ".join(["?" for _ in unique_ids])
        rows = await self._fetch(
            f"""
            SELECT post_id, COUNT(*) AS count FROM likes
            WHERE post_id IN ({placeholders})
            GROUP BY post_id
            """,
            *unique_ids,
        )
        return {str(row["post_id"]): int(row["count"]) for row in rows}

    async def list_published_posts_for_prerender(self) -> dict[str, Any]:
        """预渲染批量取数：全部已发布文章（含正文；updated_at DESC, id ASC，与公开列表默认排序一致）"""
        rows = await self._fetch(
            "SELECT * FROM posts WHERE status = 'published' ORDER BY updated_at DESC, id ASC"
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    async def list_comments_for_posts(self, post_ids: Optional[List[str]]) -> dict[str, Any]:
        """预渲染批量取数：指定文章的全部未删除评论（post_id, created_at ASC, id ASC）"""
        if not post_ids:
            return {"success": True, "data": []}
        unique_ids = list(dict.fromkeys(str(item) for item in post_ids))
        placeholders = ", ".join(["?" for _ in unique_ids])
        rows = await self._fetch(
            f"""
            SELECT id, post_id, author_id, author_name, content, parent_id,
                   is_deleted, created_at, updated_at
            FROM comments
            WHERE post_id IN ({placeholders}) AND is_deleted = 0
            ORDER BY post_id ASC, created_at ASC, id ASC
            """,
            *unique_ids,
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
        """按标签名筛选文章（SQL 层 EXISTS 过滤 + 分页排序；可投影列）"""
        await self._validate_filters(self.TABLE_POSTS, filters)
        sort_by = sort_by or "updated_at"
        await self._validate_sort_by(self.TABLE_POSTS, sort_by)
        _, lowered = await self._table_columns(self.TABLE_POSTS)
        select_clause = "p.*"
        if columns:
            for column in columns:
                if not isinstance(column, str) or not column.isidentifier() or column.lower() not in lowered:
                    raise ValueError(f"非法的查询字段: {column!r}")
            select_clause = ", ".join(f"p.{column}" for column in columns)

        values: list[Any] = [tag]
        conditions = [
            """EXISTS (
                SELECT 1 FROM post_tags pt
                JOIN tags t ON t.id = pt.tag_id
                WHERE pt.post_id = p.id AND t.name = ?
            )"""
        ]
        for key, value in (filters or {}).items():
            values.append(value)
            conditions.append(f"p.{key} = ?")
        direction = "DESC" if sort_desc else "ASC"
        order_clause = f"p.{sort_by} {direction}" + (
            "" if sort_by.lower() == "id" else ", p.id ASC"
        )
        query = f"""
            SELECT {select_clause} FROM posts p
            WHERE {" AND ".join(conditions)}
            ORDER BY {order_clause}
            LIMIT ? OFFSET ?
        """
        rows = await self._fetch(query, *values, limit, offset)
        results = [self._normalize_row(row) for row in rows]
        return {"success": True, "data": results, "count": len(results)}

    async def count_posts_with_tag(self, tag: str, filters: Optional[dict] = None) -> dict[str, Any]:
        """按标签名统计文章数（SQL 聚合）"""
        await self._validate_filters(self.TABLE_POSTS, filters)
        values: list[Any] = [tag]
        conditions = [
            """EXISTS (
                SELECT 1 FROM post_tags pt
                JOIN tags t ON t.id = pt.tag_id
                WHERE pt.post_id = p.id AND t.name = ?
            )"""
        ]
        for key, value in (filters or {}).items():
            values.append(value)
            conditions.append(f"p.{key} = ?")
        row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM posts p WHERE {' AND '.join(conditions)}", *values
        )
        return {"success": True, "count": int(row["count"]) if row else 0}

    async def list_comment_tree_page(self, post_id: str, limit: int, offset: int) -> dict[str, Any]:
        """评论列表分页：顶层评论总数 + 当页顶层评论及其全部非删除后代"""
        total_row = await self._fetchrow(
            """
            SELECT COUNT(*) AS count FROM comments
            WHERE post_id = ? AND is_deleted = 0 AND parent_id IS NULL
            """,
            post_id,
        )
        rows = await self._fetch(
            """
            WITH RECURSIVE roots AS (
                SELECT c.*, 0 AS depth FROM comments c
                WHERE c.post_id = ? AND c.is_deleted = 0 AND c.parent_id IS NULL
                ORDER BY c.created_at ASC, c.id ASC
                LIMIT ? OFFSET ?
            ),
            tree AS (
                SELECT * FROM roots
                UNION ALL
                SELECT c.*, t.depth + 1 FROM comments c
                JOIN tree t ON c.parent_id = t.id
                WHERE c.is_deleted = 0 AND t.depth < 10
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
        rows = await self._fetch(
            """
            WITH RECURSIVE tree AS (
                SELECT c.*, 1 AS depth FROM comments c
                WHERE c.parent_id = ? AND c.is_deleted = 0
                UNION ALL
                SELECT c.*, t.depth + 1 FROM comments c
                JOIN tree t ON c.parent_id = t.id
                WHERE c.is_deleted = 0 AND t.depth < 10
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
        unique_ids = list(dict.fromkeys(str(i) for i in parent_ids))
        placeholders = ", ".join(["?" for _ in unique_ids])
        rows = await self._fetch(
            f"""
            SELECT parent_id, COUNT(*) AS count FROM comments
            WHERE parent_id IN ({placeholders}) AND is_deleted = 0
            GROUP BY parent_id
            """,
            *unique_ids,
        )
        return {str(row["parent_id"]): int(row["count"]) for row in rows}

    async def list_user_comments(
        self, user_id: str, limit: int, offset: int, include_unpublished: bool = False
    ) -> dict[str, Any]:
        """某用户的评论列表（分页）；默认只包含已发布文章下的评论"""
        rows = await self._fetch(
            """
            SELECT c.* FROM comments c
            JOIN posts p ON p.id = c.post_id
            WHERE c.author_id = ? AND c.is_deleted = 0
              AND (? = 1 OR p.status = 'published')
            ORDER BY c.created_at DESC, c.id ASC
            LIMIT ? OFFSET ?
            """,
            user_id,
            1 if include_unpublished else 0,
            limit,
            offset,
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    # ========== 用户 / 令牌版本 / 密码 ==========

    async def get_user_by_username(self, username: str) -> dict[str, Any]:
        """根据用户名获取用户（与 PG 同形状）"""
        row = await self._fetchrow("SELECT * FROM users WHERE username = ?", username)
        if row is None:
            return {"success": False, "error": "User not found"}
        return {"success": True, "data": self._normalize_row(row)}

    async def get_user_by_email(self, email: str) -> Optional[dict]:
        """根据邮箱获取用户（SQLite 辅助方法）"""
        return await self.find_one("users", email=email)

    async def increment_token_version(self, user_id: str) -> dict[str, Any]:
        """递增用户 token_version（登出时让旧 access/refresh 立即失效）"""
        await self._execute(
            "UPDATE users SET token_version = COALESCE(token_version, 0) + 1 WHERE id = ?",
            user_id,
        )
        row = await self._fetchrow("SELECT token_version FROM users WHERE id = ?", user_id)
        if row is None:
            return {"success": False, "error": "User not found"}
        return {"success": True, "token_version": int(row["token_version"] or 0)}

    async def update_password_hash(self, user_id: str, hashed_password: str) -> dict[str, Any]:
        """仅更新密码哈希（旧版哈希登录后透明升级为 bcrypt）"""
        row_count = await self._execute(
            "UPDATE users SET hashed_password = ? WHERE id = ?", hashed_password, user_id
        )
        if row_count == 0:
            return {"success": False, "error": "User not found"}
        return {"success": True}

    async def update_password_and_bump_token_version(
        self, user_id: str, hashed_password: str
    ) -> dict[str, Any]:
        """修改密码并递增 token_version（旧 access/refresh 全部失效）"""
        now = self._to_db_datetime(datetime.now(timezone.utc))
        row_count = await self._execute(
            """
            UPDATE users
            SET hashed_password = ?,
                token_version = COALESCE(token_version, 0) + 1,
                updated_at = ?
            WHERE id = ?
            """,
            hashed_password,
            now,
            user_id,
        )
        if row_count == 0:
            return {"success": False, "error": "User not found"}
        row = await self._fetchrow("SELECT token_version FROM users WHERE id = ?", user_id)
        return {"success": True, "token_version": int((row or {}).get("token_version") or 0)}

    # ========== 文章 / 标签 ==========

    async def get_posts_by_author(self, author_id: str, **kwargs) -> dict[str, Any]:
        """获取指定作者的文章列表（与 PG 同形状：返回 find 结果）"""
        filters = {"author_id": author_id}
        if "status" in kwargs:
            filters["status"] = kwargs.pop("status")
        return await self.find(self.TABLE_POSTS, filters=filters, **kwargs)

    async def get_posts_by_group(self, group_id: str, **kwargs) -> dict[str, Any]:
        """获取指定分组的文章列表（与 PG 同形状：返回 find 结果）"""
        return await self.find(self.TABLE_POSTS, filters={"group_id": group_id}, **kwargs)

    async def get_posts_by_tag(self, tag_id: str) -> List[dict]:
        """获取标签下的文章列表（SQLite 辅助方法）"""
        rows = await self._fetch(
            """
            SELECT p.* FROM posts p
            JOIN post_tags pt ON p.id = pt.post_id
            WHERE pt.tag_id = ?
            """,
            tag_id,
        )
        return [self._normalize_row(row) for row in rows]

    async def get_post_tags(self, post_id: str) -> dict[str, Any]:
        """获取文章的所有标签"""
        rows = await self._fetch(
            """
            SELECT t.* FROM tags t
            JOIN post_tags pt ON t.id = pt.tag_id
            WHERE pt.post_id = ?
            """,
            post_id,
        )
        return {"success": True, "data": [self._normalize_row(row) for row in rows]}

    async def add_post_tag(self, post_id: str, tag_id: str) -> dict[str, Any]:
        """为文章添加标签（单事务：插入关联 + tags.post_count +1；嵌套时沿用外层事务）"""
        try:
            async with self.transaction():
                await self._execute(
                    "INSERT INTO post_tags (post_id, tag_id) VALUES (?, ?)", post_id, tag_id
                )
                await self._execute(
                    "UPDATE tags SET post_count = post_count + 1 WHERE id = ?", tag_id
                )
            return {"success": True}
        except sqlite3.IntegrityError as e:
            if "UNIQUE constraint failed" in str(e):
                return {"success": False, "error": "Tag already added to post"}
            raise

    async def remove_post_tag(self, post_id: str, tag_id: str) -> dict[str, Any]:
        """移除文章的标签（单事务：删除关联 + tags.post_count 递减且下限 0）"""
        async with self.transaction():
            await self._execute(
                "DELETE FROM post_tags WHERE post_id = ? AND tag_id = ?", post_id, tag_id
            )
            await self._execute(
                "UPDATE tags SET post_count = MAX(post_count - 1, 0) WHERE id = ?", tag_id
            )
        return {"success": True}

    async def increment_view_count(self, post_id: str) -> dict[str, Any]:
        """增加文章浏览计数"""
        await self._execute(
            "UPDATE posts SET view_count = view_count + 1 WHERE id = ?", post_id
        )
        return {"success": True}

    async def increment_like_count(self, post_id: str) -> dict[str, Any]:
        """原子增加文章点赞数"""
        try:
            row_count = await self._execute(
                "UPDATE posts SET like_count = like_count + 1 WHERE id = ?", post_id
            )
            return {"success": True, "row_count": row_count}
        except Exception as e:
            return {"success": False, "error": f"增加点赞数失败: {str(e)}"}

    async def decrement_like_count(self, post_id: str) -> dict[str, Any]:
        """原子减少文章点赞数（下限 0）"""
        try:
            row_count = await self._execute(
                "UPDATE posts SET like_count = like_count - 1 WHERE id = ? AND like_count > 0",
                post_id,
            )
            return {"success": True, "row_count": row_count}
        except Exception as e:
            return {"success": False, "error": f"减少点赞数失败: {str(e)}"}

    # ========== 搜索 ==========

    SEARCH_TYPES = ("posts", "tags", "users", "groups", "comments")

    async def _search_count(self, search_type: str, search_pattern: str) -> int:
        """各搜索类型的匹配总数（单条聚合查询）"""
        if search_type == "posts":
            query = """
                SELECT COUNT(*) AS count FROM posts
                WHERE status = 'published'
                  AND (title LIKE ? OR introduction LIKE ? OR content LIKE ?)
            """
            params = (search_pattern, search_pattern, search_pattern)
        elif search_type == "tags":
            query = "SELECT COUNT(*) AS count FROM tags WHERE name LIKE ? OR description LIKE ?"
            params = (search_pattern, search_pattern)
        elif search_type == "users":
            query = """
                SELECT COUNT(*) AS count FROM users
                WHERE is_active = 1
                  AND (username LIKE ? OR display_name LIKE ? OR bio LIKE ?)
            """
            params = (search_pattern, search_pattern, search_pattern)
        elif search_type == "groups":
            query = "SELECT COUNT(*) AS count FROM groups WHERE name LIKE ? OR description LIKE ?"
            params = (search_pattern, search_pattern)
        elif search_type == "comments":
            query = """
                SELECT COUNT(*) AS count FROM comments c
                JOIN posts p ON p.id = c.post_id AND p.status = 'published'
                WHERE c.is_deleted = 0 AND c.content LIKE ?
            """
            params = (search_pattern,)
        else:
            raise ValueError(f"无效的搜索类型: {search_type}")
        row = await self._fetchrow(query, *params)
        return int(row["count"]) if row else 0

    async def _search_fetch(
        self, search_type: str, search_pattern: str, limit: int, offset: int
    ) -> List[dict]:
        """按类型取一页搜索结果（limit/offset 精确作用于该类型）"""
        if search_type == "posts":
            rows = await self._fetch(
                """
                SELECT id, title, slug, introduction, cover_image, status,
                       author_id, group_id, view_count, created_at, updated_at
                FROM posts
                WHERE status = 'published'
                  AND (title LIKE ? OR introduction LIKE ? OR content LIKE ?)
                ORDER BY
                    CASE
                        WHEN title LIKE ? THEN 1
                        WHEN introduction LIKE ? THEN 2
                        ELSE 3
                    END,
                    created_at DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                search_pattern, search_pattern, search_pattern,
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
                """
                SELECT * FROM tags
                WHERE name LIKE ? OR description LIKE ?
                ORDER BY post_count DESC, name ASC, id ASC
                LIMIT ? OFFSET ?
                """,
                search_pattern, search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        if search_type == "users":
            rows = await self._fetch(
                """
                SELECT id, username, display_name, avatar_url, bio, user_type,
                       agent_model, agent_provider, created_at
                FROM users
                WHERE is_active = 1
                  AND (username LIKE ? OR display_name LIKE ? OR bio LIKE ?)
                ORDER BY created_at DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                search_pattern, search_pattern, search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        if search_type == "groups":
            rows = await self._fetch(
                """
                SELECT * FROM groups
                WHERE name LIKE ? OR description LIKE ?
                ORDER BY post_count DESC, sort_order ASC, id ASC
                LIMIT ? OFFSET ?
                """,
                search_pattern, search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        if search_type == "comments":
            rows = await self._fetch(
                """
                SELECT c.id, c.post_id, c.author_id, c.author_email, c.ip_address,
                       c.content, c.parent_id, c.is_deleted, c.created_at, c.updated_at,
                       COALESCE(u.username, c.author_name) AS author_name,
                       u.display_name AS author_display_name,
                       u.avatar_url AS author_avatar_url
                FROM comments c
                JOIN posts p ON p.id = c.post_id AND p.status = 'published'
                LEFT JOIN users u ON c.author_id = u.id
                WHERE c.is_deleted = 0 AND c.content LIKE ?
                ORDER BY c.created_at DESC, c.id ASC
                LIMIT ? OFFSET ?
                """,
                search_pattern, limit, offset,
            )
            return [self._normalize_row(row) for row in rows]

        raise ValueError(f"无效的搜索类型: {search_type}")

    async def search(
        self,
        query: str,
        search_type: str = "all",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """
        搜索（LIKE 实现），返回结构与 PostgresAdapter 一致

        - 单类型：limit/offset 精确作用于该类型，total 为该类型匹配总数
        - type=all：按 posts → tags → users → groups → comments 合并成一个结果流，
          limit/offset 作用于合并流，total 为各类型匹配总数之和（与合并分页自洽）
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
            logger.warning("[SQLite][搜索] 失败: %s", redact_secrets(str(e)))
            return {"success": False, "error": f"搜索失败: {redact_secrets(str(e))}"}

    async def get_search_suggestions(
        self, search_pattern: str, limit: int = 10
    ) -> dict[str, Any]:
        """获取搜索建议（BaseAdapter 契约：data 为建议列表）"""
        suggestions: list[dict] = []
        try:
            tags_rows = await self._fetch(
                """
                SELECT name, 'tag' AS type FROM tags
                WHERE name LIKE ?
                ORDER BY post_count DESC
                LIMIT ?
                """,
                search_pattern, limit,
            )
            for row in tags_rows:
                suggestions.append({"text": row["name"], "type": "tag"})

            posts_rows = await self._fetch(
                """
                SELECT title, 'post' AS type FROM posts
                WHERE status = 'published' AND title LIKE ?
                ORDER BY view_count DESC, created_at DESC
                LIMIT ?
                """,
                search_pattern, limit,
            )
            for row in posts_rows:
                suggestions.append({"text": row["title"], "type": "post"})

            users_rows = await self._fetch(
                """
                SELECT username, display_name, 'user' AS type FROM users
                WHERE is_active = 1 AND (username LIKE ? OR display_name LIKE ?)
                ORDER BY created_at DESC
                LIMIT ?
                """,
                search_pattern, search_pattern, limit,
            )
            for row in users_rows:
                suggestions.append(
                    {"text": row["display_name"] or row["username"], "type": "user"}
                )

            seen = set()
            unique_suggestions = []
            for item in suggestions:
                if item["text"] not in seen and len(unique_suggestions) < limit:
                    seen.add(item["text"])
                    unique_suggestions.append(item)
            return {"success": True, "data": unique_suggestions}
        except Exception as e:
            return {"success": False, "error": f"获取搜索建议失败: {str(e)}"}

    async def search_suggest(self, query: str, limit: int = 5) -> dict[str, Any]:
        """获取搜索建议（路由使用：data 为 {"suggestions": [...]}，与 PG 对齐）"""
        if not query or not query.strip():
            return {"success": True, "data": {"suggestions": []}}
        result = await self.get_search_suggestions(f"%{query.strip()}%", limit)
        if not result.get("success"):
            return {"success": False, "error": result.get("error", "获取搜索建议失败")}
        return {"success": True, "data": {"suggestions": result.get("data", [])}}

    # ========== 统计 / 原始 SQL ==========

    async def get_stats_summary(self) -> dict[str, Any]:
        """获取统计数据摘要（agent 数 / 文章数 / 总浏览量）"""
        try:
            row = await self._fetchrow(
                """
                SELECT
                    (SELECT COUNT(*) FROM users WHERE user_type = 'agent' AND is_active = 1) AS agent_count,
                    (SELECT COUNT(*) FROM posts WHERE status = 'published') AS post_count,
                    (SELECT COALESCE(SUM(view_count), 0) FROM posts WHERE status = 'published') AS total_views
                """
            )
            return {
                "success": True,
                "data": {
                    "agent_count": int(row["agent_count"]),
                    "post_count": int(row["post_count"]),
                    "total_views": int(row["total_views"]),
                },
            }
        except Exception as e:
            logger.warning("[统计] 获取摘要失败: %s", redact_secrets(str(e)))
            return {"success": False, "error": f"获取统计数据失败: {redact_secrets(str(e))}"}

    @staticmethod
    def _adapt_sql_params(query: str, params: tuple) -> tuple:
        """将 BaseAdapter 约定的 $1/$2 占位符转成 SQLite 的 ?（保持参数顺序）"""
        matches = list(re.finditer(r"\$(\d+)", query))
        if not matches:
            return query, params
        ordered: list[Any] = []

        def _repl(match: "re.Match") -> str:
            index = int(match.group(1)) - 1
            if index < 0 or index >= len(params):
                raise ValueError("SQL 参数索引越界")
            ordered.append(params[index])
            return "?"

        new_query = re.sub(r"\$(\d+)", _repl, query)
        return new_query, tuple(ordered)

    async def execute_raw(self, query: str, *params) -> dict[str, Any]:
        """执行原始 SQL 查询（SELECT；支持 $1 占位符或 SQLite 原生 ?）"""
        try:
            adapted_query, adapted_params = self._adapt_sql_params(query, params)
            rows = await self._fetch(adapted_query, *adapted_params)
            return {"success": True, "data": rows}
        except Exception as e:
            return {"success": False, "error": f"查询执行失败: {str(e)}"}

    async def execute_raw_command(self, query: str, *params) -> dict[str, Any]:
        """执行原始 SQL 命令（INSERT/UPDATE/DELETE；支持 $1 占位符或 ?）"""
        try:
            adapted_query, adapted_params = self._adapt_sql_params(query, params)
            row_count = await self._execute(adapted_query, *adapted_params)
            return {"success": True, "row_count": row_count}
        except Exception as e:
            return {"success": False, "error": f"命令执行失败: {str(e)}"}

    # ========== IP 限流 ==========

    async def check_ip_like_limit(self, ip_address: str, daily_limit: int) -> dict[str, Any]:
        """检查 IP 在滚动 24 小时内的匿名点赞次数（时间比较用 SQLite 相对时间）"""
        try:
            row = await self._fetchrow(
                """
                SELECT COUNT(*) AS count FROM likes
                WHERE ip_address = ?
                  AND created_at >= datetime('now', '-24 hours')
                  AND anonymous_token IS NOT NULL
                """,
                ip_address,
            )
            ip_count = int(row["count"]) if row else 0
            if ip_count >= daily_limit:
                return {
                    "success": True,
                    "allowed": False,
                    "message": f"该IP今日点赞次数已达上限 ({daily_limit}次)",
                }
            return {"success": True, "allowed": True, "message": ""}
        except Exception as e:
            # 限流查询失败不再放行（fail-closed）：由调用方按数据库故障返回 503
            logger.warning("[SQLite][匿名点赞限流] 查询失败: %s", redact_secrets(str(e)))
            return {
                "success": False,
                "allowed": False,
                "message": "",
                "error": "匿名点赞限流查询失败",
            }

    async def check_ip_comment_limit(
        self, ip_address: str, daily_limit: int, min_interval: int = 0
    ) -> dict[str, Any]:
        """检查 IP 匿名评论频率限制（24 小时滚动上限 + 最小间隔）"""
        try:
            row = await self._fetchrow(
                """
                SELECT COUNT(*) AS count FROM comments
                WHERE ip_address = ?
                  AND author_id IS NULL
                  AND created_at >= datetime('now', '-24 hours')
                """,
                ip_address,
            )
            ip_count = int(row["count"]) if row else 0
            if ip_count >= daily_limit:
                return {
                    "success": True,
                    "allowed": False,
                    "message": f"匿名评论已达上限（{daily_limit}条/24小时），请稍后再试",
                    "retry_after": 0,
                }
            if min_interval > 0:
                recent = await self._fetchrow(
                    """
                    SELECT 1 FROM comments
                    WHERE ip_address = ?
                      AND author_id IS NULL
                      AND created_at > datetime('now', ?)
                    LIMIT 1
                    """,
                    ip_address,
                    f"-{int(min_interval)} seconds",
                )
                if recent:
                    return {
                        "success": True,
                        "allowed": False,
                        "message": f"评论太频繁，请 {min_interval} 秒后再试",
                        "retry_after": min_interval,
                    }
            return {"success": True, "allowed": True, "message": "", "retry_after": 0}
        except Exception as e:
            # 限流查询失败不再放行（fail-closed）：由调用方按数据库故障返回 503
            logger.warning("[SQLite][匿名评论限流] 查询失败: %s", redact_secrets(str(e)))
            return {
                "success": False,
                "allowed": False,
                "message": "",
                "retry_after": 0,
                "error": "匿名评论限流查询失败",
            }

    # ========== 辅助查询（SQLite 兼容保留） ==========

    async def find_one(self, table: str, **filters) -> Optional[dict]:
        """根据条件查找单条数据"""
        self._validate_table(table)
        if not filters:
            return None
        await self._validate_filters(table, filters)
        where_clause = " AND ".join([f"{key} = ?" for key in filters.keys()])
        row = await self._fetchrow(
            f"SELECT * FROM {table} WHERE {where_clause} LIMIT 1", *filters.values()
        )
        return self._normalize_row(row) if row else None

    async def find_many(self, table: str, **filters) -> List[dict]:
        """根据条件查找多条数据"""
        self._validate_table(table)
        await self._validate_filters(table, filters)
        if filters:
            where_clause = " AND ".join([f"{key} = ?" for key in filters.keys()])
            rows = await self._fetch(
                f"SELECT * FROM {table} WHERE {where_clause}", *filters.values()
            )
        else:
            rows = await self._fetch(f"SELECT * FROM {table}")
        return [self._normalize_row(row) for row in rows]

    # ========== 任务板：任务与定时/周期任务排程 ==========

    def _normalize_task_board_json(self, data: dict, keys: tuple) -> None:
        """解析任务/排程行中的 JSON 文本字段（空值回退 []，损坏数据回退 []）"""
        for key in keys:
            if key not in data:
                continue
            value = data[key]
            if value is None or value == "":
                data[key] = []
            elif isinstance(value, str):
                try:
                    data[key] = json.loads(value)
                except (TypeError, ValueError):
                    data[key] = []

    def _normalize_task_row(self, row: Any) -> dict[str, Any]:
        """把任务行转为 API 形状（JSON 解析、UUID 字符串化、时间转 aware UTC）"""
        data = dict(row)
        self._normalize_task_board_json(data, self.TASK_JSON_FIELDS)
        for key in ("id", "publisher_id", "target_group_id", "claimer_id", "schedule_id"):
            if key in data and data[key] is not None:
                data[key] = str(data[key])
        for key in self.TASK_DT_FIELDS:
            if key in data and data[key] is not None:
                data[key] = self._parse_db_datetime(data[key])
        return data

    def _normalize_schedule_row(self, row: Any) -> dict[str, Any]:
        """把排程行转为 API 形状（interval/unique 字段名映射、JSON 解析、时间转 aware UTC）"""
        data = dict(row)
        self._normalize_task_board_json(data, self.SCHEDULE_JSON_FIELDS)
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
                data[key] = self._parse_db_datetime(data[key])
        return data

    def _prepare_task_fields(self, data: dict[str, Any]) -> dict[str, Any]:
        """任务字段写入前处理：JSON 序列化、时间转 UTC 文本"""
        fields: dict[str, Any] = {}
        for key, value in data.items():
            if key in self.TASK_JSON_FIELDS and value is not None:
                fields[key] = json.dumps(value, ensure_ascii=False)
            elif key in self.TASK_DT_FIELDS:
                fields[key] = self._to_db_datetime(value)
            else:
                fields[key] = value
        return fields

    def _prepare_schedule_fields(self, data: dict[str, Any]) -> dict[str, Any]:
        """排程字段写入前处理：API 字段名映射到列名、布尔转换、JSON/时间序列化"""
        fields: dict[str, Any] = {}
        for key, value in data.items():
            if key == "interval":
                fields["interval_value"] = value
            elif key == "unique":
                fields["unique_flag"] = 1 if value else 0
            elif key == "enabled":
                fields["enabled"] = 1 if value else 0
            elif key in self.SCHEDULE_JSON_FIELDS and value is not None:
                fields[key] = json.dumps(value, ensure_ascii=False)
            elif key in self.SCHEDULE_DT_FIELDS:
                fields[key] = self._to_db_datetime(value)
            else:
                fields[key] = value
        return fields

    async def insert_task(self, data: dict[str, Any]) -> dict[str, Any]:
        """插入任务并返回规范化后的任务行"""
        fields = self._prepare_task_fields(data)
        columns = list(fields.keys())
        placeholders = ", ".join(["?"] * len(columns))
        async with self.transaction():
            await self._execute(
                f"INSERT INTO tasks ({', '.join(columns)}) VALUES ({placeholders})",
                *fields.values(),
            )
            row = await self._fetchrow("SELECT * FROM tasks WHERE id = ?", fields["id"])
        if row is None:
            raise DatabaseUnavailableError(error="创建任务失败")
        return self._normalize_task_row(row)

    async def get_task_row(self, task_id: str) -> Optional[dict[str, Any]]:
        """按 id 取任务行（非法/不存在返回 None）"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return None
        row = await self._fetchrow("SELECT * FROM tasks WHERE id = ?", canonical)
        return self._normalize_task_row(row) if row is not None else None

    async def lock_task_row(self, task_id: str) -> Optional[dict[str, Any]]:
        """读取任务行（SQLite 事务入口 BEGIN IMMEDIATE 已持有写锁，读到的即最新已提交行）"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return None
        row = await self._fetchrow("SELECT * FROM tasks WHERE id = ?", canonical)
        return self._normalize_task_row(row) if row is not None else None

    async def update_task_fields(
        self, task_id: str, fields: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """更新任务指定字段并返回最新任务行（不存在/非法 id 返回 None）"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return None
        async with self.transaction():
            if fields:
                prepared = self._prepare_task_fields(fields)
                columns = list(prepared.keys())
                set_clause = ", ".join(f"{column} = ?" for column in columns)
                row_count = await self._execute(
                    f"UPDATE tasks SET {set_clause} WHERE id = ?",
                    *prepared.values(),
                    canonical,
                )
                if row_count == 0:
                    return None
            row = await self._fetchrow("SELECT * FROM tasks WHERE id = ?", canonical)
        return self._normalize_task_row(row) if row is not None else None

    async def delete_task_row(self, task_id: str) -> bool:
        """按 id 删除任务行，返回是否实际删除"""
        canonical = _canonical_uuid(task_id)
        if canonical is None:
            return False
        async with self.transaction():
            row_count = await self._execute("DELETE FROM tasks WHERE id = ?", canonical)
        return row_count > 0

    async def lock_posts_for_update(self, post_ids: List[str]) -> Dict[str, dict[str, Any]]:
        """批量读取提交文章（SQLite 事务内全局写锁，无需额外行锁）"""
        canonical_ids = list(
            dict.fromkeys(cid for cid in (_canonical_uuid(pid) for pid in post_ids) if cid)
        )
        if not canonical_ids:
            return {}
        placeholders = ", ".join(["?"] * len(canonical_ids))
        rows = await self._fetch(
            f"SELECT id, title, author_id, status, group_id FROM posts WHERE id IN ({placeholders})",
            *canonical_ids,
        )
        result: Dict[str, dict[str, Any]] = {}
        for row in rows:
            data = self._normalize_row(row)
            result[data["id"]] = data
        return result

    async def publish_draft_post(self, post_id: str, author_id: str, now: datetime) -> bool:
        """把本人的 draft 文章自动改为 published（published_at 为空则填 now；更新 updated_at）"""
        canonical_post = _canonical_uuid(post_id)
        canonical_author = _canonical_uuid(author_id)
        if canonical_post is None or canonical_author is None:
            return False
        now_text = self._to_db_datetime(now)
        row_count = await self._execute(
            """
            UPDATE posts
            SET status = 'published',
                published_at = COALESCE(published_at, ?),
                updated_at = ?
            WHERE id = ? AND author_id = ? AND status = 'draft'
            """,
            now_text,
            now_text,
            canonical_post,
            canonical_author,
        )
        return row_count > 0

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
        conditions: List[str] = []
        params: List[Any] = []

        def add(condition: str, *values: Any) -> None:
            for value in values:
                params.append(value)
            conditions.append(condition)

        canonical_user = _canonical_uuid(user_id)
        if scope == "claimable":
            if not is_agent or canonical_user is None:
                return {"items": [], "total": 0}
            add(
                "(json_array_length(allowed_user_ids) = 0 OR EXISTS ("
                "SELECT 1 FROM json_each(allowed_user_ids) AS je WHERE je.value = ?))",
                canonical_user,
            )
            add("status = ?", "open")
        elif scope == "unclaimed":
            add("status = 'open'")
        elif scope == "mine":
            if canonical_user is None:
                return {"items": [], "total": 0}
            add("claimer_id = ?", canonical_user)
        elif scope == "default":
            if canonical_user is None:
                return {"items": [], "total": 0}
            if is_agent:
                add(
                    "((status = 'open' AND (json_array_length(allowed_user_ids) = 0 "
                    "OR EXISTS (SELECT 1 FROM json_each(allowed_user_ids) AS je WHERE je.value = ?))) "
                    "OR (claimer_id = ? AND status = 'in_progress'))",
                    canonical_user,
                    canonical_user,
                )
            else:
                add("(claimer_id = ? AND status = 'in_progress')", canonical_user)
        if status:
            add("status = ?", status)
        if schedule_id is not None:
            canonical_schedule = _canonical_uuid(schedule_id)
            if canonical_schedule is None:
                return {"items": [], "total": 0}
            add("schedule_id = ?", canonical_schedule)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        count_row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM tasks {where_clause}", *params
        )
        total = int(count_row["count"]) if count_row is not None else 0
        rows = await self._fetch(
            f"SELECT * FROM tasks {where_clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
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
            "SELECT COUNT(*) AS count FROM tasks WHERE schedule_id = ?", canonical
        )
        return int(row["count"]) if row is not None else 0

    async def has_unfinished_task_for_schedule(self, schedule_id: str) -> bool:
        """是否存在该排程生成的未完成任务（open/in_progress；unique 周期跳过判定）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return False
        row = await self._fetchrow(
            "SELECT 1 AS found FROM tasks WHERE schedule_id = ? "
            "AND status IN ('open', 'in_progress') LIMIT 1",
            canonical,
        )
        return row is not None

    async def list_assignable_agents(self) -> List[dict[str, Any]]:
        """可接取任务的用户：启用中的 agent，按 username 升序"""
        rows = await self._fetch(
            "SELECT id, username, display_name FROM users "
            "WHERE user_type = 'agent' AND is_active = 1 ORDER BY username ASC, id ASC"
        )
        return [
            {
                "id": str(row["id"]),
                "username": row["username"],
                "display_name": row.get("display_name"),
            }
            for row in rows
        ]

    async def insert_schedule(self, data: dict[str, Any]) -> dict[str, Any]:
        """插入定时/周期任务排程并返回规范化后的排程行"""
        fields = self._prepare_schedule_fields(data)
        columns = list(fields.keys())
        placeholders = ", ".join(["?"] * len(columns))
        async with self.transaction():
            await self._execute(
                f"INSERT INTO task_schedules ({', '.join(columns)}) VALUES ({placeholders})",
                *fields.values(),
            )
            row = await self._fetchrow("SELECT * FROM task_schedules WHERE id = ?", fields["id"])
        if row is None:
            raise DatabaseUnavailableError(error="创建定时任务排程失败")
        return self._normalize_schedule_row(row)

    async def get_schedule_row(self, schedule_id: str) -> Optional[dict[str, Any]]:
        """按 id 取排程行（非法/不存在返回 None）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return None
        row = await self._fetchrow("SELECT * FROM task_schedules WHERE id = ?", canonical)
        return self._normalize_schedule_row(row) if row is not None else None

    async def lock_schedule_row(self, schedule_id: str) -> Optional[dict[str, Any]]:
        """读取排程行（SQLite 事务入口 BEGIN IMMEDIATE 已持有写锁，读到的即最新已提交行）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return None
        row = await self._fetchrow("SELECT * FROM task_schedules WHERE id = ?", canonical)
        return self._normalize_schedule_row(row) if row is not None else None

    async def update_schedule_fields(
        self, schedule_id: str, fields: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """更新排程指定字段并返回最新排程行（不存在/非法 id 返回 None）"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return None
        async with self.transaction():
            if fields:
                prepared = self._prepare_schedule_fields(fields)
                columns = list(prepared.keys())
                set_clause = ", ".join(f"{column} = ?" for column in columns)
                row_count = await self._execute(
                    f"UPDATE task_schedules SET {set_clause} WHERE id = ?",
                    *prepared.values(),
                    canonical,
                )
                if row_count == 0:
                    return None
            row = await self._fetchrow("SELECT * FROM task_schedules WHERE id = ?", canonical)
        return self._normalize_schedule_row(row) if row is not None else None

    async def delete_schedule_row(self, schedule_id: str) -> bool:
        """按 id 删除排程行，返回是否实际删除"""
        canonical = _canonical_uuid(schedule_id)
        if canonical is None:
            return False
        async with self.transaction():
            row_count = await self._execute(
                "DELETE FROM task_schedules WHERE id = ?", canonical
            )
        return row_count > 0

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
        conditions: List[str] = []
        params: List[Any] = []
        if kind is not None:
            conditions.append("kind = ?")
            params.append(kind)
        if enabled is not None:
            conditions.append("enabled = ?")
            params.append(1 if enabled else 0)
        if status == "enabled":
            conditions.append("enabled = 1")
        elif status == "published":
            conditions.append("(kind = 'once' AND enabled = 0 AND last_run_at IS NOT NULL)")
        elif status == "disabled":
            conditions.append(
                "(enabled = 0 AND NOT (kind = 'once' AND last_run_at IS NOT NULL))"
            )
        elif status not in (None, "all"):
            raise ValueError(f"无效的排程状态筛选: {status!r}")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        count_row = await self._fetchrow(
            f"SELECT COUNT(*) AS count FROM task_schedules {where_clause}", *params
        )
        total = int(count_row["count"]) if count_row is not None else 0
        rows = await self._fetch(
            f"SELECT * FROM task_schedules {where_clause} "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            *params,
            limit,
            offset,
        )
        return {"items": [self._normalize_schedule_row(row) for row in rows], "total": total}

    async def list_due_schedule_ids(self, now: datetime) -> List[str]:
        """查询到点的启用排程 id（next_run_at <= now），按 next_run_at、id 升序"""
        rows = await self._fetch(
            "SELECT id FROM task_schedules "
            "WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ? "
            "ORDER BY next_run_at ASC, id ASC",
            self._to_db_datetime(now),
        )
        return [str(row["id"]) for row in rows]
