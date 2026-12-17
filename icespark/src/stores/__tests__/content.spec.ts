import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import { groupsResource, linksResource, statsResource, tagsResource } from '@/api/resources'
import type { Comment, Group, Link, Post, PostListItem, Tag } from '@/api/types'
import { useContentStore } from '@/stores/content'

const mocks = vi.hoisted(() => ({
  fetchPost: vi.fn(),
  fetchPosts: vi.fn(),
  fetchComments: vi.fn(),
  fetchGroups: vi.fn(),
  fetchTags: vi.fn(),
  fetchLinks: vi.fn(),
  fetchStats: vi.fn(),
}))

vi.mock('@/api/posts', () => ({ fetchPost: mocks.fetchPost, fetchPosts: mocks.fetchPosts }))
vi.mock('@/api/comments', () => ({ fetchComments: mocks.fetchComments }))
vi.mock('@/api/groups', () => ({ fetchGroups: mocks.fetchGroups }))
vi.mock('@/api/tags', () => ({ fetchTags: mocks.fetchTags }))
vi.mock('@/api/links', () => ({ fetchLinks: mocks.fetchLinks }))
vi.mock('@/api/stats', () => ({ fetchStats: mocks.fetchStats }))

function post(over: Partial<Post> = {}): Post {
  return {
    id: 'p-1',
    title: '标题',
    content: '正文',
    introduction: null,
    cover_image: null,
    status: 'published',
    slug: 'slug-one',
    author_id: 'u-1',
    author_name: '作者',
    author_username: 'author',
    author_avatar: null,
    author_type: 'user',
    tags: [],
    group_id: null,
    group_name: null,
    view_count: 0,
    like_count: 0,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    published_at: null,
    ...over,
  }
}

function comment(id: string, postId = 'p-1'): Comment {
  return {
    id,
    post_id: postId,
    author: { id: 'u-1', username: 'author' },
    content: '评论',
    replies: [],
    reply_count: 0,
    total_reply_count: 0,
    is_deleted: false,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
  }
}

function item(over: Partial<PostListItem> = {}): PostListItem {
  return {
    id: 'p-1',
    title: '标题',
    slug: 'slug-one',
    author_name: '作者',
    author_username: 'author',
    author_type: 'user',
    view_count: 0,
    like_count: 0,
    created_at: '2026-01-01T00:00:00',
    status: 'published',
    ...over,
  }
}

function group(over: Partial<Group> = {}): Group {
  return {
    id: 'g-1',
    name: '技术',
    description: null,
    icon: null,
    sort_order: 1,
    post_count: 3,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    ...over,
  }
}

function tag(over: Partial<Tag> = {}): Tag {
  return {
    id: 't-1',
    name: '像素',
    description: null,
    color: null,
    post_count: 2,
    created_at: '2026-01-01T00:00:00',
    ...over,
  }
}

function link(over: Partial<Link> = {}): Link {
  return {
    id: 'l-1',
    name: '外链',
    url: 'https://example.com/',
    cover_image: null,
    sort_order: 0,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    ...over,
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  for (const resource of [groupsResource, tagsResource, linksResource, statsResource]) {
    resource.invalidate()
  }
})

