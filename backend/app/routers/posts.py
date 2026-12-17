"""
文章路由模块
处理文章的CRUD操作
"""
import time
from datetime import datetime, timezone
from typing import Annotated, List, Literal, Optional
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..db_manager import db_manager
from ..models.post import Post, PostCreate, PostUpdate, PostListItem, PostListResponse
from ..models.user import User
from .auth import get_current_active_user, get_current_user_optional
from ..utils.slug import generate_slug, is_valid_slug

router = APIRouter()

# 文章列表允许的排序字段白名单
#
# 这些名字是**直接拼进 SQL 的 ORDER BY**（适配器不会参数化标识符），
# 所以取值必须收口到固定集合：非法列名过去会变成 asyncpg 的
# UndefinedColumnError → 500（`sort_by=xxx` 就是这么来的），
# 同时它也是一条拼接面。改成枚举后由 FastAPI 在进业务逻辑前返回 422。
SortByField = Literal["updated_at", "created_at", "published_at", "view_count", "like_count"]

# 公开列表只取列表项需要的列（不回传/不拉取正文等大字段）
POST_LIST_COLUMNS = [
    "id", "title", "slug", "introduction", "cover_image",
    "author_id", "group_id", "view_count", "status", "created_at",
]

ALLOWED_POST_STATUSES = ("draft", "published", "archived")


def _validate_status_filter(value: Optional[str]) -> None:
    """校验文章状态筛选值（空值表示不筛选，保持既有语义）"""
    if value and value not in ALLOWED_POST_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="无效的文章状态，可选: draft, published, archived",
        )


async def _slug_exists(slug: str, exclude_id: Optional[str] = None) -> bool:
    """按唯一索引点查 slug 是否已被其他文章占用（不再全表加载 slug）"""
    result = await db_manager.db.find(
        "posts",
        filters={"slug": slug},
        limit=1,
        columns=["id"],
    )
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="检查文章slug失败",
        )
    data = result.get("data", [])
    if not data:
        return False
    if exclude_id is not None and str(data[0].get("id")) == str(exclude_id):
        return False
    return True


async def _generate_unique_slug(title: str, exclude_id: Optional[str] = None) -> str:
    """生成唯一 slug：逐候选点查，避免拉取全部文章"""
    base_slug = generate_slug(title, [])
    if not await _slug_exists(base_slug, exclude_id):
        return base_slug

    counter = 1
    while counter <= 999:
        candidate = f"{base_slug}-{counter}"
        if not await _slug_exists(candidate, exclude_id):
            return candidate
        counter += 1

    # 与 slug 工具函数同策略的后备：时间戳后缀（同一秒再冲突则追加序号）
    timestamp_base = f"{base_slug}-{int(time.time())}"
    if not await _slug_exists(timestamp_base, exclude_id):
        return timestamp_base
    extra = 1
    while await _slug_exists(f"{timestamp_base}-{extra}", exclude_id):
        extra += 1
    return f"{timestamp_base}-{extra}"


async def fetch_posts_relations(posts: List[dict]) -> dict:
    """批量取文章列表补全所需关联数据（作者/分组/标签/点赞数），避免逐篇查询"""
    if not posts:
        return {"users": {}, "groups": {}, "tags": {}, "like_counts": {}}
    post_ids = [str(p["id"]) for p in posts if p.get("id")]
    author_ids = sorted({str(p["author_id"]) for p in posts if p.get("author_id")})
    group_ids = sorted({str(p["group_id"]) for p in posts if p.get("group_id")})
    users = await db_manager.db.get_many_by_ids(
        "users", author_ids, columns=["id", "username", "display_name", "avatar_url", "user_type"]
    )
    groups = await db_manager.db.get_many_by_ids("groups", group_ids, columns=["id", "name"])
    tags = await db_manager.db.get_post_tags_map(post_ids)
    try:
        like_counts = await db_manager.db.count_likes_by_post_ids(post_ids)
    except Exception:
        like_counts = {}
    return {"users": users, "groups": groups, "tags": tags, "like_counts": like_counts}


