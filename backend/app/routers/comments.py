"""
评论路由模块
处理文章评论的CRUD操作和嵌套回复
支持匿名评论（名称必填 + 邮箱可选），匿名评论按 IP 限流
"""
from datetime import datetime, timezone
from typing import Annotated, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from ..db_manager import db_manager
from ..models.comment import (
    Comment, CommentCreate, CommentUpdate,
    CommentUserInfo, CommentListResponse
)
from ..models.user import User
from ..utils.ip import get_client_ip
from ..utils.xss_guard import escape_html_entities, sanitize_html
from .auth import get_current_active_user, get_current_user_optional

router = APIRouter()

# 匿名评论 IP 限流参数（单 IP 维度，登录用户评论不占配额）
ANONYMOUS_COMMENT_DAILY_LIMIT = 20   # 每 IP 每日匿名评论上限
ANONYMOUS_COMMENT_MIN_INTERVAL = 30  # 两次匿名评论最小间隔（秒）

# 匿名评论默认显示名（author_name 缺失时兜底）
ANONYMOUS_DEFAULT_NAME = "匿名用户"


async def get_comment_author_info(user_id: Optional[str], author_name: Optional[str] = None) -> Optional[CommentUserInfo]:
    """
    获取评论作者信息

    Args:
        user_id: 用户ID（匿名评论为 None）
        author_name: 匿名评论的显示名（user_id 为空时使用）

    Returns:
        用户信息；匿名评论返回匿名作者信息；查询异常返回 None
    """
    # 匿名评论：直接以 author_name 构造作者信息
    if not user_id:
        return CommentUserInfo(
            id="anonymous",
            username=author_name or ANONYMOUS_DEFAULT_NAME,
            display_name=None,
            avatar_url=None
        )

    # 检查数据库是否已初始化
    try:
        _ = db_manager.db
    except RuntimeError:
        return None
    
    try:
        result = await db_manager.db.get("users", user_id)
        if not result.get("success") or not result.get("data"):
            return None
        
        user_data = result["data"]
        return CommentUserInfo(
            id=user_data["id"],
            username=user_data["username"],
            display_name=user_data.get("display_name"),
            avatar_url=user_data.get("avatar_url")
        )
    except Exception:
        return None


def _author_for_comment(comment_data: dict, authors: dict) -> Optional[CommentUserInfo]:
    """根据预加载的作者映射构造评论作者信息（匿名评论回退 author_name）"""
    author_id = comment_data.get("author_id")
    if not author_id:
        return CommentUserInfo(
            id="anonymous",
            username=comment_data.get("author_name") or ANONYMOUS_DEFAULT_NAME,
            display_name=None,
            avatar_url=None,
        )
    return authors.get(str(author_id))


async def _load_comment_authors(comments: List[dict]) -> dict:
    """批量加载评论作者信息，避免逐条查询 users"""
    user_ids = sorted({str(c["author_id"]) for c in comments if c.get("author_id")})
    if not user_ids:
        return {}
    users = await db_manager.db.get_many_by_ids(
        "users", user_ids, columns=["id", "username", "display_name", "avatar_url"]
    )
    authors = {}
    for user_id, user_data in users.items():
        authors[user_id] = CommentUserInfo(
            id=user_data["id"],
            username=user_data["username"],
            display_name=user_data.get("display_name"),
            avatar_url=user_data.get("avatar_url"),
        )
    return authors


def _index_comment_children(comments: List[dict]) -> dict:
    """按 parent_id 建立子评论索引，子项按创建时间稳定排序"""
    children_map: dict = {}
    for comment_data in comments:
        children_map.setdefault(comment_data.get("parent_id"), []).append(comment_data)
    for children in children_map.values():
        children.sort(key=lambda c: (c.get("created_at"), str(c.get("id"))))
    return children_map


