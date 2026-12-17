import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import {
  normalizeSearchPage,
  normalizeSearchQuery,
  normalizeSearchType,
  searchAll,
  searchPageCount,
  searchPosts,
  SEARCH_PAGE_SIZE,
  SEARCH_QUERY_MAX,
} from '@/api/search'

interface FakeResponse {
  status: number
  ok: boolean
  text: () => Promise<string>
  headers: { get: (name: string) => string | null }
}

function fakeResponse(status: number, body?: unknown): FakeResponse {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null),
    },
  }
}

function stubFetch(...responses: FakeResponse[]) {
  const fetchMock = vi.fn()
  for (const response of responses) fetchMock.mockResolvedValueOnce(response)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  vi.stubGlobal('localStorage', {
    getItem: () => null,
    setItem: () => undefined,
    removeItem: () => undefined,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('search api', () => {
  it('searchAll 默认参数：q / type=all / limit=20 / offset=0', async () => {
    const payload = { total: 1, posts: [{ id: 'p-1', title: '像素' }] }
    const fetchMock = stubFetch(fakeResponse(200, payload))

    await expect(searchAll(' 像素 ')).resolves.toEqual(payload)

    const url = new URL(String(fetchMock.mock.calls[0]?.[0]), 'http://example.test')
    expect(url.pathname).toBe('/api/search/')
    expect(url.searchParams.get('q')).toBe('像素')
    expect(url.searchParams.get('type')).toBe('all')
    expect(url.searchParams.get('limit')).toBe(String(SEARCH_PAGE_SIZE))
    expect(url.searchParams.get('offset')).toBe('0')
  })

  it('searchAll 支持类型与分页偏移', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { total: 45, comments: [] }))

    await searchAll('hello', { type: 'comments', limit: 20, offset: 40 })

    const url = new URL(String(fetchMock.mock.calls[0]?.[0]), 'http://example.test')
    expect(url.searchParams.get('q')).toBe('hello')
    expect(url.searchParams.get('type')).toBe('comments')
    expect(url.searchParams.get('offset')).toBe('40')
  })

  it('空查询不发请求，直接返回空结果', async () => {
    const fetchMock = stubFetch()

    await expect(searchAll('   ')).resolves.toEqual({
      total: 0,
      posts: [],
      tags: [],
      users: [],
      groups: [],
      comments: [],
    })
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('searchPosts 仍只搜文章、limit=6（暂停菜单速查口径不变）', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { total: 1, posts: [{ id: 'p-1' }] }))

    await expect(searchPosts(' 像素 ', 6)).resolves.toEqual([{ id: 'p-1' }])
    const url = new URL(String(fetchMock.mock.calls[0]?.[0]), 'http://example.test')
    expect(url.searchParams.get('q')).toBe('像素')
    expect(url.searchParams.get('type')).toBe('posts')
    expect(url.searchParams.get('limit')).toBe('6')

    await expect(searchPosts('  ')).resolves.toEqual([])
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('搜索失败原样抛 ApiError（含后端 detail）', async () => {
    stubFetch(fakeResponse(500, { detail: '搜索暂时不可用' }))
    const error = await searchAll('abc').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 500, message: '搜索暂时不可用' })
  })
})

describe('搜索 URL 归一与分页计算', () => {
  it('normalizeSearchType：合法值保留，未知 / 非字符串回退 all', () => {
    expect(normalizeSearchType('posts')).toBe('posts')
    expect(normalizeSearchType('comments')).toBe('comments')
    expect(normalizeSearchType('users')).toBe('users')
    expect(normalizeSearchType('tags')).toBe('tags')
    expect(normalizeSearchType('groups')).toBe('groups')
    expect(normalizeSearchType('all')).toBe('all')
    expect(normalizeSearchType('bogus')).toBe('all')
    expect(normalizeSearchType(undefined)).toBe('all')
    expect(normalizeSearchType(['posts'])).toBe('all')
  })

  it('normalizeSearchQuery：trim 后返回；非字符串当空查询', () => {
    expect(normalizeSearchQuery('  像素  ')).toBe('像素')
    expect(normalizeSearchQuery('')).toBe('')
    expect(normalizeSearchQuery(undefined)).toBe('')
    expect(normalizeSearchQuery(['a'])).toBe('')
  })

  it('normalizeSearchPage：合法正整数保留，其余回第 1 页', () => {
    expect(normalizeSearchPage('2')).toBe(2)
    expect(normalizeSearchPage(3)).toBe(3)
    expect(normalizeSearchPage('0')).toBe(1)
    expect(normalizeSearchPage('-2')).toBe(1)
    expect(normalizeSearchPage('1.5')).toBe(1)
    expect(normalizeSearchPage('abc')).toBe(1)
    expect(normalizeSearchPage(undefined)).toBe(1)
  })

  it('searchPageCount：至少 1 页，按 pageSize 向上取整', () => {
    expect(searchPageCount(0)).toBe(1)
    expect(searchPageCount(-5)).toBe(1)
    expect(searchPageCount(Number.NaN)).toBe(1)
    expect(searchPageCount(1)).toBe(1)
    expect(searchPageCount(SEARCH_PAGE_SIZE)).toBe(1)
    expect(searchPageCount(SEARCH_PAGE_SIZE + 1)).toBe(2)
    expect(searchPageCount(SEARCH_PAGE_SIZE * 2)).toBe(2)
    expect(searchPageCount(SEARCH_PAGE_SIZE * 2 + 1, 20)).toBe(3)
  })

  it('关键词上限与后端一致（100 字）', () => {
    expect(SEARCH_QUERY_MAX).toBe(100)
  })
})