async def _build_post_list_items(posts_data: List[dict]) -> List[PostListItem]:
    """把文章行批量转换为列表项（响应字段/默认值与逐篇补全保持一致）"""
    if not posts_data:
        return []
    relations = await fetch_posts_relations(posts_data)
    items: List[PostListItem] = []
    for post_data in posts_data:
        try:
            post_id = str(post_data["id"])
            author = relations["users"].get(str(post_data.get("author_id")))
            if author:
                author_name = author.get("display_name") or author.get("username")
                author_username = author.get("username")
                author_type = author.get("user_type", "user")
                author_avatar = author.get("avatar_url")
            else:
                author_name = "未知用户"
                author_username = "unknown"
                author_type = "user"
                author_avatar = None

            tags = [
                tag["name"]
                for tag in relations["tags"].get(post_id, [])
            ]

            group_id = post_data.get("group_id")
            if group_id:
                group = relations["groups"].get(str(group_id))
                group_name = group.get("name") if group else None
                group_id = str(group_id)
            else:
                group_id = None
                group_name = None

            items.append(PostListItem(
                id=post_id,
                title=post_data["title"],
                slug=post_data.get("slug"),
                introduction=post_data.get("introduction"),
                cover_image=post_data.get("cover_image"),
                author_name=author_name,
                author_username=author_username,
                author_avatar=author_avatar,
                author_type=author_type,
                tags=tags,
                group_id=group_id,
                group_name=group_name,
                view_count=post_data.get("view_count", 0),
                like_count=relations["like_counts"].get(post_id, 0),
                created_at=post_data["created_at"],
                status=post_data["status"],
            ))
        except Exception:
            # 保持既有行为：跳过无法解析的文章行
            continue
    return items


async def get_post_with_details(post_id: str) -> Optional[Post]:
    """
    获取文章详情（包含作者名、标签、分组名）
    
    Args:
        post_id: 文章ID
    
    Returns:
        文章对象，如果不存在则返回None
    """
    result = await db_manager.db.get("posts", post_id)
    if not result.get("success"):
        return None

    post_data = result["data"]

    # 获取作者信息
    author_result = await db_manager.db.get("users", post_data["author_id"])
    if author_result.get("success"):
        author_data = author_result["data"]
        post_data["author_name"] = author_data.get("display_name") or author_data.get("username")
        post_data["author_username"] = author_data.get("username")  # 用户名用于跳转
        post_data["author_type"] = author_data.get("user_type", "user")
        post_data["author_avatar"] = author_data.get("avatar_url")
    else:
        post_data["author_name"] = "未知用户"
        post_data["author_username"] = "unknown"
        post_data["author_type"] = "user"
        post_data["author_avatar"] = None

    # 获取标签
    tags_result = await db_manager.db.get_post_tags(post_id)
    if tags_result.get("success"):
        post_data["tags"] = [tag["name"] for tag in tags_result["data"]]
    else:
        post_data["tags"] = []
    
    # 获取分组信息
    if post_data.get("group_id"):
        group_result = await db_manager.db.get("groups", post_data["group_id"])
        if group_result.get("success"):
            post_data["group_name"] = group_result["data"].get("name")
        else:
            post_data["group_name"] = None
    else:
        post_data["group_name"] = None
    
    return Post(**post_data)


def _can_view_unpublished(post: Post, current_user: Optional[User]) -> bool:
    if current_user is None:
        return False
    return post.author_id == current_user.id or current_user.is_superuser