def _build_comment_tree(
    comments: List[dict],
    authors: dict,
    parent_id: Optional[str] = None,
    max_depth: int = 3,
) -> List[Comment]:
    """用预加载的作者映射与子索引构建嵌套评论树（最多 max_depth 层）"""
    children_map = _index_comment_children(comments)
    total_reply_cache: dict = {}

    def count_total_replies(comment_id: str, visiting: Optional[set] = None) -> int:
        cached = total_reply_cache.get(comment_id)
        if cached is not None:
            return cached
        if visiting is None:
            visiting = set()
        if comment_id in visiting:
            return 0
        visiting.add(comment_id)
        total = 0
        for child in children_map.get(comment_id, []):
            child_id = str(child["id"])
            total += 1 + count_total_replies(child_id, visiting)
        visiting.discard(comment_id)
        total_reply_cache[comment_id] = total
        return total

    def build_level(current_parent_id: Optional[str], current_depth: int) -> List[Comment]:
        result: List[Comment] = []
        for comment_data in children_map.get(current_parent_id, []):
            author = _author_for_comment(comment_data, authors)
            if not author:
                continue
            comment_id = str(comment_data["id"])
            direct_replies = children_map.get(comment_id, [])
            replies: List[Comment] = []
            if current_depth < max_depth - 1:
                replies = build_level(comment_id, current_depth + 1)
            result.append(Comment(
                id=comment_id,
                post_id=str(comment_data["post_id"]),
                author=author,
                content=comment_data["content"],
                parent_id=str(comment_data["parent_id"]) if comment_data.get("parent_id") else None,
                is_deleted=comment_data.get("is_deleted", False),
                created_at=comment_data["created_at"],
                updated_at=comment_data["updated_at"],
                replies=replies,
                reply_count=len(direct_replies),
                total_reply_count=count_total_replies(comment_id),
            ))
        return result

    return build_level(parent_id, 0)


async def count_total_comments(post_id: str) -> int:
    """
    统计文章的总评论数（不包括已删除的）
    
    Args:
        post_id: 文章ID
    
    Returns:
        评论数量
    """
    result = await db_manager.db.find(
        "comments",
        filters={"post_id": post_id, "is_deleted": False}
    )
    if result.get("success"):
        return len(result.get("data", []))
    return 0


@router.post("", response_model=Comment, status_code=status.HTTP_201_CREATED, summary="创建评论")
async def create_comment(
    comment_data: CommentCreate,
    request: Request,
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)]
) -> Comment:
    """
    创建评论或回复
    
    - 普通评论：不指定parent_id
    - 回复评论：指定parent_id为要回复的评论ID
    - 最多支持3层嵌套回复
    - 已登录用户直接评论；未登录用户匿名评论，需提供 author_name（邮箱可选）
    - 匿名评论受 IP 限流约束（每日上限 + 最小间隔）
    """
    # 检查文章是否存在
    post_result = await db_manager.db.get("posts", comment_data.post_id)
    if not post_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    
    # 检查文章是否已发布（只有已发布文章可以评论）
    post = post_result["data"]
    if post.get("status") != "published":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="只能评论已发布的文章"
        )
    
    # 如果指定了parent_id，检查父评论是否存在
    if comment_data.parent_id:
        parent_result = await db_manager.db.get("comments", comment_data.parent_id)
        if not parent_result.get("success"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="父评论不存在"
            )
        
        parent = parent_result["data"]
        
        # 检查父评论是否属于同一篇文章
        if parent["post_id"] != comment_data.post_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只能回复同一篇文章下的评论"
            )
        
        # 检查嵌套深度（最多3层）
        depth = 1
        current_parent_id = parent.get("parent_id")
        while current_parent_id:
            depth += 1
            parent_result = await db_manager.db.get("comments", current_parent_id)
            if parent_result.get("success"):
                current_parent_id = parent_result["data"].get("parent_id")
            else:
                break
        
        if depth >= 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="评论嵌套层数超过限制（最多3层）"
            )
    
    # 获取客户端 IP（登录与匿名评论均落库，供后续统计分析）
    ip_address = get_client_ip(request)
    
    # ========== 区分登录用户与匿名用户 ==========
    if current_user:
        # 登录用户：忽略客户端传入的匿名字段，作者信息一律取自账号
        author_id = current_user.id
        author_name = None
        author_email = None
    else:
        # 匿名用户：名称必填（trim 后非空），邮箱可选
        raw_name = (comment_data.author_name or "").strip()
        if not raw_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="匿名评论必须填写名称"
            )
        
        # 严格 IP 限流（每日上限 + 最小间隔）
        allowed, message = await check_anonymous_comment_rate_limit(ip_address)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=message
            )
        
        author_id = None
        # XSS防护：名称按纯文本转义存储
        author_name = escape_html_entities(raw_name[:50])
        author_email = str(comment_data.author_email) if comment_data.author_email else None
    
    # 创建评论（时间戳使用带时区 UTC，避免 naive datetime 被 asyncpg 按会话时区误解导致时间偏差）
    now = datetime.now(timezone.utc)
    comment_dict = {
        "id": str(uuid4()),
        "post_id": comment_data.post_id,
        "author_id": author_id,
        "author_name": author_name,
        "author_email": author_email,
        "ip_address": ip_address,
        "content": sanitize_html(comment_data.content),  # XSS防护：净化HTML内容
        "parent_id": comment_data.parent_id,
        "is_deleted": False,
        "created_at": now,
        "updated_at": now
    }
    
    result = await db_manager.db.insert("comments", comment_dict)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="创建评论失败"
        )
    
    # 构建响应
    author = await get_comment_author_info(author_id, author_name)
    return Comment(
        id=comment_dict["id"],
        post_id=comment_dict["post_id"],
        author=author,
        content=comment_dict["content"],
        parent_id=comment_dict["parent_id"],
        is_deleted=False,
        created_at=now,
        updated_at=now,
        replies=[],
        reply_count=0,
        total_reply_count=0
    )


