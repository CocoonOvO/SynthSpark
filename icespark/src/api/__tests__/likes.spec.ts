import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import {
  ANON_LIKE_TOKEN_KEY,
  fetchLikeStatus,
  likePost,
  readAnonymousLikeToken,
  unlikePost,
  writeAnonymousLikeToken,
} from '@/api/likes'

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

function headersOf(fetchMock: ReturnType<typeof vi.fn>, callIndex: number): Record<string, string> {
  const init = fetchMock.mock.calls[callIndex]?.[1] as { headers?: Record<string, string> } | undefined
  return init?.headers ?? {}
}

beforeEach(() => {
  installStorage()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('likes api · 匿名令牌', () => {
  it('读 / 写 / 清匿名令牌；存储抛异常时静默退化', () => {
    const storage = installStorage()
    expect(readAnonymousLikeToken()).toBeNull()

    writeAnonymousLikeToken('anon-1')
    expect(storage.get(ANON_LIKE_TOKEN_KEY)).toBe('anon-1')
    expect(readAnonymousLikeToken()).toBe('anon-1')

    writeAnonymousLikeToken(null)
    expect(storage.get(ANON_LIKE_TOKEN_KEY)).toBeUndefined()

    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('storage disabled')
      },
      setItem: () => {
        throw new Error('storage disabled')
      },
      removeItem: () => {
        throw new Error('storage disabled')
      },
    })
    expect(readAnonymousLikeToken()).toBeNull()
    expect(() => writeAnonymousLikeToken('x')).not.toThrow()
  })

  it('匿名查状态：GET /likes/{id}/status，无令牌时不带 X-Anonymous-Token 也不带 Authorization', async () => {
    const fetchMock = stubFetch(
      fakeResponse(200, { post_id: 'p-1', like_count: 3, is_liked: false }),
    )

    await expect(fetchLikeStatus('p-1')).resolves.toEqual({
      post_id: 'p-1',
      like_count: 3,
      is_liked: false,
    })

    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/likes/p-1/status')
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({ method: 'GET' })
    expect(headersOf(fetchMock, 0)).not.toHaveProperty('X-Anonymous-Token')
    expect(headersOf(fetchMock, 0)).not.toHaveProperty('Authorization')
  })

  it('匿名首次点赞：POST 后持久化服务端下发的 anonymous_token；后续请求自动带上', async () => {
    const storage = installStorage()
    const fetchMock = stubFetch(
      fakeResponse(201, {
        post_id: 'p-1',
        like_count: 1,
        is_liked: true,
        anonymous_token: 'anon-abc',
      }),
      fakeResponse(200, { post_id: 'p-1', like_count: 1, is_liked: true }),
      fakeResponse(200, { post_id: 'p-1', like_count: 0, is_liked: false }),
    )

    const liked = await likePost('p-1')
    expect(liked.is_liked).toBe(true)
    expect(storage.get(ANON_LIKE_TOKEN_KEY)).toBe('anon-abc')
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/likes/p-1')
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({ method: 'POST' })
    expect(headersOf(fetchMock, 0)).not.toHaveProperty('X-Anonymous-Token')

    await fetchLikeStatus('p-1')
    expect(headersOf(fetchMock, 1)['X-Anonymous-Token']).toBe('anon-abc')
    expect(headersOf(fetchMock, 1)).not.toHaveProperty('Authorization')

    const unliked = await unlikePost('p-1')
    expect(unliked.is_liked).toBe(false)
    expect(fetchMock.mock.calls[2]?.[1]).toMatchObject({ method: 'DELETE' })
    expect(headersOf(fetchMock, 2)['X-Anonymous-Token']).toBe('anon-abc')
    expect(storage.get(ANON_LIKE_TOKEN_KEY)).toBe('anon-abc')
  })

  it('登录用户：只带 Bearer，不带 X-Anonymous-Token（即便本地留着旧匿名令牌）', async () => {
    const storage = installStorage({
      'synthspark-token': 'jwt-1',
      [ANON_LIKE_TOKEN_KEY]: 'anon-old',
    })
    const fetchMock = stubFetch(
      fakeResponse(200, { post_id: 'p-1', like_count: 5, is_liked: true }),
      fakeResponse(201, { post_id: 'p-1', like_count: 6, is_liked: true }),
      fakeResponse(200, { post_id: 'p-1', like_count: 5, is_liked: false }),
    )

    await fetchLikeStatus('p-1')
    await likePost('p-1')
    await unlikePost('p-1')

    for (let i = 0; i < 3; i += 1) {
      expect(headersOf(fetchMock, i)['Authorization']).toBe('Bearer jwt-1')
      expect(headersOf(fetchMock, i)).not.toHaveProperty('X-Anonymous-Token')
    }
    expect(storage.get(ANON_LIKE_TOKEN_KEY)).toBe('anon-old')
  })

  it('postId 会做 URL 编码', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { post_id: 'a/b', like_count: 0, is_liked: false }))
    await fetchLikeStatus('a/b')
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/likes/a%2Fb/status')
  })

  it('429 限流原样抛 ApiError（detail 原文），不写匿名令牌', async () => {
    const storage = installStorage()
    const fetchMock = stubFetch(
      fakeResponse(429, { detail: '点赞太频繁，请稍后再试' }),
    )

    const error = await likePost('p-1').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 429, message: '点赞太频繁，请稍后再试' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(storage.get(ANON_LIKE_TOKEN_KEY)).toBeUndefined()
  })
})