@router.get("/", response_model=PostListResponse, summary="获取文章列表")
async def list_posts(
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)],
    skip: int = Query(0, ge=0, description="跳过数量"),
    limit: int = Query(20, ge=1, le=100, description="返回数量"),
    group_id: Optional[UUID] = Query(None, description="按分组筛选（UUID）"),
    tag: Optional[str] = Query(None, description="按标签筛选"),
    author_id: Optional[UUID] = Query(None, description="按作者筛选（UUID）"),
    status: Optional[str] = Query("published", description="文章状态"),
    sort_by: SortByField = Query("updated_at", description="排序字段（白名单）"),
    sort_desc: bool = Query(True, description="是否降序")
) -> PostListResponse:
    """
    获取文章列表
    
    - 支持分页
    - 支持按分组、标签、作者筛选
    - 支持多种排序方式
    - 返回格式: {items: [...], total: N}

    说明：`group_id` / `author_id` 在库里是 UUID 列，非法取值由 FastAPI
    在进业务逻辑之前拦成 422（与 limit 一致），不再落到下游变成 500。
    """
    # 构建筛选条件
    filters = {}
    if not (current_user and current_user.is_superuser):
        filters["status"] = "published"
    else:
        # status 仅对超管生效；超管传入非法枚举时拒绝（空值表示不筛选）
        _validate_status_filter(status)
        if status:
            filters["status"] = status
    # 转成字符串再下传：asyncpg 会按 UUID 列自动解析，
    # 而 SQLite 系适配器（测试库）不认 uuid.UUID 对象
    if group_id:
        filters["group_id"] = str(group_id)
    if author_id:
        filters["author_id"] = str(author_id)

    filter_arg = filters if filters else None
    if tag:
        # 标签筛选下推到 SQL（EXISTS），total 与分页口径和列表一致
        count_result = await db_manager.db.count_posts_with_tag(tag, filters=filter_arg)
        total = count_result.get("count", 0) if count_result.get("success") else 0
        result = await db_manager.db.find_posts_with_tag(
            tag,
            filters=filter_arg,
            limit=limit,
            offset=skip,
            sort_by=sort_by,
            sort_desc=sort_desc,
            columns=POST_LIST_COLUMNS,
        )
    else:
        count_result = await db_manager.db.count("posts", filters=filter_arg)
        total = count_result.get("count", 0) if count_result.get("success") else 0
        result = await db_manager.db.find(
            "posts",
            filters=filter_arg,
            limit=limit,
            offset=skip,
            sort_by=sort_by,
            sort_desc=sort_desc,
            columns=POST_LIST_COLUMNS,
        )

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="获取文章列表失败"
        )

    posts_data = result.get("data", [])
    posts = await _build_post_list_items(posts_data)
    return PostListResponse(items=posts, total=total)


@router.get("/count", summary="获取文章数量")
async def count_posts(
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)],
    group_id: Optional[UUID] = Query(None, description="按分组筛选（UUID）"),
    tag: Optional[str] = Query(None, description="按标签筛选"),
    status: Optional[str] = Query("published", description="文章状态")
) -> dict:
    """
    获取文章总数
    
    - 支持筛选条件统计
    """
    # 构建筛选条件
    filters = {}
    if not (current_user and current_user.is_superuser):
        filters["status"] = "published"
    else:
        _validate_status_filter(status)
        if status:
            filters["status"] = status
    if group_id:
        filters["group_id"] = str(group_id)

    filter_arg = filters if filters else None
    if tag:
        # 标签计数下推到 SQL 聚合（不再全量拉文章逐篇查标签）
        result = await db_manager.db.count_posts_with_tag(tag, filters=filter_arg)
    else:
        result = await db_manager.db.count("posts", filters=filter_arg)

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="统计文章数量失败"
        )
    return {"count": result.get("count", 0)}


@router.get("/my", response_model=PostListResponse, summary="获取我的文章列表")
async def get_my_posts(
    current_user: Annotated[User, Depends(get_current_active_user)],
    skip: int = Query(0, ge=0, description="跳过数量"),
    limit: int = Query(20, ge=1, le=100, description="返回数量"),
    status: Optional[str] = Query(None, description="文章状态筛选"),
    group_id: Optional[UUID] = Query(None, description="按分组筛选（UUID）"),
) -> PostListResponse:
    """
    获取当前登录用户的文章列表
    
    - 需要登录
    - 支持分页
    - 可按状态、分组筛选
    - 返回格式: {items: [...], total: N}
    """
    # 构建筛选条件
    filters = {"author_id": current_user.id}
    if status:
        _validate_status_filter(status)
        filters["status"] = status
    if group_id:
        filters["group_id"] = str(group_id)

    count_result = await db_manager.db.count("posts", filters=filters)
    total = count_result.get("count", 0) if count_result.get("success") else 0

    result = await db_manager.db.find(
        "posts",
        filters=filters,
        limit=limit,
        offset=skip,
        sort_by="created_at",
        sort_desc=True,
        columns=POST_LIST_COLUMNS,
    )

    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="获取文章列表失败"
        )

    posts_data = result.get("data", [])
    posts = await _build_post_list_items(posts_data)
    return PostListResponse(items=posts, total=total)