async def check_anonymous_comment_rate_limit(ip_address: str) -> tuple[bool, str]:
    """
    检查匿名评论 IP 限流（每日上限 + 最小间隔）

    Args:
        ip_address: 客户端IP

    Returns:
        (是否允许, 错误信息)
    """
    result = await db_manager.db.check_ip_comment_limit(
        ip_address,
        ANONYMOUS_COMMENT_DAILY_LIMIT,
        ANONYMOUS_COMMENT_MIN_INTERVAL
    )
    
    if not result.get("success"):
        # 数据库错误时允许操作（降级处理）
        return True, ""
    
    return result.get("allowed", True), result.get("message", "")


@router.get("/", response_model=CommentListResponse, summary="获取文章评论列表")
async def get_post_comments_by_query(
    post_id: str = Query(..., description="文章ID"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)] = None,
) -> CommentListResponse:
    """
    获取文章的评论列表（通过Query参数）

    - 返回顶层评论及其嵌套回复
    - 支持分页（仅对顶层评论分页，total 为顶层评论总数）
    - 最多返回3层嵌套回复
    - 未发布文章仅作者本人/业务库超管可读，其余返回404
    """
    return await _get_post_comments_impl(post_id, page, page_size, current_user)


def _can_view_post_detail(post: dict, current_user: Optional[User]) -> bool:
    """文章详情/评论可见性：已发布公开，未发布仅作者本人或业务库超管"""
    if current_user is None:
        return False
    return str(post.get("author_id")) == current_user.id or current_user.is_superuser


