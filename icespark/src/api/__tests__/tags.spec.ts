import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import { createTag } from '@/api/tags'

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
    getItem: (key: string) => (key === 'synthspark-token' ? 'token-1' : null),
    setItem: () => undefined,
    removeItem: () => undefined,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('createTag', () => {
  it('POST /api/tags/（JSON，带鉴权与 name）', async () => {
    const created = { id: 't-1', name: '新标签', post_count: 0 }
    const fetchMock = stubFetch(fakeResponse(201, created))
    await expect(createTag('新标签')).resolves.toEqual(created)

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/tags/')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({ name: '新标签' })
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer token-1')
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json')
  })

  it('422 数组 / 400 字符串错误都归一为 ApiError 原文', async () => {
    stubFetch(fakeResponse(400, { detail: '标签名已存在' }))
    const error = await createTag('已有').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 400, message: '标签名已存在' })

    stubFetch(fakeResponse(422, { detail: [{ msg: '字段缺失' }] }))
    const invalid = await createTag('').catch((err: unknown) => err)
    expect(invalid).toBeInstanceOf(ApiError)
    expect(invalid).toMatchObject({ status: 422, message: '字段缺失' })
  })
})