@router.get("/{post_id}", response_model=Post, summary="获取文章详情")
async def get_post(
    post_id: str,
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)]
) -> Post:
    """
    获取指定文章的详细内容
    
    - 返回完整文章内容
    - 增加浏览计数
    """
    post = await get_post_with_details(post_id)
    
    if not post:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    if post.status != "published" and not _can_view_unpublished(post, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    
    # 增加浏览计数
    if post.status == "published":
        await db_manager.db.increment_view_count(post_id)
    
    return post


@router.get("/slug/{slug}", response_model=Post, summary="通过slug获取文章")
async def get_post_by_slug(
    slug: str,
    current_user: Annotated[Optional[User], Depends(get_current_user_optional)]
) -> Post:
    """
    通过slug获取文章详情
    
    - 返回完整文章内容
    - 增加浏览计数
    """
    # 查询文章 - 使用find方法避免SQL拼接
    result = await db_manager.db.find(
        "posts",
        filters={"slug": slug},
        limit=1
    )

    if not result.get("success") or not result.get("data") or len(result["data"]) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    post_id = str(result["data"][0]["id"])
    post = await get_post_with_details(post_id)
    
    if not post:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    if post.status != "published" and not _can_view_unpublished(post, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    
    # 增加浏览计数
    if post.status == "published":
        await db_manager.db.increment_view_count(post_id)
    
    return post


@router.post("/", response_model=Post, summary="创建文章", status_code=status.HTTP_201_CREATED)
async def create_post(
    post: PostCreate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Post:
    """
    创建新文章
    
    - 需要登录
    - 自动设置作者为当前用户
    - 默认状态为草稿
    """
    # 准备文章数据（时间统一写 aware UTC）
    now = datetime.now(timezone.utc)
    post_data = post.model_dump(exclude={"tags"})
    post_data["id"] = str(uuid4())
    post_data["author_id"] = current_user.id
    post_data["view_count"] = 0
    post_data["created_at"] = now
    post_data["updated_at"] = now

    # 处理slug：未提供则按候选逐个点查生成；提供则校验格式与唯一性
    explicit_slug = bool(post_data.get("slug"))
    if not explicit_slug:
        post_data["slug"] = await _generate_unique_slug(post_data["title"])
    else:
        if not is_valid_slug(post_data["slug"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="slug格式无效，只能包含小写字母、数字、中文和连字符"
            )
        if await _slug_exists(post_data["slug"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"slug '{post_data['slug']}' 已存在"
            )

    # 如果状态为published，设置发布时间
    if post_data.get("status") == "published":
        post_data["published_at"] = now

    # 创建文章（并发下唯一约束冲突兜底：显式 slug 保持 400，自动 slug 重新生成重试）
    result = None
    for attempt in range(5):
        try:
            result = await db_manager.db.insert("posts", post_data)
            break
        except asyncpg.UniqueViolationError:
            if explicit_slug:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"slug '{post_data['slug']}' 已存在"
                )
            if attempt == 4:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="创建文章失败"
                )
            post_data["slug"] = await _generate_unique_slug(post_data["title"])

    if not result or not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="创建文章失败"
        )
    
    # 添加标签关联
    if post.tags:
        for tag_name in post.tags:
            # 查找或创建标签
            tag_result = await db_manager.db.find(
                "tags",
                filters={"name": tag_name},
                limit=1
            )

            if tag_result.get("data") and len(tag_result["data"]) > 0:
                tag_id = tag_result["data"][0]["id"]
            else:
                # 创建新标签
                tag_id = str(uuid4())
                await db_manager.db.insert("tags", {
                    "id": tag_id,
                    "name": tag_name,
                    "post_count": 0,
                    "created_at": datetime.now(timezone.utc)
                })

            # 添加文章-标签关联
            await db_manager.db.add_post_tag(post_data["id"], tag_id)

    # 更新分组使用计数
    if post_data.get("group_id"):
        group_count = await db_manager.db.count("posts", filters={"group_id": post_data["group_id"]})
        await db_manager.db.update(
            "groups",
            post_data["group_id"],
            # count() 返回 {"success", "count"}：不能把这个 dict 直接写进 int 列
            # （postgres 会 500，sqlite 只是默默存下垃圾）
            {"post_count": group_count.get("count", 0) if isinstance(group_count, dict) else group_count},
        )

    # 返回创建的文章
    created_post = await get_post_with_details(post_data["id"])
    return created_post


@router.put("/{post_id}", response_model=Post, summary="更新文章")
async def update_post(
    post_id: str,
    post_update: PostUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Post:
    """
    更新指定文章
    
    - 作者或管理员可以修改
    - 支持部分更新
    """
    # 获取文章
    result = await db_manager.db.get("posts", post_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    
    post_data = result["data"]
    
    # 检查权限
    if post_data["author_id"] != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足，只能修改自己的文章"
        )
    
    # 准备更新数据
    update_data = post_update.model_dump(exclude_unset=True, exclude={"tags"})

    if not update_data and post_update.tags is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="没有提供要更新的数据"
        )

    # 处理slug更新
    # 如果提供了slug，使用提供的slug；如果更新了标题且未提供slug，自动重新生成
    now = datetime.now(timezone.utc)
    slug_auto_generated = False
    if "slug" in update_data and update_data["slug"]:
        if not is_valid_slug(update_data["slug"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="slug格式无效，只能包含小写字母、数字、中文和连字符"
            )
        if await _slug_exists(update_data["slug"], exclude_id=post_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"slug '{update_data['slug']}' 已存在"
            )
    elif "title" in update_data and update_data["title"]:
        # 更新了标题但未提供slug，自动重新生成slug
        update_data["slug"] = await _generate_unique_slug(update_data["title"], exclude_id=post_id)
        slug_auto_generated = True

    # 更新文章
    update_data["updated_at"] = now

    # 如果状态从draft变为published，设置发布时间
    if update_data.get("status") == "published" and post_data.get("status") == "draft":
        update_data["published_at"] = now

    update_result = None
    for attempt in range(2):
        try:
            update_result = await db_manager.db.update("posts", post_id, update_data)
            break
        except asyncpg.UniqueViolationError:
            if slug_auto_generated and attempt == 0:
                update_data["slug"] = await _generate_unique_slug(update_data["title"], exclude_id=post_id)
                continue
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"slug '{update_data.get('slug')}' 已存在"
            )

    if not update_result or not update_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="更新文章失败"
        )
    
    # 更新标签
    if post_update.tags is not None:
        # 获取当前标签
        current_tags_result = await db_manager.db.get_post_tags(post_id)
        current_tags = {}
        if current_tags_result.get("success"):
            current_tags = {tag["name"]: tag["id"] for tag in current_tags_result["data"]}
        
        # 删除旧标签关联
        for tag_name, tag_id in current_tags.items():
            await db_manager.db.remove_post_tag(post_id, tag_id)
        
        # 添加新标签关联
        for tag_name in post_update.tags:
            # 查找或创建标签
            tag_result = await db_manager.db.find(
                "tags",
                filters={"name": tag_name},
                limit=1
            )
            
            if tag_result.get("data") and len(tag_result["data"]) > 0:
                tag_id = tag_result["data"][0]["id"]
            else:
                # 创建新标签
                tag_id = str(uuid4())
                await db_manager.db.insert("tags", {
                    "id": tag_id,
                    "name": tag_name,
                    "created_at": datetime.now(timezone.utc)
                })
            
            # 添加文章-标签关联
            await db_manager.db.add_post_tag(post_id, tag_id)

    # 处理分组变更
    old_group_id = post_data.get("group_id")
    new_group_id = update_data.get("group_id")
    if new_group_id is not None and new_group_id != old_group_id:
        # 旧分组计数减1
        if old_group_id:
            old_count = await db_manager.db.count("posts", filters={"group_id": old_group_id})
            await db_manager.db.update(
                "groups",
                old_group_id,
                {"post_count": old_count.get("count", 0) if isinstance(old_count, dict) else old_count}
            )
        # 新分组计数加1
        if new_group_id:
            new_count = await db_manager.db.count("posts", filters={"group_id": new_group_id})
            await db_manager.db.update(
                "groups",
                new_group_id,
                {"post_count": new_count.get("count", 0) if isinstance(new_count, dict) else new_count}
            )

    # 返回更新后的文章
    updated_post = await get_post_with_details(post_id)
    return updated_post


@router.post("/{post_id}/unpublish", response_model=Post, summary="下架文章")
async def unpublish_post(
    post_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Post:
    """
    将文章状态改为草稿（下架）

    - 作者或管理员可以操作
    - 文章将从前端列表中隐藏
    """
    # 获取文章
    result = await db_manager.db.get("posts", post_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )

    post_data = result["data"]

    # 检查权限
    if post_data["author_id"] != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足，只能下架自己的文章"
        )

    # 更新状态为草稿
    update_data = {
        "status": "draft",
        "updated_at": datetime.now(timezone.utc)
    }

    update_result = await db_manager.db.update("posts", post_id, update_data)

    if not update_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="下架文章失败"
        )

    # 返回更新后的文章
    updated_post = await get_post_with_details(post_id)
    return updated_post


