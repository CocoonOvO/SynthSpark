import { ApiError, apiPath, getJson, postJson, request } from './client'
import type { components } from './schema'
import type { Group, Post, PostListItem } from './types'

/**
 * 文章接口（契约驱动，架构 §16.2）。
 *
 * 这一层只做「按契约把数据取回来」；样机 `loadPosts` / `loadPost` 里的兜底逻辑
 * （落样张、三态标记、评论一起取）归 `stores/content.ts`，因为那属于 store 的状态流转。
 */

export interface PostListQuery {
  skip?: number
  limit?: number
  groupId?: string
  tag?: string
  status?: string
}

export interface PostListUrlState {
  /** URL 里的分组名（空串 = 全部分组） */
  group: string
  /** URL 里的标签名（空串 = 全部标签） */
  tag: string
  /** 规范化后的页码（1 起） */
  page: number
  /** 地址栏是否含无效/非规范参数，需要 replace 归一 */
  needsNormalize: boolean
}

/** 把 `/posts` 的 query 归一成浏览状态：非法 page（非整数/≤1/非数字）按第 1 页，非字符串参数丢弃 */
export function parsePostListQuery(query: Record<string, unknown>): PostListUrlState {
  const groupRaw = query.group
  const tagRaw = query.tag
  const pageRaw = query.page
  const group = typeof groupRaw === 'string' ? groupRaw : ''
  const tag = typeof tagRaw === 'string' ? tagRaw : ''
  let page = 1
  if (typeof pageRaw === 'string') {
    const n = Number(pageRaw)
    if (Number.isSafeInteger(n) && n > 1) page = n
  }
  const needGroup = groupRaw !== undefined && (group === '' || groupRaw !== group)
  const needTag = tagRaw !== undefined && (tag === '' || tagRaw !== tag)
  const needPage = pageRaw !== undefined && (page === 1 || String(page) !== pageRaw)
  return { group, tag, page, needsNormalize: needGroup || needTag || needPage }
}

/** 列表总页数：由服务端 total 驱动，至少 1 页（空结果也显示 PAGE 1 / 1） */
export function postListPageCount(total: number, pageSize: number): number {
  if (!Number.isFinite(total) || total <= 0 || pageSize <= 0) return 1
  return Math.max(1, Math.ceil(total / pageSize))
}

export type PostGroupResolution =
  | { status: 'all'; group: null }
  | { status: 'found'; group: Group }
  | { status: 'missing'; group: null }

/** 分组按可读名映射到实体：找不到时返回 missing（旧链接不静默忽略筛选） */
export function resolvePostListGroup(
  groups: readonly Group[],
  groupName: string,
): PostGroupResolution {
  if (!groupName) return { status: 'all', group: null }
  const group = groups.find((g) => g.name === groupName) ?? null
  return group ? { status: 'found', group } : { status: 'missing', group: null }
}

/**
 * 文章列表（服务端分页/筛选）。
 *
 * 样机的 URL 是 `/api/posts/?limit=&status=published`，路径里的 `/api` 由 client 统一拼
 * （规矩：代码里只写 `/api` 之后的路径）。只取已发布：列表页不该出现草稿。
 * 兼容旧的数字参数 `fetchPosts(limit)`。
 */
export async function fetchPosts(
  options: PostListQuery | number = {},
): Promise<components['schemas']['PostListResponse']> {
  const opts: PostListQuery = typeof options === 'number' ? { limit: options } : options
  return getJson<components['schemas']['PostListResponse']>('/posts/', {
    query: {
      limit: opts.limit ?? 24,
      skip: opts.skip ?? 0,
      status: opts.status ?? 'published',
      group_id: opts.groupId,
      tag: opts.tag,
    },
  })
}

/**
 * 某个作者的已发布文章（P4 用户档案页）。
 *
 * 与 `fetchPosts` 是同一个端点（`GET /api/posts/`），只是多带一个 `author_id` 过滤；
 * `skip` 用于按 total 分页累加，拿到作者全部文章的获赞/阅读（不再只算前 100 条）。
 */
export async function fetchPostsByAuthor(
  authorId: string,
  limit = 100,
  skip = 0,
): Promise<components['schemas']['PostListResponse']> {
  return getJson<components['schemas']['PostListResponse']>('/posts/', {
    query: { author_id: authorId, status: 'published', limit, skip },
  })
}

/** 按 total 以 100 条为一页累加某个作者的全部已发布文章（用户档案页统计用） */
export async function fetchAllPostsByAuthor(
  authorId: string,
): Promise<{ items: PostListItem[]; total: number }> {
  const pageSize = 100
  let items: PostListItem[] = []
  let total = 0
  let skip = 0
  while (true) {
    const res = await fetchPostsByAuthor(authorId, pageSize, skip)
    const pageItems = (res.items ?? []) as PostListItem[]
    items = appendUniquePosts(items, pageItems)
    total = res.total ?? items.length
    skip += pageItems.length
    if (!pageItems.length || items.length >= total || skip >= total) break
  }
  return { items, total }
}

