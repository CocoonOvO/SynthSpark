"""
点赞路由
处理文章点赞相关接口
支持登录用户和匿名用户点赞

数据一致性口径：
- 唯一性：登录用户 (post_id, user_id)、匿名 (post_id, anonymous_token) 由部分唯一索引保障，
  重复点赞幂等返回（不双计）
- 点赞数：以 likes 表真实聚合为准（列表/详情/搜索/点赞状态/我的点赞一致），
  posts.like_count 作为缓存列由适配器在点赞/取消/对账时同步
- 匿名限流：检查+写入在同一事务内串行执行；数据库故障按 503 返回（fail-closed）
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status, Query, Header, Request
import secrets

from app.errors import DatabaseUnavailableError
from app.models import LikeStatus, PostWithLikeStatus
from app.routers.auth import get_current_user, get_current_user_optional
from app.db_manager import db_manager
from app.utils.ip import get_client_ip

router = APIRouter(tags=["点赞"])

# 匿名点赞限制配置
IP_DAILY_LIMIT = 50  # 每IP每日点赞上限


def generate_anonymous_token() -> str:
    """生成匿名用户token"""
    return secrets.token_urlsafe(32)


async def check_anonymous_rate_limit(ip_address: str) -> tuple[bool, str]:
    """
    检查匿名用户点赞频率限制（失败策略：数据库故障不再放行，向上抛 503）

    Returns:
        (是否允许, 错误信息)
    """
    try:
        result = await db_manager.db.check_ip_like_limit(ip_address, IP_DAILY_LIMIT)
    except DatabaseUnavailableError:
        raise
    except Exception as e:
        raise DatabaseUnavailableError(error=str(e)) from e

    if not result.get("success"):
        raise DatabaseUnavailableError(error=result.get("error") or "匿名点赞限流查询失败")

    return bool(result.get("allowed", False)), result.get("message", "")


async def get_post_like_count(post_id: str) -> int:
    """获取文章真实点赞数（likes 表聚合，缓存列仅由适配器维护）"""
    result = await db_manager.db.count("likes", filters={"post_id": post_id})
    if not result.get("success"):
        raise DatabaseUnavailableError(error="获取文章点赞数失败")
    return int(result.get("count", 0) or 0)


@router.post("/{post_id}", response_model=LikeStatus, status_code=status.HTTP_201_CREATED)
async def like_post(
    post_id: str,
    request: Request,
    x_anonymous_token: Optional[str] = Header(None, alias="X-Anonymous-Token", description="匿名用户token，首次点赞可不传"),
    current_user = Depends(get_current_user_optional)
):
    """
    点赞文章

    - **post_id**: 文章ID
    - 支持登录用户和匿名用户
    - 匿名用户需要传递 anonymous_token（首次可不传，会返回新的token）
    - 重复点赞幂等返回已点赞状态（不重复计数）
    """
    ip_address = get_client_ip(request)

    # 检查文章是否存在（DB 故障向上抛 503，不伪装成文章不存在）
    post_result = await db_manager.db.get("posts", post_id)
    if not post_result.get("success") or not post_result.get("data"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    if current_user:
        # ========== 登录用户点赞 ==========
        user_id = str(current_user.id)
        result = await db_manager.db.create_like_atomic(
            post_id,
            user_id=user_id,
            like_type="user",
            ip_address=ip_address,
        )
        if result.get("post_missing"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="文章不存在"
            )
        if not result.get("success"):
            raise DatabaseUnavailableError(error=result.get("error") or "点赞失败")
        return LikeStatus(
            post_id=post_id,
            like_count=int(result.get("like_count", 0) or 0),
            is_liked=True
        )

    # ========== 匿名用户点赞 ==========
    # 限流预检（fail-closed：数据库故障 → 503）；真正检查+写入由原子方法在事务内再次执行
    allowed, error_msg = await check_anonymous_rate_limit(ip_address)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=error_msg or "该IP今日点赞次数已达上限"
        )

    token = x_anonymous_token
    if not token:
        token = generate_anonymous_token()
        is_new_token = True
    else:
        is_new_token = False

    result = await db_manager.db.create_like_atomic(
        post_id,
        anonymous_token=token,
        like_type="anonymous",
        ip_address=ip_address,
        daily_limit=IP_DAILY_LIMIT,
    )
    if result.get("post_missing"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    if not result.get("success"):
        raise DatabaseUnavailableError(error=result.get("error") or "点赞失败")
    if not result.get("allowed", True):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=result.get("message") or "该IP今日点赞次数已达上限"
        )

    return LikeStatus(
        post_id=post_id,
        like_count=int(result.get("like_count", 0) or 0),
        is_liked=True,
        anonymous_token=token if is_new_token else None
    )


@router.delete("/{post_id}", response_model=LikeStatus)
async def unlike_post(
    post_id: str,
    x_anonymous_token: Optional[str] = Header(None, alias="X-Anonymous-Token", description="匿名用户token"),
    current_user = Depends(get_current_user_optional)
):
    """
    取消点赞

    - **post_id**: 文章ID
    - 登录用户无需传递 anonymous_token
    - 匿名用户必须传递 anonymous_token
    - 幂等：未点赞时返回当前真实点赞数
    """
    # 匿名用户缺少 token 是请求错误（先于资源检查返回 400）
    if not current_user and not x_anonymous_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="匿名用户需要提供 X-Anonymous-Token"
        )

    # 检查文章是否存在（不存在 404；DB 故障 503）
    post_result = await db_manager.db.get("posts", post_id)
    if not post_result.get("success") or not post_result.get("data"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    if current_user:
        # ========== 登录用户取消点赞 ==========
        user_id = str(current_user.id)
        result = await db_manager.db.remove_like_atomic(post_id, user_id=user_id)
    else:
        # ========== 匿名用户取消点赞 ==========
        result = await db_manager.db.remove_like_atomic(
            post_id, anonymous_token=x_anonymous_token
        )

    if not result.get("success"):
        raise DatabaseUnavailableError(error=result.get("error") or "取消点赞失败")

    return LikeStatus(
        post_id=post_id,
        like_count=int(result.get("like_count", 0) or 0),
        is_liked=False
    )


@router.get("/{post_id}/status", response_model=LikeStatus)
async def get_like_status(
    post_id: str,
    x_anonymous_token: Optional[str] = Header(None, alias="X-Anonymous-Token", description="匿名用户token"),
    current_user = Depends(get_current_user_optional)
):
    """
    获取文章点赞状态

    - 登录用户无需传递 anonymous_token
    - 匿名用户传递 anonymous_token 可查询自己是否点赞
    - 文章不存在时返回 like_count=0, is_liked=false（而非404）
    - 点赞数读取 likes 真实聚合（与列表/详情/搜索一致）
    """
    # 文章不存在时保持既有契约：返回 0/false（不查 likes，避免非法 id 触发 SQL 类型错误）
    post_result = await db_manager.db.get("posts", post_id)
    if not post_result.get("success") or not post_result.get("data"):
        return LikeStatus(post_id=post_id, like_count=0, is_liked=False)

    like_count = await get_post_like_count(post_id)

    # 检查当前用户是否已点赞（DB 故障向上抛 503，不静默伪装成未点赞）
    is_liked = False
    if current_user:
        user_id = str(current_user.id)
        existing_like = await db_manager.db.find(
            "likes",
            filters={"post_id": post_id, "user_id": user_id},
            limit=1
        )
        if not existing_like.get("success"):
            raise DatabaseUnavailableError(error="查询点赞状态失败")
        is_liked = len(existing_like.get("data", [])) > 0

    elif x_anonymous_token:
        existing_like = await db_manager.db.find(
            "likes",
            filters={"post_id": post_id, "anonymous_token": x_anonymous_token},
            limit=1
        )
        if not existing_like.get("success"):
            raise DatabaseUnavailableError(error="查询点赞状态失败")
        is_liked = len(existing_like.get("data", [])) > 0

    return LikeStatus(
        post_id=post_id,
        like_count=like_count,
        is_liked=is_liked
    )


@router.get("/user/me", response_model=List[PostWithLikeStatus])
async def get_my_liked_posts(
    current_user = Depends(get_current_user),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量")
):
    """
    获取当前用户点赞的文章列表

    - 需要登录
    - 仅返回仍存在且已发布的文章（已删/未发布/归档不返回）
    - like_count 以 likes 真实聚合为准（与列表/详情/搜索一致）
    """
    user_id = str(current_user.id)
    result = await db_manager.db.list_user_liked_posts(
        user_id, page_size, (page - 1) * page_size
    )
    if not result.get("success"):
        raise DatabaseUnavailableError(error=result.get("error") or "获取点赞列表失败")

    return [
        PostWithLikeStatus(
            post_id=item["post_id"],
            like_count=int(item.get("like_count", 0) or 0),
            is_liked=True,
        )
        for item in result.get("data", [])
    ]


@router.get("/post/{post_id}/users", response_model=List[dict])
async def get_post_likers(
    post_id: str,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量")
):
    """
    获取点赞用户列表

    - **post_id**: 文章ID
    - 无需登录
    - 只返回登录用户的基本信息（匿名用户不显示）
    """
    # 检查文章是否存在（DB 故障向上抛 503，不伪装成文章不存在）
    post_result = await db_manager.db.get("posts", post_id)
    if not post_result.get("success") or not post_result.get("data"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    # 获取点赞记录（只取登录用户）
    result = await db_manager.db.find(
        "likes",
        filters={"post_id": post_id, "like_type": "user"},
        sort_by="created_at",
        sort_desc=True,
        limit=page_size,
        offset=(page - 1) * page_size
    )

    if not result.get("success"):
        raise DatabaseUnavailableError(error="获取点赞记录失败")

    likes_data = result.get("data", [])

    # 批量获取用户信息（避免逐条查询 users）
    user_ids = list(dict.fromkeys(str(like_data["user_id"]) for like_data in likes_data if like_data.get("user_id")))
    users_map = {}
    if user_ids:
        users_map = await db_manager.db.get_many_by_ids(
            "users", user_ids, columns=["id", "username", "display_name", "avatar_url"]
        )

    likers = []
    for like_data in likes_data:
        user_id = like_data.get("user_id")
        if not user_id:
            continue
        user_data = users_map.get(str(user_id))
        if user_data:
            likers.append({
                "id": user_id,
                "username": user_data.get("username"),
                "display_name": user_data.get("display_name"),
                "avatar_url": user_data.get("avatar_url"),
                "liked_at": like_data["created_at"]
            })

    return likers