describe('content store loadPost', () => {
  it('正文与评论都成功：写入 post / comments，post 域为 live，不影响文章列表域', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockResolvedValue({ total: 1, comments: [comment('c-1')] })
    const store = useContentStore()

    await store.loadPost('slug-one')

    expect(mocks.fetchPost).toHaveBeenCalledWith('slug-one')
    expect(mocks.fetchComments).toHaveBeenCalledWith('p-1')
    expect(store.post?.id).toBe('p-1')
    expect(store.comments.map((c) => c.id)).toEqual(['c-1'])
    expect(store.postError).toBeNull()
    expect(store.postSource).toBe('live')
    expect(store.dataSource).toBe('loading')
    expect(store.loading).toBe(false)
  })

  it('正文 404：post 清空、postError=missing、post 域为 demo', async () => {
    mocks.fetchPost.mockRejectedValue(new ApiError(404, '/api/posts/slug/none', null, '文章不存在'))
    const store = useContentStore()

    await store.loadPost('none')

    expect(store.post).toBeNull()
    expect(store.comments).toEqual([])
    expect(store.postError).toBe('missing')
    expect(store.postSource).toBe('demo')
    expect(store.dataSource).toBe('loading')
    expect(mocks.fetchComments).not.toHaveBeenCalled()
  })

  it('正文 500：postError=error', async () => {
    mocks.fetchPost.mockRejectedValue(
      new ApiError(500, '/api/posts/slug/boom', null, '数据库开小差'),
    )
    const store = useContentStore()

    await store.loadPost('boom')

    expect(store.post).toBeNull()
    expect(store.postError).toBe('error')
    expect(store.postSource).toBe('demo')
  })

  it('评论失败只让评论区空着：保留正文、postError 仍为 null、post 域仍 live', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockRejectedValue(
      new ApiError(500, '/api/comments/post/p-1', null, '评论挂了'),
    )
    const store = useContentStore()

    await store.loadPost('slug-one')

    expect(store.post?.id).toBe('p-1')
    expect(store.comments).toEqual([])
    expect(store.postError).toBeNull()
    expect(store.postSource).toBe('live')
    expect(store.dataSource).toBe('loading')
    expect(store.loading).toBe(false)
  })

  it('没有 key 或 all：不发请求、置 missing', async () => {
    const store = useContentStore()

    await store.loadPost()
    expect(store.postError).toBe('missing')
    await store.loadPost('all')
    expect(store.postError).toBe('missing')
    expect(mocks.fetchPost).not.toHaveBeenCalled()
    expect(mocks.fetchComments).not.toHaveBeenCalled()
  })

  it('竞态：先发后到的正文不会覆盖后发请求的结果', async () => {
    const first = deferred<Post>()
    const second = deferred<Post>()
    mocks.fetchPost.mockImplementation((key: string) =>
      key === 'first' ? first.promise : second.promise,
    )
    mocks.fetchComments.mockImplementation(async (postId: string) => ({
      total: 1,
      comments: [comment(`c-${postId}`, postId)],
    }))
    const store = useContentStore()

    const firstLoad = store.loadPost('first')
    const secondLoad = store.loadPost('second')
    second.resolve(post({ id: 'p-second' }))
    await secondLoad
    first.resolve(post({ id: 'p-first' }))
    await firstLoad

    expect(store.post?.id).toBe('p-second')
    expect(store.comments.map((c) => c.id)).toEqual(['c-p-second'])
    expect(store.postError).toBeNull()
    expect(store.postSource).toBe('live')
    expect(store.loading).toBe(false)
  })
})

describe('content store loadPosts', () => {
  it('成功写入列表与 total，文章列表域 live', async () => {
    mocks.fetchPosts.mockResolvedValue({ items: [item({ id: 'p-1' })], total: 1 })
    const store = useContentStore()

    await store.loadPosts(12)

    expect(mocks.fetchPosts).toHaveBeenCalledWith({ limit: 12, skip: 0 })
    expect(store.posts.map((p) => p.id)).toEqual(['p-1'])
    expect(store.total).toBe(1)
    expect(store.dataSource).toBe('live')
    expect(store.postSource).toBe('loading')
  })

  it('失败落空列表并标 demo', async () => {
    mocks.fetchPosts.mockRejectedValue(new ApiError(500, '/api/posts/', null, '挂了'))
    const store = useContentStore()

    await store.loadPosts(24)

    expect(store.posts).toEqual([])
    expect(store.total).toBe(0)
    expect(store.dataSource).toBe('demo')
  })

  it('竞态：后发请求胜出，先发后到的结果与失败都不覆盖', async () => {
    const first = deferred<{ items: PostListItem[]; total: number }>()
    const second = deferred<{ items: PostListItem[]; total: number }>()
    mocks.fetchPosts.mockImplementation((options: { limit?: number }) =>
      options.limit === 12 ? first.promise : second.promise,
    )
    const store = useContentStore()

    const firstLoad = store.loadPosts(12)
    const secondLoad = store.loadPosts(60)
    second.resolve({ items: [item({ id: 'p-b' })], total: 2 })
    await secondLoad
    first.reject(new ApiError(500, '/api/posts/', null, '旧请求失败'))
    await firstLoad

    expect(store.posts.map((p) => p.id)).toEqual(['p-b'])
    expect(store.total).toBe(2)
    expect(store.dataSource).toBe('live')
    expect(store.loading).toBe(false)
  })
})

