import { getJson } from './client'
import type { components } from './schema'

/**
 * 搜索接口（契约驱动）。
 *
 * `searchPosts` 给暂停菜单的「找文章并打开」用（只取文章 6 条）；
 * `searchAll` 给独立搜索页 `/search` 用（五类结果 + 分页）。
 * 返回类型直接取自生成的契约 —— 后端改了字段这里就编译不过，
 * 这是选 openapi-typescript 的全部意义（样机里是手写的 `any`）。
 */
export type SearchPostHit = components['schemas']['SearchPostItem']
export type SearchResult = components['schemas']['SearchResult']
export type SearchType = 'all' | 'posts' | 'comments' | 'users' | 'tags' | 'groups'

export const SEARCH_TYPES: readonly { id: SearchType; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'posts', label: '文章' },
  { id: 'comments', label: '评论' },
  { id: 'users', label: '用户' },
  { id: 'tags', label: '标签' },
  { id: 'groups', label: '分组' },
]

export const SEARCH_PAGE_SIZE = 20
export const SEARCH_QUERY_MAX = 100

/** 全文搜索文章。查询串为空时直接返回空数组，不发请求 */
export async function searchPosts(query: string, limit = 6): Promise<SearchPostHit[]> {
  const keyword = query.trim()
  if (!keyword) return []

  const result = await getJson<SearchResult>('/search/', {
    query: { q: keyword, type: 'posts', limit },
  })

  return result.posts ?? []
}

/** 全文搜索（全部 / 按类型）。空查询直接返回空结果，不发请求（后端 q 必填） */
export async function searchAll(
  query: string,
  opts: { type?: SearchType; limit?: number; offset?: number } = {},
): Promise<SearchResult> {
  const keyword = query.trim()
  if (!keyword) return { total: 0, posts: [], tags: [], users: [], groups: [], comments: [] }

  return getJson<SearchResult>('/search/', {
    query: {
      q: keyword,
      type: opts.type ?? 'all',
      limit: opts.limit ?? SEARCH_PAGE_SIZE,
      offset: opts.offset ?? 0,
    },
  })
}

/** URL 里的 `type` 归一：未知值回退 `all` */
export function normalizeSearchType(raw: unknown): SearchType {
  const value = typeof raw === 'string' ? raw : ''
  return SEARCH_TYPES.some((item) => item.id === value) ? (value as SearchType) : 'all'
}

/** URL 里的 `q` 归一：非字符串 / 空白都当空查询 */
export function normalizeSearchQuery(raw: unknown): string {
  if (typeof raw !== 'string') return ''
  return raw.trim()
}

/** URL 里的 `page` 归一：不是 >=1 的整数就回第 1 页 */
export function normalizeSearchPage(raw: unknown): number {
  const n = Number(raw)
  return Number.isInteger(n) && n >= 1 ? n : 1
}

/** 总页数（至少 1 页；total 来自后端 `SearchResult.total`） */
export function searchPageCount(total: number, pageSize = SEARCH_PAGE_SIZE): number {
  if (!Number.isFinite(total) || total <= 0) return 1
  return Math.max(1, Math.ceil(total / Math.max(1, pageSize)))
}

/**
 * 文章在 URL 里的 key。
 * 实现已按架构 §16.2 搬到 `api/format.ts`（数据层只留一份），这里转出以保持
 * `machine/PauseMenu.vue` 等既有 import 不变。
 */
export { postKey } from './format'
