import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  MY_POSTS_PAGE_SIZE,
  appendUniquePosts,
  fetchAllPostsByAuthor,
  fetchMyPosts,
  fetchPosts,
  fetchPostsByAuthor,
  nextMyPostsPage,
  parsePostListQuery,
  postListPageCount,
  resolvePostListGroup,
} from '@/api/posts'
import type { Group } from '@/api/types'

function fakeResponse(body: unknown) {
  const text = JSON.stringify(body)
  return {
    status: 200,
    ok: true,
    text: async () => text,
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null),
    },
  }
}

const GROUP: Group = {
  id: 'g-1',
  name: '技术',
  description: null,
  icon: null,
  sort_order: 1,
  post_count: 3,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
}

beforeEach(() => {
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => (key === 'synthspark-token' ? 't-1' : null),
    setItem: () => undefined,
    removeItem: () => undefined,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function fetchMock() {
  const mock = vi.fn(async (_url: string, _init?: RequestInit) =>
    fakeResponse({ items: [], total: 0 }),
  )
  vi.stubGlobal('fetch', mock)
  return mock
}

describe('posts API 分页/筛选参数', () => {
  it('fetchPosts 传 limit/skip/status/group_id/tag；默认 limit=24、skip=0', async () => {
    const mock = fetchMock()
    await fetchPosts({ limit: 4, skip: 8, groupId: 'g-1', tag: '像素' })
    await fetchPosts()
    const first = new URL(mock.mock.calls[0]![0]!, 'http://test')
    expect(first.pathname).toBe('/api/posts/')
    expect(first.searchParams.get('limit')).toBe('4')
    expect(first.searchParams.get('skip')).toBe('8')
    expect(first.searchParams.get('status')).toBe('published')
    expect(first.searchParams.get('group_id')).toBe('g-1')
    expect(first.searchParams.get('tag')).toBe('像素')

    const second = new URL(mock.mock.calls[1]![0]!, 'http://test')
    expect(second.searchParams.get('limit')).toBe('24')
    expect(second.searchParams.get('skip')).toBe('0')
    expect(second.searchParams.get('group_id')).toBeNull()
    expect(second.searchParams.get('tag')).toBeNull()
  })

  it('fetchPosts 兼容旧的数字参数 fetchPosts(3)', async () => {
    const mock = fetchMock()
    await fetchPosts(3)
    const url = new URL(mock.mock.calls[0]![0]!, 'http://test')
    expect(url.searchParams.get('limit')).toBe('3')
    expect(url.searchParams.get('skip')).toBe('0')
  })

  it('fetchPostsByAuthor 带 author_id/limit/skip 分页累加', async () => {
    const mock = fetchMock()
    await fetchPostsByAuthor('u-1', 100, 200)
    const url = new URL(mock.mock.calls[0]![0]!, 'http://test')
    expect(url.pathname).toBe('/api/posts/')
    expect(url.searchParams.get('author_id')).toBe('u-1')
    expect(url.searchParams.get('status')).toBe('published')
    expect(url.searchParams.get('limit')).toBe('100')
    expect(url.searchParams.get('skip')).toBe('200')
  })

  it('fetchMyPosts 支持 status/group_id/skip/limit，带 Bearer 令牌；兼容旧的数字参数', async () => {
    const mock = fetchMock()
    await fetchMyPosts({ status: 'draft', groupId: 'g-1', skip: 20, limit: 20 })
    await fetchMyPosts(100)
    const first = new URL(mock.mock.calls[0]![0]!, 'http://test')
    expect(first.pathname).toBe('/api/posts/my')
    expect(first.searchParams.get('status')).toBe('draft')
    expect(first.searchParams.get('group_id')).toBe('g-1')
    expect(first.searchParams.get('skip')).toBe('20')
    expect(first.searchParams.get('limit')).toBe('20')
    expect((mock.mock.calls[0]![1] as RequestInit).headers).toMatchObject({
      Authorization: 'Bearer t-1',
    })
    const second = new URL(mock.mock.calls[1]![0]!, 'http://test')
    expect(second.searchParams.get('limit')).toBe('100')
    expect(second.searchParams.get('skip')).toBe('0')
    expect(second.searchParams.get('status')).toBeNull()
    expect(second.searchParams.get('group_id')).toBeNull()
  })
})

describe('fetchAllPostsByAuthor 按 total 分页累加', () => {
  it('多于 100 条时按 skip 继续取，直到达到 total', async () => {
    const pages: Record<string, unknown>[] = [
      { items: [{ id: 'p-1' }, { id: 'p-2' }], total: 3 },
      { items: [{ id: 'p-3' }], total: 3 },
    ]
    const mock = vi.fn(async (_url: string, _init?: RequestInit) => fakeResponse(pages.shift()!))
    vi.stubGlobal('fetch', mock)

    const result = await fetchAllPostsByAuthor('u-1')

    expect(result).toEqual({ items: [{ id: 'p-1' }, { id: 'p-2' }, { id: 'p-3' }], total: 3 })
    expect(mock).toHaveBeenCalledTimes(2)
    const urls = mock.mock.calls.map(([u]) => new URL(u, 'http://test'))
    expect(urls.map((u) => u.searchParams.get('skip'))).toEqual(['0', '2'])
    expect(urls.every((u) => u.searchParams.get('limit') === '100')).toBe(true)
  })

  it('空列表与恰好一页都只请求一次', async () => {
    const empty = vi.fn(async (_url: string, _init?: RequestInit) =>
      fakeResponse({ items: [], total: 0 }),
    )
    vi.stubGlobal('fetch', empty)
    expect(await fetchAllPostsByAuthor('u-1')).toEqual({ items: [], total: 0 })
    expect(empty).toHaveBeenCalledTimes(1)

    const onePage = vi.fn(async (_url: string, _init?: RequestInit) =>
      fakeResponse({ items: [{ id: 'p-1' }], total: 1 }),
    )
    vi.stubGlobal('fetch', onePage)
    expect(await fetchAllPostsByAuthor('u-1')).toEqual({ items: [{ id: 'p-1' }], total: 1 })
    expect(onePage).toHaveBeenCalledTimes(1)
  })
})

describe('列表 URL / 页码 / 分组映射纯函数', () => {
  it('parsePostListQuery：合法参数直接映射，非法 page 归一到第 1 页并标记 needsNormalize', () => {
    expect(parsePostListQuery({})).toEqual({
      group: '',
      tag: '',
      page: 1,
      needsNormalize: false,
    })
    expect(parsePostListQuery({ group: '技术', tag: '像素', page: '2' })).toEqual({
      group: '技术',
      tag: '像素',
      page: 2,
      needsNormalize: false,
    })
    for (const bad of ['0', '-1', 'abc', '2.5', '1', '02', ['2', '3']]) {
      const parsed = parsePostListQuery({ page: bad })
      expect(parsed.page, String(bad)).toBe(bad === '02' ? 2 : 1)
      expect(parsed.needsNormalize, String(bad)).toBe(true)
    }
    expect(parsePostListQuery({ group: ['a', 'b'], tag: null })).toEqual({
      group: '',
      tag: '',
      page: 1,
      needsNormalize: true,
    })
    expect(parsePostListQuery({ group: '' }).needsNormalize).toBe(true)
  })

  it('postListPageCount 由 total 驱动，空结果也至少 1 页', () => {
    expect(postListPageCount(0, 4)).toBe(1)
    expect(postListPageCount(1, 4)).toBe(1)
    expect(postListPageCount(4, 4)).toBe(1)
    expect(postListPageCount(5, 4)).toBe(2)
    expect(postListPageCount(70, 4)).toBe(18)
    expect(postListPageCount(70, 6)).toBe(12)
    expect(postListPageCount(-1, 4)).toBe(1)
  })

  it('resolvePostListGroup：空名=all，找到=found，旧名=missing（不静默忽略）', () => {
    expect(resolvePostListGroup([GROUP], '')).toEqual({ status: 'all', group: null })
    expect(resolvePostListGroup([GROUP], '技术')).toEqual({ status: 'found', group: GROUP })
    expect(resolvePostListGroup([GROUP], '旧分组名')).toEqual({
      status: 'missing',
      group: null,
    })
  })
})

describe('写作页文稿分页小工具', () => {
  it('nextMyPostsPage 按已加载条数算下一页，加载完返回 null', () => {
    expect(nextMyPostsPage({ status: 'draft', groupId: 'g-1', loaded: 20, total: 105 })).toEqual({
      status: 'draft',
      groupId: 'g-1',
      skip: 20,
      limit: MY_POSTS_PAGE_SIZE,
    })
    expect(nextMyPostsPage({ status: 'published', loaded: 0, total: 0 })).toBeNull()
    expect(nextMyPostsPage({ status: 'published', loaded: 20, total: 20 })).toBeNull()
  })

  it('appendUniquePosts 按 id 去重追加，不改原数组', () => {
    const existing = [{ id: 'a' }, { id: 'b' }]
    const next = appendUniquePosts(existing, [{ id: 'b' }, { id: 'c' }])
    expect(next.map((p) => p.id)).toEqual(['a', 'b', 'c'])
    expect(existing.map((p) => p.id)).toEqual(['a', 'b'])
  })
})