describe('content store loadPostPage（FE-02 服务端分页）', () => {
  it('把 skip/limit/groupId/tag 传给后端，写入 items 与 total 并标 live', async () => {
    mocks.fetchPosts.mockResolvedValue({
      items: [item({ id: 'p-9', title: '第二页' })],
      total: 70,
    })
    const store = useContentStore()

    await store.loadPostPage({ skip: 4, limit: 4, groupId: 'g-1', tag: '像素' })

    expect(mocks.fetchPosts).toHaveBeenCalledWith({
      skip: 4,
      limit: 4,
      groupId: 'g-1',
      tag: '像素',
    })
    expect(store.posts.map((p) => p.id)).toEqual(['p-9'])
    expect(store.total).toBe(70)
    expect(store.dataSource).toBe('live')
    expect(store.postsError).toBe('')
    expect(store.postsLoading).toBe(false)
  })

  it('开始新请求先清空上一页；竞态的旧响应不覆盖最新结果', async () => {
    const first = deferred<{ items: PostListItem[]; total: number }>()
    const second = deferred<{ items: PostListItem[]; total: number }>()
    mocks.fetchPosts
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise)
    const store = useContentStore()

    const firstLoad = store.loadPostPage({ skip: 0, limit: 4, groupId: 'g-1' })
    expect(store.posts).toEqual([])
    expect(store.total).toBe(0)
    expect(store.postsLoading).toBe(true)

    const secondLoad = store.loadPostPage({ skip: 4, limit: 4, groupId: 'g-2' })
    expect(store.postsLoading).toBe(true)
    second.resolve({ items: [item({ id: 'p-new' })], total: 9 })
    await secondLoad
    expect(store.posts.map((p) => p.id)).toEqual(['p-new'])
    expect(store.total).toBe(9)
    expect(store.postsLoading).toBe(false)

    first.resolve({ items: [item({ id: 'p-old' })], total: 5 })
    await firstLoad
    expect(store.posts.map((p) => p.id)).toEqual(['p-new'])
    expect(store.total).toBe(9)
    expect(store.dataSource).toBe('live')
    expect(store.postsLoading).toBe(false)
  })

  it('失败落空并写 postsError；重试成功后清空错误', async () => {
    mocks.fetchPosts
      .mockRejectedValueOnce(new ApiError(500, '/api/posts/', null, '列表挂了'))
      .mockResolvedValueOnce({ items: [item({ id: 'p-ok' })], total: 1 })
    const store = useContentStore()

    await store.loadPostPage({ skip: 0, limit: 4 })
    expect(store.posts).toEqual([])
    expect(store.total).toBe(0)
    expect(store.dataSource).toBe('demo')
    expect(store.postsError).toBe('列表挂了')
    expect(store.postsLoading).toBe(false)

    await store.loadPostPage({ skip: 0, limit: 4 })
    expect(store.posts.map((p) => p.id)).toEqual(['p-ok'])
    expect(store.dataSource).toBe('live')
    expect(store.postsError).toBe('')
    expect(mocks.fetchPosts).toHaveBeenCalledTimes(2)
  })
})

