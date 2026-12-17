import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import { fetchPost } from '@/api/posts'

const UUID = '123e4567-e89b-12d3-a456-426614174000'

function fakeResponse(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null),
    },
  }
}

function stubFetch(...steps: Array<ReturnType<typeof fakeResponse> | Error>) {
  const calls: string[] = []
  const fetchMock = vi.fn(async (input: string) => {
    calls.push(input)
    const next = steps.shift()
    if (!next) throw new Error(`unexpected fetch: ${input}`)
    if (next instanceof Error) throw next
    return next
  })
  vi.stubGlobal('fetch', fetchMock)
  return calls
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

describe('fetchPost', () => {
  it('非 UUID 先走 slug 接口，一次命中只发一个请求', async () => {
    const calls = stubFetch(fakeResponse(200, { id: 'p-1', slug: 'hello' }))
    await expect(fetchPost('hello')).resolves.toMatchObject({ id: 'p-1' })
    expect(calls).toEqual(['/api/posts/slug/hello'])
  })

  it('UUID 先走 id 接口', async () => {
    const calls = stubFetch(fakeResponse(200, { id: UUID }))
    await expect(fetchPost(UUID)).resolves.toMatchObject({ id: UUID })
    expect(calls).toEqual([`/api/posts/${UUID}`])
  })

  it('第一个路径 404 才回退另一个路径（UUID → slug）', async () => {
    const calls = stubFetch(
      fakeResponse(404, { detail: '文章不存在' }),
      fakeResponse(200, { id: 'p-9', slug: UUID }),
    )
    await expect(fetchPost(UUID)).resolves.toMatchObject({ id: 'p-9' })
    expect(calls).toEqual([`/api/posts/${UUID}`, `/api/posts/slug/${UUID}`])
  })

  it('第一个路径 404 才回退另一个路径（slug → id）', async () => {
    const calls = stubFetch(
      fakeResponse(404, { detail: '文章不存在' }),
      fakeResponse(200, { id: 'p-8' }),
    )
    await expect(fetchPost('hello')).resolves.toMatchObject({ id: 'p-8' })
    expect(calls).toEqual(['/api/posts/slug/hello', '/api/posts/hello'])
  })

  it('5xx 直接抛 ApiError，不补第二个请求', async () => {
    const calls = stubFetch(fakeResponse(500, { detail: '数据库开小差' }))
    const error = await fetchPost('hello').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 500,
      message: '数据库开小差',
      url: '/api/posts/slug/hello',
    })
    expect(calls).toEqual(['/api/posts/slug/hello'])
  })

  it('401 直接抛，不回退', async () => {
    const calls = stubFetch(fakeResponse(401, { detail: '无效的认证凭证' }))
    const error = await fetchPost('hello').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 401, message: '无效的认证凭证' })
    expect(calls).toEqual(['/api/posts/slug/hello'])
  })

  it('网络异常归一化为 ApiError(network)，不回退', async () => {
    const calls = stubFetch(new TypeError('fetch failed'))
    const error = await fetchPost('hello').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 0, code: 'network' })
    expect(calls).toEqual(['/api/posts/slug/hello'])
  })

  it('两个路径都 404：抛出回退后那一次的 ApiError', async () => {
    const calls = stubFetch(
      fakeResponse(404, { detail: '第一路径' }),
      fakeResponse(404, { detail: '第二路径' }),
    )
    const error = await fetchPost('hello').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 404,
      message: '第二路径',
      url: '/api/posts/hello',
    })
    expect(calls).toEqual(['/api/posts/slug/hello', '/api/posts/hello'])
  })
})
