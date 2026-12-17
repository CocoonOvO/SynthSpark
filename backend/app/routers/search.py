"""
搜索路由模块
处理全文搜索请求
"""
from typing import List

from fastapi import APIRouter, HTTPException, Query, status

from ..db_manager import db_manager
from ..errors import DatabaseUnavailableError
from ..models.search import SearchResult
from .posts import fetch_posts_relations

router = APIRouter()


async def enrich_posts_batch(posts: List[dict]) -> List[dict]:
    """
    批量丰富文章搜索结果（作者/标签/分组/点赞数一次取回），避免逐篇查询
    
    Args:
        posts: 搜索返回的文章原始数据列表
        
    Returns:
        丰富后的文章数据列表（字段与逐篇补全一致）
    """
    if not posts:
        return []
    relations = await fetch_posts_relations(posts)
    enriched: List[dict] = []
    for post_data in posts:
        author = relations["users"].get(str(post_data.get("author_id")))
        if author:
            post_data["author_name"] = author.get("display_name") or author.get("username")
            post_data["author_username"] = author.get("username")
            post_data["author_avatar"] = author.get("avatar_url")
            post_data["author_type"] = author.get("user_type", "user")
        else:
            post_data["author_name"] = "未知用户"
            post_data["author_username"] = "unknown"
            post_data["author_avatar"] = None
            post_data["author_type"] = "user"

        post_id = str(post_data["id"])
        post_data["tags"] = [
            tag["name"] for tag in relations["tags"].get(post_id, [])
        ]

        if post_data.get("group_id"):
            group = relations["groups"].get(str(post_data["group_id"]))
            post_data["group_name"] = group.get("name") if group else None
        else:
            post_data["group_name"] = None

        post_data["like_count"] = relations["like_counts"].get(post_id, 0)
        if "cover_image" not in post_data:
            post_data["cover_image"] = None
        enriched.append(post_data)
    return enriched


@router.get("/", response_model=SearchResult, summary="全文搜索")
async def search(
    q: str = Query(..., min_length=1, max_length=100, description="搜索关键词"),
    type: str = Query("all", description="搜索类型: all/posts/tags/users/groups/comments"),
    limit: int = Query(20, ge=1, le=100, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量")
) -> SearchResult:
    """
    全文搜索接口
    
    支持搜索文章、标签、用户、分组、评论。
    使用PostgreSQL的ILIKE进行模糊匹配，不区分大小写。
    
    **搜索范围**:
    - 文章: 标题、简介、内容（仅已发布）
    - 标签: 名称、描述
    - 用户: 用户名、显示名、简介（仅活跃用户）
    - 分组: 名称、描述
    - 评论: 内容（仅未删除）
    
    **排序规则**:
    - 文章: 标题匹配优先，然后按发布时间倒序
    - 标签: 按文章数量倒序
    - 用户: 按注册时间倒序
    - 分组: 按文章数量倒序
    - 评论: 按时间倒序
    
    **分页语义**:
    - 单类型（type=posts/tags/users/groups/comments）：`limit/offset` 精确分页该类型，`total` 为该类型匹配总数
    - type=all：各类型按 posts → tags → users → groups → comments 合并为一个结果流，
      `limit/offset` 作用于合并流（翻页不重不漏），`total` 为各类型匹配数之和

    **示例**:
    - `/api/search/?q=python` - 搜索所有类型
    - `/api/search/?q=python&type=posts` - 仅搜索文章
    - `/api/search/?q=ai&limit=10&offset=0` - 分页搜索
    """
    # 验证搜索类型
    valid_types = ["all", "posts", "tags", "users", "groups", "comments"]
    if type not in valid_types:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的搜索类型，可选: {', '.join(valid_types)}"
        )
    
    # 执行搜索
    result = await db_manager.db.search(
        query=q,
        search_type=type,
        limit=limit,
        offset=offset
    )
    
    if not result.get("success"):
        raise DatabaseUnavailableError(error=result.get("error") or "搜索失败")
    
    data = result.get("data", {})
    
    # 批量丰富文章数据
    data["posts"] = await enrich_posts_batch(data.get("posts", []))
    
    return SearchResult(**data)


@router.get("/suggest", summary="搜索建议")
async def search_suggest(
    q: str = Query(..., min_length=1, max_length=50, description="搜索关键词"),
    limit: int = Query(5, ge=1, le=10, description="建议数量")
) -> dict:
    """
    获取搜索建议

    根据输入的关键词返回相关建议，用于搜索框自动补全。
    返回标签名、文章标题、用户名等。

    **示例**:
    - `/api/search/suggest?q=py` - 返回包含"py"的建议
    """
    result = await db_manager.db.search_suggest(q, limit)

    if not result.get("success"):
        raise DatabaseUnavailableError(error=result.get("error") or "获取搜索建议失败")

    return {"suggestions": result.get("data", {}).get("suggestions", [])}