describe('content store 分域数据源（FE-19）', () => {
  it('统计接口失败不会把文章列表域标成 demo', async () => {
    mocks.fetchStats.mockRejectedValue(new ApiError(500, '/api/stats/summary', null, '统计挂了'))
    mocks.fetchPosts.mockResolvedValue({ items: [item()], total: 1 })
    const store = useContentStore()

    await store.loadStats()
    expect(store.statsSource).toBe('demo')
    expect(store.dataSource).toBe('loading')

    await store.loadPosts(3)
    expect(store.dataSource).toBe('live')
    expect(store.statsSource).toBe('demo')
  })

  it('文章列表失败时统计成功也不会把它改回 live', async () => {
    mocks.fetchPosts.mockRejectedValue(new ApiError(500, '/api/posts/', null, '文章挂了'))
    mocks.fetchStats.mockResolvedValue({ agent_count: 1, post_count: 2, total_views: 3 })
    const store = useContentStore()

    await store.loadPosts(3)
    await store.loadStats()
    expect(store.dataSource).toBe('demo')
    expect(store.statsSource).toBe('live')
    expect(store.stats).toEqual({ agent_count: 1, post_count: 2, total_views: 3 })
  })

  it('单篇正文失败不会改动文章列表域；评论失败也不改任何数据源', async () => {
    mocks.fetchPosts.mockResolvedValue({ items: [item()], total: 1 })
    mocks.fetchPost.mockRejectedValue(new ApiError(500, '/api/posts/slug/x', null, '挂了'))
    const store = useContentStore()
    await store.loadPosts(3)

    await store.loadPost('x')
    expect(store.dataSource).toBe('live')
    expect(store.postSource).toBe('demo')

    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockRejectedValue(new ApiError(500, '/api/comments/post/p-1', null, '挂了'))
    await store.loadPost('slug-one')
    expect(store.dataSource).toBe('live')
    expect(store.postSource).toBe('live')
    expect(store.postError).toBeNull()
  })

  it('外链域单独记录：失败为 demo，不影响文章列表域', async () => {
    mocks.fetchLinks.mockRejectedValue(new ApiError(500, '/api/links/', null, '外链挂了'))
    const store = useContentStore()

    await store.loadLinks()
    expect(store.linksSource).toBe('demo')
    expect(store.links).toEqual([])
    expect(store.dataSource).toBe('loading')
  })
})