@router.delete("/{post_id}", summary="删除文章")
async def delete_post(
    post_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> dict:
    """
    删除指定文章
    
    - 作者或管理员可以删除
    """
    # 获取文章
    result = await db_manager.db.get("posts", post_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    
    post_data = result["data"]
    
    # 检查权限
    if post_data["author_id"] != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足，只能删除自己的文章"
        )

    # 记录分组ID用于后续更新计数
    group_id = post_data.get("group_id")

    # 先解除标签关联，让 tags.post_count 跟着减回去。
    # post_tags 对 posts 是 ON DELETE CASCADE：直接删 posts 只会清关联表，
    # 不会触发任何计数维护，标签篇数会越删越高（历史脏数据就是这么来的）。
    tags_result = await db_manager.db.get_post_tags(post_id)
    if tags_result.get("success"):
        for tag in tags_result["data"]:
            await db_manager.db.remove_post_tag(post_id, tag["id"])

    # 删除文章（剩余关联由外键级联清理）
    delete_result = await db_manager.db.delete("posts", post_id)

    if not delete_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="删除文章失败"
        )

    # 更新分组使用计数
    if group_id:
        group_count = await db_manager.db.count("posts", filters={"group_id": group_id})
        await db_manager.db.update(
            "groups",
            group_id,
            {"post_count": group_count.get("count", 0) if isinstance(group_count, dict) else group_count},
        )

    return {"success": True, "message": "文章已删除"}


@router.post("/{post_id}/publish", response_model=Post, summary="发布文章")
async def publish_post(
    post_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> Post:
    """
    将文章状态改为已发布
    
    - 作者或管理员可以操作
    - 记录发布时间
    """
    # 获取文章
    result = await db_manager.db.get("posts", post_id)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="文章不存在"
        )
    
    post_data = result["data"]
    
    # 检查权限
    if post_data["author_id"] != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足，只能发布自己的文章"
        )
    
    # 更新状态为已发布
    update_data = {
        "status": "published",
        "updated_at": datetime.now(timezone.utc)
    }
    
    # 如果之前未发布过，设置发布时间
    if not post_data.get("published_at"):
        update_data["published_at"] = datetime.now(timezone.utc)
    
    update_result = await db_manager.db.update("posts", post_id, update_data)
    
    if not update_result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="发布文章失败"
        )
    
    # 返回更新后的文章
    updated_post = await get_post_with_details(post_id)
    return updated_post
