import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import {
  buildCommentPayload,
  COMMENT_AUTHOR_NAME_MAX,
  COMMENT_CONTENT_MAX,
  createComment,
  fetchComments,
  validateCommentDraft,
} from '@/api/comments'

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

function installStorage(seed: Record<string, string> = {}): Map<string, string> {
  const map = new Map(Object.entries(seed))
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => void map.set(key, value),
    removeItem: (key: string) => void map.delete(key),
  })
  return map
}

function stubFetch(...responses: FakeResponse[]) {
  const fetchMock = vi.fn()
  for (const response of responses) fetchMock.mockResolvedValueOnce(response)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  installStorage()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('comments api', () => {
  it('fetchComments 走路径版接口，默认 page=1 / page_size=20，可自定义分页', async () => {
    const fetchMock = stubFetch(
      fakeResponse(200, { total: 25, comments: [] }),
      fakeResponse(200, { total: 25, comments: [] }),
    )

    await expect(fetchComments('p-1')).resolves.toEqual({ total: 25, comments: [] })
    const first = new URL(String(fetchMock.mock.calls[0]?.[0]), 'http://example.test')
    expect(first.pathname).toBe('/api/comments/post/p-1')
    expect(first.searchParams.get('page')).toBe('1')
    expect(first.searchParams.get('page_size')).toBe('20')

    await fetchComments('p/1', 3, 50)
    const second = new URL(String(fetchMock.mock.calls[1]?.[0]), 'http://example.test')
    expect(second.pathname).toBe('/api/comments/post/p%2F1')
    expect(second.searchParams.get('page')).toBe('3')
    expect(second.searchParams.get('page_size')).toBe('50')
  })

  it('createComment 用 POST /api/comments（无尾斜杠），JSON body，带 token 时附 Bearer', async () => {
    installStorage({ 'synthspark-token': 'jwt-1' })
    const created = {
      id: 'c-new',
      post_id: 'p-1',
      author: { id: 'u-1', username: 'alice' },
      content: '你好',
      replies: [],
      reply_count: 0,
      total_reply_count: 0,
      is_deleted: false,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    }
    const fetchMock = stubFetch(fakeResponse(201, created))

    await expect(createComment({ post_id: 'p-1', content: '你好' })).resolves.toEqual(created)

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/comments')
    expect(init.method).toBe('POST')
    const headers = init.headers as Record<string, string>
    expect(headers.Authorization).toBe('Bearer jwt-1')
    expect(headers['Content-Type']).toBe('application/json')
    expect(JSON.parse(String(init.body))).toEqual({ post_id: 'p-1', content: '你好' })
  })

  it('429 / 400 原样抛 ApiError（保留后端 detail 原文）', async () => {
    stubFetch(
      fakeResponse(429, { detail: '评论太频繁，请稍后再试' }),
      fakeResponse(400, { detail: '评论嵌套层数超过限制（最多3层）' }),
    )

    const rateLimited = await createComment({ post_id: 'p-1', content: 'a' }).catch(
      (err: unknown) => err,
    )
    expect(rateLimited).toBeInstanceOf(ApiError)
    expect(rateLimited).toMatchObject({ status: 429, message: '评论太频繁，请稍后再试' })

    const tooDeep = await createComment({ post_id: 'p-1', content: 'a', parent_id: 'x' }).catch(
      (err: unknown) => err,
    )
    expect(tooDeep).toMatchObject({
      status: 400,
      message: '评论嵌套层数超过限制（最多3层）',
    })
  })
})

describe('validateCommentDraft / buildCommentPayload', () => {
  const draft = { content: '  评论正文  ', authorName: ' 访客 ', authorEmail: ' guest@example.com ' }

  it('内容：trim 后不能为空、不能超过 2000 字', () => {
    expect(validateCommentDraft({ ...draft, content: '   ' }, { loggedIn: true })).toBe(
      '评论内容不能为空',
    )
    expect(
      validateCommentDraft(
        { ...draft, content: 'a'.repeat(COMMENT_CONTENT_MAX) },
        { loggedIn: true },
      ),
    ).toBeNull()
    expect(
      validateCommentDraft(
        { ...draft, content: 'a'.repeat(COMMENT_CONTENT_MAX + 1) },
        { loggedIn: true },
      ),
    ).toBe(`评论内容不能超过 ${COMMENT_CONTENT_MAX} 字`)
  })

  it('匿名：称呼必填且 ≤50 字；邮箱可选但格式要合法', () => {
    const loggedIn = { loggedIn: false }
    expect(
      validateCommentDraft({ ...draft, authorName: '   ' }, loggedIn),
    ).toBe('匿名评论需要填写称呼')
    expect(
      validateCommentDraft(
        { ...draft, authorName: 'a'.repeat(COMMENT_AUTHOR_NAME_MAX) },
        loggedIn,
      ),
    ).toBeNull()
    expect(
      validateCommentDraft(
        { ...draft, authorName: 'a'.repeat(COMMENT_AUTHOR_NAME_MAX + 1) },
        loggedIn,
      ),
    ).toBe(`称呼不能超过 ${COMMENT_AUTHOR_NAME_MAX} 字`)
    expect(validateCommentDraft({ ...draft, authorEmail: 'not-an-email' }, loggedIn)).toBe(
      '邮箱格式不正确',
    )
    expect(validateCommentDraft({ ...draft, authorEmail: '' }, loggedIn)).toBeNull()
  })

  it('登录用户忽略匿名字段：空称呼 / 坏邮箱也放行', () => {
    expect(
      validateCommentDraft(
        { content: '正文', authorName: '', authorEmail: 'bad' },
        { loggedIn: true },
      ),
    ).toBeNull()
  })

  it('提交体：登录用户不带匿名字段，匿名用户带 trim 后的称呼与可选邮箱；parent_id 仅回复时出现', () => {
    expect(
      buildCommentPayload('p-1', draft, { loggedIn: true }),
    ).toEqual({ post_id: 'p-1', content: '评论正文' })

    expect(
      buildCommentPayload('p-1', draft, { loggedIn: true, parentId: 'c-1' }),
    ).toEqual({ post_id: 'p-1', content: '评论正文', parent_id: 'c-1' })

    expect(
      buildCommentPayload('p-1', draft, { loggedIn: false }),
    ).toEqual({
      post_id: 'p-1',
      content: '评论正文',
      author_name: '访客',
      author_email: 'guest@example.com',
    })

    expect(
      buildCommentPayload('p-1', { ...draft, authorEmail: '  ' }, { loggedIn: false }),
    ).toEqual({ post_id: 'p-1', content: '评论正文', author_name: '访客' })
  })
})