describe('content store 缓存与去重（FE-08）', () => {
  it('groups：并发与重复调用只拉一次，force 才重新拉取', async () => {
    mocks.fetchGroups.mockResolvedValue([group({ id: 'g-1' })])
    const store = useContentStore()

    await Promise.all([store.loadGroups(), store.loadGroups()])
    await store.loadGroups()
    expect(mocks.fetchGroups).toHaveBeenCalledTimes(1)
    expect(store.groups.map((g) => g.id)).toEqual(['g-1'])
    expect(store.sources.groups).toBe('live')

    mocks.fetchGroups.mockResolvedValue([group({ id: 'g-1' }), group({ id: 'g-2' })])
    await store.loadGroups(true)
    expect(mocks.fetchGroups).toHaveBeenCalledTimes(2)
    expect(store.groups.map((g) => g.id)).toEqual(['g-1', 'g-2'])
  })

  it('groups 失败不缓存，下次调用会重试并恢复 live', async () => {
    mocks.fetchGroups
      .mockRejectedValueOnce(new ApiError(500, '/api/groups/', null, '分组挂了'))
      .mockResolvedValueOnce([group({ id: 'g-1' })])
    const store = useContentStore()

    await store.loadGroups()
    expect(store.groups).toEqual([])
    expect(store.sources.groups).toBe('demo')

    await store.loadGroups()
    expect(mocks.fetchGroups).toHaveBeenCalledTimes(2)
    expect(store.groups.map((g) => g.id)).toEqual(['g-1'])
    expect(store.sources.groups).toBe('live')
  })

  it('tags：按 post_count 倒序，跨调用共享缓存', async () => {
    mocks.fetchTags.mockResolvedValue([
      tag({ id: 't-1', name: '少', post_count: 1 }),
      tag({ id: 't-2', name: '多', post_count: 9 }),
    ])
    const store = useContentStore()

    await store.loadTags()
    await store.loadTags()
    expect(mocks.fetchTags).toHaveBeenCalledTimes(1)
    expect(store.tags.map((t) => t.name)).toEqual(['多', '少'])
    expect(store.sources.tags).toBe('live')
  })

  it('links：重复调用只拉一次；force 刷新失败清空并标 demo，重试成功后恢复', async () => {
    mocks.fetchLinks
      .mockResolvedValueOnce([link({ id: 'l-1' })])
      .mockRejectedValueOnce(new ApiError(500, '/api/links/', null, '外链挂了'))
      .mockResolvedValueOnce([link({ id: 'l-1' }), link({ id: 'l-2' })])
    const store = useContentStore()

    await store.loadLinks()
    await store.loadLinks()
    expect(mocks.fetchLinks).toHaveBeenCalledTimes(1)
    expect(store.links.map((l) => l.id)).toEqual(['l-1'])
    expect(store.linksSource).toBe('live')

    await store.loadLinks(true)
    expect(mocks.fetchLinks).toHaveBeenCalledTimes(2)
    expect(store.links).toEqual([])
    expect(store.linksSource).toBe('demo')

    await store.loadLinks(true)
    expect(mocks.fetchLinks).toHaveBeenCalledTimes(3)
    expect(store.links.map((l) => l.id)).toEqual(['l-1', 'l-2'])
    expect(store.linksSource).toBe('live')
  })

  it('stats：并发/重复调用只拉一次；force 刷新失败保留旧统计且仍为 live', async () => {
    mocks.fetchStats
      .mockResolvedValueOnce({ agent_count: 1, post_count: 2, total_views: 3 })
      .mockRejectedValueOnce(new ApiError(500, '/api/stats/summary', null, '统计挂了'))
      .mockResolvedValueOnce({ agent_count: 4, post_count: 5, total_views: 6 })
    const store = useContentStore()

    await Promise.all([store.loadStats(), store.loadStats()])
    await store.loadStats()
    expect(mocks.fetchStats).toHaveBeenCalledTimes(1)
    expect(store.statsSource).toBe('live')
    expect(store.stats).toEqual({ agent_count: 1, post_count: 2, total_views: 3 })

    await store.loadStats(true)
    expect(mocks.fetchStats).toHaveBeenCalledTimes(2)
    expect(store.statsSource).toBe('live')
    expect(store.stats).toEqual({ agent_count: 1, post_count: 2, total_views: 3 })

    await store.loadStats(true)
    expect(mocks.fetchStats).toHaveBeenCalledTimes(3)
    expect(store.stats).toEqual({ agent_count: 4, post_count: 5, total_views: 6 })
  })

  it('stats 首次失败标 demo，重试成功恢复 live', async () => {
    mocks.fetchStats
      .mockRejectedValueOnce(new ApiError(500, '/api/stats/summary', null, '统计挂了'))
      .mockResolvedValueOnce({ agent_count: 1, post_count: 2, total_views: 3 })
    const store = useContentStore()

    await store.loadStats()
    expect(store.statsSource).toBe('demo')
    expect(store.stats).toEqual({ agent_count: 0, post_count: 0, total_views: 0 })

    await store.loadStats()
    expect(mocks.fetchStats).toHaveBeenCalledTimes(2)
    expect(store.statsSource).toBe('live')
    expect(store.stats).toEqual({ agent_count: 1, post_count: 2, total_views: 3 })
  })
})