async def _get_post_comments_impl(
    post_id: str,
    page: int = 1,
    page_size: int = 20,
    current_user: Optional[User] = None,
) -> CommentListResponse:
    """
    获取文章评论列表的实现函数

    Args:
        post_id: 文章ID
        page: 页码
        page_size: 每页数量
        current_user: 当前登录用户（可选，用于未发布文章可见性判断）

    Returns:
        评论列表响应
    """
    # 检查数据库是否已初始化
    try:
        _ = db_manager.db
    except RuntimeError:
        return CommentListResponse(total=0, comments=[])

    # 检查文章是否存在 + 可见性（与文章详情同口径）
    try:
        post_result = await db_manager.db.get("posts", post_id)
        if not post_result.get("success") or not post_result.get("data"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="文章不存在"
            )
        post = post_result["data"]
        if post.get("status") != "published" and not _can_view_post_detail(post, current_user):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="文章不存在"
            )
    except HTTPException:
        raise
    except Exception:
        return CommentListResponse(total=0, comments=[])

    # 顶层评论 SQL 分页 + 当页顶层评论的后代（避免 find 默认 limit 截断与全量加载）
    try:
        page_result = await db_manager.db.list_comment_tree_page(
            post_id, page_size, (page - 1) * page_size
        )
        all_comments = page_result.get("data", [])
        total = page_result.get("total", 0)
        authors = await _load_comment_authors(all_comments)
        comment_tree = _build_comment_tree(all_comments, authors, parent_id=None)
        return CommentListResponse(total=total, comments=comment_tree)
    except Exception:
        return CommentListResponse(total=0, comments=[])


@router.get("/post/{post_id}", response_model=CommentListResponse, summary="获取文章评论列表")
async def get_post_comments(
    post_id: str,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)] = None,
) -> CommentListResponse:
    """
    获取文章的评论列表（树形结构，路径参数版本）

    - 返回顶层评论及其嵌套回复
    - 支持分页（仅对顶层评论分页）
    - 最多返回3层嵌套回复
    - 未发布文章仅作者本人/业务库超管可读，其余返回404
    """
    return await _get_post_comments_impl(post_id, page, page_size, current_user)


@router.get("/{comment_id}", response_model=Comment, summary="获取评论详情")
async def get_comment(
    comment_id: str,
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)] = None,
) -> Comment:
    """
    获取评论详情（包含所有嵌套回复）

    - 未发布文章下的评论仅作者本人/业务库超管可读，其余返回404
    """
    try:
        _ = db_manager.db
    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )

    # 获取评论
    try:
        result = await db_manager.db.get("comments", comment_id)
        if not result.get("success") or not result.get("data"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="评论不存在"
            )
        comment_data = result["data"]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )

    # 文章可见性校验（未发布文章仅作者本人/超管可读）
    try:
        post_result = await db_manager.db.get("posts", comment_data["post_id"])
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )
    if post_result.get("success") and post_result.get("data"):
        post = post_result["data"]
        if post.get("status") != "published" and not _can_view_post_detail(post, current_user):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="评论不存在"
            )

    # 获取所有后代回复（递归查询，不再拉全文章评论）
    try:
        descendants_result = await db_manager.db.get_comment_descendants(comment_id)
        all_replies = descendants_result.get("data", []) if descendants_result.get("success") else []
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )

    # 如果评论已删除且没有回复，返回404
    if comment_data.get("is_deleted", False) and not all_replies:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )

    # 批量加载作者信息
    try:
        authors = await _load_comment_authors([comment_data, *all_replies])
    except Exception:
        authors = {}

    # 获取作者信息（匿名评论以 author_name 兜底）
    author = _author_for_comment(comment_data, authors)
    if not author:
        author = CommentUserInfo(
            id=str(comment_data.get("author_id") or "anonymous"),
            username=comment_data.get("author_name") or "未知用户",
            display_name=None,
            avatar_url=None
        )

    # 构建回复树并计算回复数（后代查询已过滤删除，总回复数即后代行数）
    replies_tree = _build_comment_tree(all_replies, authors, parent_id=str(comment_id))
    reply_count = len([
        c for c in all_replies if c.get("parent_id") == str(comment_id)
    ])
    total_reply_count = len(all_replies)

    return Comment(
        id=str(comment_data["id"]),
        post_id=str(comment_data["post_id"]),
        author=author,
        content=comment_data["content"] if not comment_data.get("is_deleted", False) else "[评论已删除]",
        parent_id=str(comment_data["parent_id"]) if comment_data.get("parent_id") else None,
        is_deleted=comment_data.get("is_deleted", False),
        created_at=comment_data["created_at"],
        updated_at=comment_data["updated_at"],
        replies=replies_tree,
        reply_count=reply_count,
        total_reply_count=total_reply_count
    )


