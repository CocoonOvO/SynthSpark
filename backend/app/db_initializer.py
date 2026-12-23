"""
数据库初始化管理器

负责检查并创建业务数据库和表结构。
使用适配器模式，支持 PostgreSQL 与 SQLite（数据库支持矩阵：PostgreSQL + SQLite）。
支持自定义数据库名称和 schema（schema 仅 PostgreSQL 生效）。

Attributes:
    REQUIRED_TABLES: 必需的表列表
"""
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlsplit, urlunsplit

import aiosqlite
import asyncpg

from .config_db import DatabaseConfig, DatabaseType
from .db_manager import create_biz_adapter


# 必需的表列表（与适配器 init_schema 创建的实现表对齐）
REQUIRED_TABLES = [
    "users", "posts", "tags", "groups", "post_tags", "external_links",
    "comments", "likes", "user_api_tokens", "task_schedules", "tasks",
]


class DatabaseInitializer:
    """
    数据库初始化管理器

    职责：
    1. 检查业务数据库是否存在
    2. 创建业务数据库（PostgreSQL 建库；SQLite 创建文件）
    3. 检查/创建 schema（仅 PostgreSQL）
    4. 检查表结构是否存在
    5. 初始化表结构
    6. 验证数据库完整性

    Attributes:
        config: 数据库配置对象
        admin_dsn: 管理员连接字符串（PostgreSQL 建库用）
        db_dsn: 业务数据库原始连接字符串
        schema: PostgreSQL schema 名称（SQLite 固定 main）
    """

    def __init__(self, config: DatabaseConfig):
        self.config = config
        self.db_dsn = config.get_raw_connection_string()
        self.admin_dsn = self._build_admin_dsn()
        if config.db_type == DatabaseType.SQLITE:
            self.schema = "main"
        else:
            self.schema = getattr(config, "db_schema", "public") or "public"

    def _sqlite_db_path(self) -> str:
        """从原始 DSN 解析 SQLite 文件路径（支持 sqlite:/// 与 sqlite+aiosqlite:///）"""
        raw = (self.db_dsn or "").strip()
        if ":memory:" in raw:
            return ":memory:"
        if "///" in raw:
            return raw.split("///", 1)[1]
        if "://" in raw:
            return raw.split("://", 1)[1]
        return self.config.database or raw

    def _build_admin_dsn(self) -> str:
        """构建管理员连接字符串（PostgreSQL 建库时连接到 postgres 库；SQLite 不使用）"""
        if self.config.db_type == DatabaseType.POSTGRESQL:
            if self.config.url:
                parts = urlsplit(self.config.get_raw_connection_string())
                if parts.netloc:
                    return urlunsplit((parts.scheme, parts.netloc, "/postgres", parts.query, ""))
            return (
                f"postgresql://{self.config.username}:{self.config.password}"
                f"@{self.config.host}:{self.config.port}/postgres"
            )
        # SQLite 不需要创建数据库
        return self.config.get_raw_connection_string()

    async def check_database_exists(self) -> bool:
        """检查业务数据库是否存在"""
        if self.config.db_type == DatabaseType.SQLITE:
            path = self._sqlite_db_path()
            if path == ":memory:":
                return True
            return Path(path).exists()

        if self.config.db_type == DatabaseType.POSTGRESQL:
            return await self._check_postgres_database()

        raise RuntimeError(f"Unsupported database type: {self.config.db_type}")

    async def _check_postgres_database(self) -> bool:
        """检查 PostgreSQL 数据库是否存在"""
        try:
            conn = await asyncpg.connect(self.admin_dsn)
            try:
                result = await conn.fetchval(
                    "SELECT 1 FROM pg_database WHERE datname = $1",
                    self.config.database,
                )
                return result is not None
            finally:
                await conn.close()
        except Exception as e:
            raise RuntimeError(f"Failed to check database: {e}")

    async def create_database(self) -> Dict[str, Any]:
        """创建业务数据库（SQLite 创建数据库文件；PostgreSQL 建库）"""
        if self.config.db_type == DatabaseType.SQLITE:
            path = self._sqlite_db_path()
            if path == ":memory:":
                return {
                    "success": True,
                    "message": "SQLite 内存库无需创建文件",
                    "created": False,
                }
            db_file = Path(path)
            if db_file.exists():
                return {
                    "success": True,
                    "message": f"Database '{path}' already exists",
                    "created": False,
                }
            try:
                db_file.parent.mkdir(parents=True, exist_ok=True)
                db_file.touch()
            except Exception as e:
                raise RuntimeError(f"Failed to create database: {e}")
            return {
                "success": True,
                "message": f"Database '{path}' created successfully",
                "created": True,
            }

        if self.config.db_type == DatabaseType.POSTGRESQL:
            return await self._create_postgres_database()

        raise RuntimeError(f"Unsupported database type: {self.config.db_type}")

    async def _create_postgres_database(self) -> Dict[str, Any]:
        """创建 PostgreSQL 数据库"""
        try:
            conn = await asyncpg.connect(self.admin_dsn)
            try:
                exists = await conn.fetchval(
                    "SELECT 1 FROM pg_database WHERE datname = $1",
                    self.config.database,
                )
                if exists:
                    return {
                        "success": True,
                        "message": f"Database '{self.config.database}' already exists",
                        "created": False,
                    }
                # PostgreSQL 不支持参数化数据库名，需要转义
                safe_db_name = self._escape_identifier(self.config.database)
                await conn.execute(f"CREATE DATABASE {safe_db_name}")
                return {
                    "success": True,
                    "message": f"Database '{self.config.database}' created successfully",
                    "created": True,
                }
            finally:
                await conn.close()
        except Exception as e:
            raise RuntimeError(f"Failed to create database: {e}")

    async def check_schema_exists(self) -> bool:
        """检查 schema 是否存在（仅 PostgreSQL；SQLite 返回 True）"""
        if self.config.db_type != DatabaseType.POSTGRESQL:
            return True

        if self.schema == "public":
            return True

        try:
            conn = await asyncpg.connect(self.db_dsn)
            try:
                result = await conn.fetchval(
                    "SELECT 1 FROM information_schema.schemata WHERE schema_name = $1",
                    self.schema,
                )
                return result is not None
            finally:
                await conn.close()
        except Exception as e:
            raise RuntimeError(f"Failed to check schema: {e}")

    async def create_schema(self) -> Dict[str, Any]:
        """创建 schema（仅 PostgreSQL；SQLite 不适用）"""
        if self.config.db_type != DatabaseType.POSTGRESQL:
            return {"success": True, "message": "Schema not applicable for this database type"}

        if self.schema == "public":
            return {"success": True, "message": "Public schema always exists", "created": False}

        try:
            conn = await asyncpg.connect(self.db_dsn)
            try:
                exists = await conn.fetchval(
                    "SELECT 1 FROM information_schema.schemata WHERE schema_name = $1",
                    self.schema,
                )
                if exists:
                    return {
                        "success": True,
                        "message": f"Schema '{self.schema}' already exists",
                        "created": False,
                    }
                safe_schema = self._escape_identifier(self.schema)
                await conn.execute(f"CREATE SCHEMA {safe_schema}")
                return {
                    "success": True,
                    "message": f"Schema '{self.schema}' created successfully",
                    "created": True,
                }
            finally:
                await conn.close()
        except Exception as e:
            raise RuntimeError(f"Failed to create schema: {e}")

    def _escape_identifier(self, identifier: str) -> str:
        """转义 SQL 标识符（PostgreSQL 使用双引号包裹）"""
        dangerous_chars = ";'\"\\/*%"
        for char in dangerous_chars:
            identifier = identifier.replace(char, "")
        return f'"{identifier}"'

    async def check_tables_exist(self) -> Dict[str, bool]:
        """检查必需的表是否存在"""
        if self.config.db_type == DatabaseType.SQLITE:
            return await self._check_sqlite_tables()

        if self.config.db_type == DatabaseType.POSTGRESQL:
            return await self._check_postgres_tables()

        raise RuntimeError(f"Unsupported database type: {self.config.db_type}")

    async def _check_sqlite_tables(self) -> Dict[str, bool]:
        """检查 SQLite 表是否存在（文件不存在时直接返回全 False，不创建文件）"""
        try:
            path = self._sqlite_db_path()
            if path != ":memory:" and not Path(path).exists():
                return {table: False for table in REQUIRED_TABLES}
            conn = await aiosqlite.connect(path)
            try:
                cursor = await conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
                rows = await cursor.fetchall()
                await cursor.close()
                names = {row[0] for row in rows}
                return {table: table in names for table in REQUIRED_TABLES}
            finally:
                await conn.close()
        except Exception as e:
            raise RuntimeError(f"Failed to check tables: {e}")

    async def _check_postgres_tables(self) -> Dict[str, bool]:
        """检查 PostgreSQL 表是否存在"""
        try:
            conn = await asyncpg.connect(self.db_dsn)
            try:
                result = {}
                for table in REQUIRED_TABLES:
                    exists = await conn.fetchval(
                        """
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = $1 AND table_name = $2
                        """,
                        self.schema, table,
                    )
                    result[table] = exists is not None
                return result
            finally:
                await conn.close()
        except Exception as e:
            raise RuntimeError(f"Failed to check tables: {e}")

    async def init_tables(self) -> Dict[str, Any]:
        """初始化所有业务表（按配置类型选择适配器：PostgreSQL / SQLite）"""
        try:
            if (
                self.config.db_type == DatabaseType.SQLITE
                and self._sqlite_db_path() == ":memory:"
            ):
                raise RuntimeError(
                    "SQLite 内存库（:memory:）不支持后台初始化/持久化，请使用文件路径"
                )
            adapter = create_biz_adapter(self.db_dsn, schema=self.schema)
            await adapter.connect()
            try:
                await adapter.init_schema()
            finally:
                await adapter.disconnect()
            return {
                "success": True,
                "message": "All tables initialized successfully",
                "tables": REQUIRED_TABLES,
                "schema": self.schema,
            }
        except Exception as e:
            raise RuntimeError(f"Failed to initialize tables: {e}")

    async def get_init_status(self) -> Dict[str, Any]:
        """获取数据库初始化状态（数据库/ schema /表）"""
        try:
            db_exists = await self.check_database_exists()
            if not db_exists:
                return {
                    "database_exists": False,
                    "database_name": self.config.database,
                    "schema": self.schema,
                    "schema_exists": False,
                    "tables": {},
                    "all_tables_exist": False,
                    "ready": False,
                }

            schema_exists = await self.check_schema_exists()
            tables_status = await self.check_tables_exist()
            all_exist = all(tables_status.values())

            return {
                "database_exists": True,
                "database_name": self.config.database,
                "schema": self.schema,
                "schema_exists": schema_exists,
                "tables": tables_status,
                "all_tables_exist": all_exist,
                "ready": all_exist and schema_exists,
            }
        except Exception as e:
            return {
                "error": str(e),
                "database_exists": False,
                "database_name": self.config.database,
                "schema": self.schema,
                "schema_exists": False,
                "tables": {},
                "all_tables_exist": False,
                "ready": False,
            }

    async def full_init(self) -> Dict[str, Any]:
        """完整初始化流程：检查/创建数据库 → 检查/创建 schema（PG）→ 检查/创建表"""
        result = {
            "success": True,
            "database_name": self.config.database,
            "schema": self.schema,
            "steps": [],
        }

        try:
            # 步骤1: 检查/创建数据库
            db_check = await self.check_database_exists()
            if not db_check:
                create_result = await self.create_database()
                result["steps"].append({
                    "step": "create_database",
                    "status": "created" if create_result.get("created") else "exists",
                    "message": create_result["message"],
                })
            else:
                result["steps"].append({
                    "step": "create_database",
                    "status": "exists",
                    "message": f"Database '{self.config.database}' already exists",
                })

            # 步骤2: 检查/创建 schema（仅 PostgreSQL 且非 public）
            if self.config.db_type == DatabaseType.POSTGRESQL and self.schema != "public":
                schema_check = await self.check_schema_exists()
                if not schema_check:
                    schema_result = await self.create_schema()
                    result["steps"].append({
                        "step": "create_schema",
                        "status": "created" if schema_result.get("created") else "exists",
                        "message": schema_result["message"],
                    })
                else:
                    result["steps"].append({
                        "step": "create_schema",
                        "status": "exists",
                        "message": f"Schema '{self.schema}' already exists",
                    })

            # 步骤3: 检查/创建表
            tables_status = await self.check_tables_exist()
            if not all(tables_status.values()):
                init_result = await self.init_tables()
                result["steps"].append({
                    "step": "init_tables",
                    "status": "initialized",
                    "message": init_result["message"],
                    "tables": init_result["tables"],
                    "schema": self.schema,
                })
            else:
                result["steps"].append({
                    "step": "init_tables",
                    "status": "exists",
                    "message": "All tables already exist",
                    "tables": list(tables_status.keys()),
                })

            result["ready"] = True
            result["message"] = "Database initialization completed successfully"

        except Exception as e:
            result["success"] = False
            result["ready"] = False
            result["error"] = str(e)
            result["message"] = f"Database initialization failed: {e}"

        return result