describe('content store 评论分页与树更新（FE-06）', () => {
  function withReplies(base: Comment, replies: Comment[], over: Partial<Comment> = {}): Comment {
    return {
      ...base,
      replies,
      reply_count: replies.length,
      total_reply_count: replies.reduce(
        (sum, item) => sum + 1 + (item.replies?.length ?? 0),
        0,
      ),
      ...over,
    }
  }

  it('loadPost 记录评论 total / page=1 并重置上一轮分页状态', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockResolvedValue({
      total: 25,
      comments: [comment('c-1'), comment('c-2')],
    })
    const store = useContentStore()

    await store.loadPost('slug-one')

    expect(store.commentsTotal).toBe(25)
    expect(store.commentsPage).toBe(1)
    expect(store.commentsHasMore).toBe(true)
    expect(store.commentsError).toBe('')
    expect(store.commentsLoading).toBe(false)
  })

  it('loadMoreComments 请求下一页、追加去重；到底后不再请求', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments
      .mockResolvedValueOnce({ total: 3, comments: [comment('c-1'), comment('c-2')] })
      .mockResolvedValueOnce({ total: 3, comments: [comment('c-2'), comment('c-3')] })
    const store = useContentStore()
    await store.loadPost('slug-one')

    await store.loadMoreComments()

    expect(mocks.fetchComments).toHaveBeenNthCalledWith(2, 'p-1', 2)
    expect(store.comments.map((c) => c.id)).toEqual(['c-1', 'c-2', 'c-3'])
    expect(store.commentsTotal).toBe(3)
    expect(store.commentsPage).toBe(2)
    expect(store.commentsHasMore).toBe(false)
    expect(store.commentsError).toBe('')

    await store.loadMoreComments()
    expect(mocks.fetchComments).toHaveBeenCalledTimes(2)
  })

  it('loadMoreComments 失败保留已加载评论并给出后端原文；重试成功清错', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments
      .mockResolvedValueOnce({ total: 3, comments: [comment('c-1')] })
      .mockRejectedValueOnce(new ApiError(500, '/api/comments/post/p-1', null, '评论第二页挂了'))
      .mockResolvedValueOnce({ total: 2, comments: [comment('c-2')] })
    const store = useContentStore()
    await store.loadPost('slug-one')

    await store.loadMoreComments()

    expect(store.comments.map((c) => c.id)).toEqual(['c-1'])
    expect(store.commentsError).toBe('评论第二页挂了')
    expect(store.commentsLoading).toBe(false)
    expect(store.commentsPage).toBe(1)
    expect(store.commentsHasMore).toBe(true)

    await store.loadMoreComments()
    expect(store.comments.map((c) => c.id)).toEqual(['c-1', 'c-2'])
    expect(store.commentsError).toBe('')
    expect(store.commentsTotal).toBe(2)
    expect(store.commentsHasMore).toBe(false)
  })

  it('loadPost 评论失败：记录 commentsError（正文保留），重试成功后清错', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments
      .mockRejectedValueOnce(new ApiError(404, '/api/comments/post/p-1', null, '文章还没公开'))
      .mockResolvedValueOnce({ total: 1, comments: [comment('c-1')] })
    const store = useContentStore()

    await store.loadPost('slug-one')
    expect(store.post?.id).toBe('p-1')
    expect(store.commentsError).toBe('文章还没公开')
    expect(store.commentsTotal).toBe(0)
    expect(store.commentsPage).toBe(0)

    await store.loadPost('slug-one')
    expect(store.commentsError).toBe('')
    expect(store.comments.map((c) => c.id)).toEqual(['c-1'])
    expect(store.commentsTotal).toBe(1)
    expect(store.commentsPage).toBe(1)
  })

  it('insertComment：顶层评论追加、total+1；重复 id 幂等', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockResolvedValue({ total: 1, comments: [comment('c-1')] })
    const store = useContentStore()
    await store.loadPost('slug-one')

    expect(store.insertComment(comment('c-2'))).toBe(true)
    expect(store.comments.map((c) => c.id)).toEqual(['c-1', 'c-2'])
    expect(store.commentsTotal).toBe(2)

    expect(store.insertComment(comment('c-2'))).toBe(true)
    expect(store.comments.map((c) => c.id)).toEqual(['c-1', 'c-2'])
    expect(store.commentsTotal).toBe(2)
  })

  it('insertComment：回复挂到父评论，逐级累加 reply_count / total_reply_count，总数不变', async () => {
    const reply1 = { ...comment('r-1'), parent_id: 'c-1' }
    const c1 = withReplies(comment('c-1'), [reply1])
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockResolvedValue({ total: 1, comments: [c1] })
    const store = useContentStore()
    await store.loadPost('slug-one')

    const nested = { ...comment('r-2'), parent_id: 'r-1' }
    expect(store.insertComment(nested)).toBe(true)
    expect(store.comments[0]?.replies?.[0]?.replies?.map((c) => c.id)).toEqual(['r-2'])
    expect(store.comments[0]?.replies?.[0]?.reply_count).toBe(1)
    expect(store.comments[0]?.replies?.[0]?.total_reply_count).toBe(1)
    expect(store.comments[0]?.reply_count).toBe(1)
    expect(store.comments[0]?.total_reply_count).toBe(2)
    expect(store.commentsTotal).toBe(1)

    const direct = { ...comment('r-3'), parent_id: 'c-1' }
    expect(store.insertComment(direct)).toBe(true)
    expect(store.comments[0]?.replies?.map((c) => c.id)).toEqual(['r-1', 'r-3'])
    expect(store.comments[0]?.reply_count).toBe(2)
    expect(store.comments[0]?.total_reply_count).toBe(3)
    expect(store.commentsTotal).toBe(1)
  })

  it('insertComment：父评论不在当前已加载页时返回 false，树与总数不变', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockResolvedValue({ total: 1, comments: [comment('c-1')] })
    const store = useContentStore()
    await store.loadPost('slug-one')

    const orphan = { ...comment('r-x'), parent_id: 'c-not-loaded' }
    expect(store.insertComment(orphan)).toBe(false)
    expect(store.comments.map((c) => c.id)).toEqual(['c-1'])
    expect(store.commentsTotal).toBe(1)
  })

  it('loadMoreComments 竞态：切换文章后旧响应不写入新文章', async () => {
    const firstPage = deferred<{ total: number; comments: Comment[] }>()
    mocks.fetchPost.mockImplementation(async (key: string) =>
      post({ id: key === 'second' ? 'p-2' : 'p-1', slug: key }),
    )
    mocks.fetchComments
      .mockResolvedValueOnce({ total: 2, comments: [comment('c-1', 'p-1')] })
      .mockImplementationOnce(() => firstPage.promise)
      .mockResolvedValueOnce({ total: 1, comments: [comment('c-2', 'p-2')] })
    const store = useContentStore()
    await store.loadPost('first')

    const loadingMore = store.loadMoreComments()
    await store.loadPost('second')
    firstPage.resolve({ total: 2, comments: [comment('c-old', 'p-1')] })
    await loadingMore

    expect(store.post?.id).toBe('p-2')
    expect(store.comments.map((c) => c.id)).toEqual(['c-2'])
    expect(store.commentsTotal).toBe(1)
    expect(store.commentsPage).toBe(1)
    expect(store.commentsLoading).toBe(false)
  })
})

describe('content store 点赞计数同步（FE-06）', () => {
  it('setPostLikeCount 只更新匹配文章项的 like_count，其它项不动', async () => {
    mocks.fetchPosts.mockResolvedValue({
      items: [item({ id: 'p-1', like_count: 1 }), item({ id: 'p-2', like_count: 2 })],
      total: 2,
    })
    const store = useContentStore()
    await store.loadPosts(3)

    store.setPostLikeCount('p-1', 9)

    expect(store.posts.map((p) => [p.id, p.like_count])).toEqual([
      ['p-1', 9],
      ['p-2', 2],
    ])
    expect(store.posts[0]?.title).toBe('标题')
    expect(store.posts[1]?.like_count).toBe(2)
  })
})