@router.put("/{comment_id}", response_model=Comment, summary="更新评论")
async def update_comment(
    comment_id: str,
    update_data: CommentUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Comment:
    """
    更新评论内容
    
    - 只能更新自己的评论
    - 不能更新已删除的评论
    """
    # 获取评论
    result = await db_manager.db.get("comments", comment_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )
    
    comment_data = result["data"]
    
    # 检查是否已删除
    if comment_data.get("is_deleted", False):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能更新已删除的评论"
        )
    
    # 检查权限
    if comment_data["author_id"] != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="只能更新自己的评论"
        )
    
    # 更新评论
    update_dict = {
        "content": sanitize_html(update_data.content),  # XSS防护：净化HTML内容
        "updated_at": datetime.now(timezone.utc)
    }
    
    result = await db_manager.db.update("comments", comment_id, update_dict)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="更新评论失败"
        )
    
    # 获取更新后的评论
    return await get_comment(comment_id)


@router.delete("/{comment_id}", summary="删除评论")
async def delete_comment(
    comment_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    删除评论（软删除）
    
    - 只能删除自己的评论
    - 管理员可以删除任何评论
    - 软删除：保留评论结构，但内容显示为"[评论已删除]"
    """
    # 获取评论
    result = await db_manager.db.get("comments", comment_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="评论不存在"
        )
    
    comment_data = result["data"]
    
    # 检查是否已删除
    if comment_data.get("is_deleted", False):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="评论已被删除"
        )
    
    # 检查权限
    if comment_data["author_id"] != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="只能删除自己的评论"
        )
    
    # 软删除
    update_dict = {
        "is_deleted": True,
        "content": "[评论已删除]",
        "updated_at": datetime.now(timezone.utc)
    }
    
    result = await db_manager.db.update("comments", comment_id, update_dict)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="删除评论失败"
        )
    
    return {"success": True, "message": "评论已删除"}


@router.get("/user/{user_id}", response_model=List[Comment], summary="获取用户的评论列表")
async def get_user_comments(
    user_id: str,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)] = None,
) -> List[Comment]:
    """
    获取指定用户的所有评论（不包含嵌套回复）

    未发布文章下的评论仅本人/超管可见：匿名与他人只看到已发布文章下的评论
    """
    try:
        _ = db_manager.db
    except RuntimeError:
        return []

    include_unpublished = bool(
        current_user and (current_user.is_superuser or current_user.id == user_id)
    )
    try:
        result = await db_manager.db.list_user_comments(
            user_id, page_size, (page - 1) * page_size, include_unpublished
        )
        if not result.get("success"):
            return []
        comments_data = result.get("data", [])
    except Exception:
        return []

    try:
        authors = await _load_comment_authors(comments_data)
    except Exception:
        return []

    reply_counts: dict = {}
    if comments_data:
        try:
            reply_counts = await db_manager.db.count_replies_by_parent_ids(
                [str(comment_data["id"]) for comment_data in comments_data]
            )
        except Exception:
            reply_counts = {}

    comments: List[Comment] = []
    for comment_data in comments_data:
        author = _author_for_comment(comment_data, authors)
        if not author:
            continue
        comment_id = str(comment_data["id"])
        reply_count = reply_counts.get(comment_id, 0)
        parent_id = comment_data.get("parent_id")
        if parent_id is not None:
            parent_id = str(parent_id)
        try:
            comments.append(Comment(
                id=comment_id,
                post_id=str(comment_data["post_id"]),
                author=author,
                content=comment_data["content"],
                parent_id=parent_id,
                is_deleted=comment_data.get("is_deleted", False),
                created_at=comment_data["created_at"],
                updated_at=comment_data["updated_at"],
                replies=[],
                reply_count=reply_count,
                total_reply_count=reply_count
            ))
        except Exception:
            continue

    return comments