/**
 * id 的形状判定。真实库的 id 是 UUID，slug 是中文可读串，因此按形状先选对接口：
 * 正常路径只发一次请求（不先打一个注定 404 的探测请求 —— 那会在控制台留红字）。
 * 只有 404（猜错形状）才退到另一个接口；网络 / 5xx / 401 直接抛，不补一次注定失败的请求。
 */
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** 取一篇文章。`key` 来自 URL（/post/:key），可能是 id 也可能是 slug */
export async function fetchPost(key: string): Promise<Post> {
  const looksLikeId = UUID.test(key)
  const idPath = apiPath('/posts/{post_id}', { post_id: key })
  const slugPath = apiPath('/posts/slug/{slug}', { slug: key })

  try {
    return await getJson<Post>(looksLikeId ? idPath : slugPath, { auth: true })
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 404) throw error
    return await getJson<Post>(looksLikeId ? slugPath : idPath, { auth: true })
  }
}

/* ══════════════════════════════════════════════════════════════
   P6 写作页的写接口（新增，**不改动上面三个既有读函数**）
   ══════════════════════════════════════════════════════════════ */

/** 创建请求体：直接用契约模型，不手抄一遍字段（理由见 api/client.ts 顶部规矩 2） */
export type PostCreatePayload = components['schemas']['PostCreate']
/** 更新请求体：全字段可选，页面按「改了哪些」填即可 */
export type PostUpdatePayload = components['schemas']['PostUpdate']
/** 列表响应（`{items, total}`） */
export type PostListResponse = components['schemas']['PostListResponse']

export interface MyPostsQuery {
  status?: string
  groupId?: string
  skip?: number
  limit?: number
}

/** 写作页文稿每页条数：按状态/分组向服务端分页，不再一次整取 100 条 */
export const MY_POSTS_PAGE_SIZE = 20

/**
 * 我自己的文章，**含草稿**（`GET /api/posts/my`，需要登录）。
 *
 * 支持 `status` / `group_id` / `skip` / `limit`（服务端筛选与分页），按 `group_id` 而不是
 * `group_name` 归属，分组改名后文章不会从文稿面板里消失。兼容旧数字参数 `fetchMyPosts(limit)`。
 */
export async function fetchMyPosts(
  options: MyPostsQuery | number = {},
): Promise<PostListResponse> {
  const opts: MyPostsQuery = typeof options === 'number' ? { limit: options } : options
  return getJson<PostListResponse>('/posts/my', {
    query: {
      limit: opts.limit ?? MY_POSTS_PAGE_SIZE,
      skip: opts.skip ?? 0,
      status: opts.status,
      group_id: opts.groupId,
    },
    auth: true,
  })
}

/** 写作页「加载更多」的下一页查询；已加载完（或没有下一页）返回 null */
export function nextMyPostsPage(request: {
  status: 'published' | 'draft'
  groupId?: string
  loaded: number
  total: number
}): MyPostsQuery | null {
  if (request.loaded >= request.total) return null
  return {
    status: request.status,
    groupId: request.groupId,
    skip: request.loaded,
    limit: MY_POSTS_PAGE_SIZE,
  }
}

/** 把分页取回的一页列表项按 id 去重追加（加载更多 / 作者页累加共用） */
export function appendUniquePosts<T extends { id: string }>(existing: T[], incoming: T[]): T[] {
  const seen = new Set(existing.map((item) => item.id))
  const next = existing.slice()
  for (const item of incoming) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    next.push(item)
  }
  return next
}

/** 新建文章（`POST /api/posts/`，需要登录）。`status` 传 `draft` 或 `published` */
export async function createPost(body: PostCreatePayload): Promise<Post> {
  return postJson<Post>('/posts/', body, { auth: true })
}

/**
 * 更新文章（`PUT /api/posts/{post_id}`，需要登录）。
 *
 * **发布 = 一次更新**：契约另有 `POST /api/posts/{id}/publish`，但后端在
 * `PUT` 里已经处理了「draft → published 时补 `published_at`」（`routers/posts.py:553`），
 * 所以正文改动与状态切换能合成一次请求 —— 旧前端就是这么做的，不为了用新端点
 * 把一次保存拆成两次往返。
 */
export async function updatePost(id: string, body: PostUpdatePayload): Promise<Post> {
  return request<Post>(apiPath('/posts/{post_id}', { post_id: id }), {
    method: 'PUT',
    body,
    auth: true,
  })
}

/** 删除文章（`DELETE /api/posts/{post_id}`，需要登录；后端 204 无响应体） */
export async function deletePost(id: string): Promise<void> {
  await request<void>(apiPath('/posts/{post_id}', { post_id: id }), { method: 'DELETE', auth: true })
}

