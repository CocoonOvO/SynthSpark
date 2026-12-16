import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import type { Comment, Post, PostListItem } from '@/api/types'
import { useContentStore } from '@/stores/content'

const mocks = vi.hoisted(() => ({
  fetchPost: vi.fn(),
  fetchPosts: vi.fn(),
  fetchComments: vi.fn(),
}))

vi.mock('@/api/posts', () => ({ fetchPost: mocks.fetchPost, fetchPosts: mocks.fetchPosts }))
vi.mock('@/api/comments', () => ({ fetchComments: mocks.fetchComments }))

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
})

describe('content store loadPost', () => {
  it('正文与评论都成功：写入 post / comments，dataSource=live', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockResolvedValue({ total: 1, comments: [comment('c-1')] })
    const store = useContentStore()

    await store.loadPost('slug-one')

    expect(mocks.fetchPost).toHaveBeenCalledWith('slug-one')
    expect(mocks.fetchComments).toHaveBeenCalledWith('p-1')
    expect(store.post?.id).toBe('p-1')
    expect(store.comments.map((c) => c.id)).toEqual(['c-1'])
    expect(store.postError).toBeNull()
    expect(store.dataSource).toBe('live')
    expect(store.loading).toBe(false)
  })

  it('正文 404：post 清空、postError=missing、dataSource=demo', async () => {
    mocks.fetchPost.mockRejectedValue(new ApiError(404, '/api/posts/slug/none', null, '文章不存在'))
    const store = useContentStore()

    await store.loadPost('none')

    expect(store.post).toBeNull()
    expect(store.comments).toEqual([])
    expect(store.postError).toBe('missing')
    expect(store.dataSource).toBe('demo')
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
    expect(store.dataSource).toBe('demo')
  })

  it('评论失败只让评论区空着：保留正文、postError 仍为 null、dataSource=live', async () => {
    mocks.fetchPost.mockResolvedValue(post())
    mocks.fetchComments.mockRejectedValue(
      new ApiError(500, '/api/comments/post/p-1', null, '评论挂了'),
    )
    const store = useContentStore()

    await store.loadPost('slug-one')

    expect(store.post?.id).toBe('p-1')
    expect(store.comments).toEqual([])
    expect(store.postError).toBeNull()
    expect(store.dataSource).toBe('live')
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
    expect(store.dataSource).toBe('live')
    expect(store.loading).toBe(false)
  })
})

describe('content store loadPosts', () => {
  it('成功写入列表与 total', async () => {
    mocks.fetchPosts.mockResolvedValue({ items: [item({ id: 'p-1' })], total: 1 })
    const store = useContentStore()

    await store.loadPosts(12)

    expect(mocks.fetchPosts).toHaveBeenCalledWith(12)
    expect(store.posts.map((p) => p.id)).toEqual(['p-1'])
    expect(store.total).toBe(1)
    expect(store.dataSource).toBe('live')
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
    mocks.fetchPosts.mockImplementation((limit: number) =>
      limit === 12 ? first.promise : second.promise,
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
