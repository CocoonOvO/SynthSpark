"""
FastAPI依赖模块
提供各种依赖注入功能
"""
from fastapi import HTTPException, status


class DatabaseNotConfiguredException(HTTPException):
    """数据库未配置异常"""
    
    def __init__(self):
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "message": "业务数据库未配置",
                "code": "DATABASE_NOT_CONFIGURED",
                "description": "项目尚未配置业务数据库，请使用配置库超管账号访问 /api/admin/database 进行配置"
            }
        )


class DatabaseConnectionFailedException(HTTPException):
    """数据库连接失败异常"""
    
    def __init__(self, error_message: str):
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "message": "业务数据库连接失败",
                "code": "DATABASE_CONNECTION_FAILED",
                "error": error_message
            }
        )
