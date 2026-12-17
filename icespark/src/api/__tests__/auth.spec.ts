import { afterEach, describe, expect, it, vi } from 'vitest'

import { refreshAccessToken, resetPassword } from '@/api/auth'

function fakeResponse(status: number, body?: unknown) {
  const text = body === undefined ? '' : JSON.stringify(body)
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => text,
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null),
    },
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('refreshAccessToken', () => {
  it('POST /auth/refresh 发送 JSON refresh_token，并返回契约 TokenResponse', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => null,
      setItem: () => undefined,
      removeItem: () => undefined,
    })
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
      fakeResponse(200, { access_token: 't-2', token_type: 'bearer', expires_in: 3600 }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await refreshAccessToken('r-1')

    expect(result).toEqual({ access_token: 't-2', token_type: 'bearer', expires_in: 3600 })
    const [url, init] = fetchMock.mock.calls[0] ?? []
    expect(url).toBe('/api/auth/refresh')
    expect(init?.method).toBe('POST')
    expect(init?.body).toBe(JSON.stringify({ refresh_token: 'r-1' }))
    expect(init?.headers).toEqual({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    })
  })
})

describe('resetPassword', () => {
  it('沿用 query string 调用形状（body 为空）', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => 't-1',
      setItem: () => undefined,
      removeItem: () => undefined,
    })
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
      fakeResponse(200, { success: true }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await resetPassword('old-pass', 'new-pass')

    const [url, init] = fetchMock.mock.calls[0] ?? []
    expect(url).toBe('/api/auth/password/reset?old_password=old-pass&new_password=new-pass')
    expect(init?.method).toBe('POST')
    expect(init?.body).toBeUndefined()
    expect(init?.headers).toEqual({
      Accept: 'application/json',
      Authorization: 'Bearer t-1',
    })
  })
})
