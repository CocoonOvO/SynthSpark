import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, buildUrl, postJson, readToken, request, writeToken } from '@/api/client'

interface FakeResponse {
  status: number
  ok: boolean
  text: () => Promise<string>
}

function fakeResponse(status: number, body?: unknown): FakeResponse {
  const text = body === undefined ? '' : typeof body === 'string' ? body : JSON.stringify(body)
  return { status, ok: status >= 200 && status < 300, text: async () => text }
}

function stubFetch(...responses: FakeResponse[]) {
  const fetchMock = vi.fn()
  for (const response of responses) fetchMock.mockResolvedValueOnce(response)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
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

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('buildUrl', () => {
  it('保留 0 / false，丢掉空值，数组展开成重复键', () => {
    expect(
      buildUrl('/posts/', {
        limit: 12,
        tag: ['a', 'b'],
        status: 'published',
        flag: false,
        n: 0,
        empty: '',
        none: null,
        missing: undefined,
      }),
    ).toBe('/posts/?limit=12&tag=a&tag=b&status=published&flag=false&n=0')
  })

  it('没有有效参数时返回补好前导斜杠的原路径', () => {
    expect(buildUrl('posts/')).toBe('/posts/')
    expect(buildUrl('/posts/', { empty: '', none: null })).toBe('/posts/')
  })
})

describe('request', () => {
  it('204 返回 undefined，请求方法与 URL 正确', async () => {
    const fetchMock = stubFetch(fakeResponse(204))
    await expect(request<void>('/posts/p1', { method: 'DELETE' })).resolves.toBeUndefined()
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/posts/p1',
      expect.objectContaining({
        method: 'DELETE',
        headers: { Accept: 'application/json' },
      }),
    )
  })

  it('200 JSON 解析为对象；非 JSON 文本原样返回', async () => {
    stubFetch(fakeResponse(200, { id: 'p1' }), fakeResponse(200, '<html>fallback</html>'))
    await expect(request<{ id: string }>('/posts/p1')).resolves.toEqual({ id: 'p1' })
    await expect(request<string>('/unknown')).resolves.toBe('<html>fallback</html>')
  })

  it('postJson 发 JSON body 并写 Content-Type', async () => {
    const fetchMock = stubFetch(fakeResponse(201, { id: 'p2' }))
    await postJson('/posts/', { title: '标题' })
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/posts/')
    expect(init.method).toBe('POST')
    expect(init.body).toBe(JSON.stringify({ title: '标题' }))
    expect(init.headers).toEqual({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    })
  })

  it('auth: true 带 Bearer 令牌，无令牌时不带 Authorization', async () => {
    installStorage({ 'synthspark-token': 't-123' })
    const fetchMock = stubFetch(fakeResponse(200, {}), fakeResponse(200, {}))
    const initOf = (index: number): RequestInit | undefined => {
      const call = fetchMock.mock.calls[index]
      return call ? (call[1] as RequestInit) : undefined
    }

    await request('/auth/me', { auth: true })
    expect(initOf(0)?.headers).toEqual({
      Accept: 'application/json',
      Authorization: 'Bearer t-123',
    })

    installStorage()
    await request('/auth/me', { auth: true })
    expect(initOf(1)?.headers).toEqual({
      Accept: 'application/json',
    })
  })

  it('401 抛 ApiError：带 status / url / body 与后端 detail 原文', async () => {
    stubFetch(fakeResponse(401, { detail: '用户名或密码错误' }))
    const error = await request('/auth/token', { method: 'POST' }).catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 401,
      url: '/api/auth/token',
      body: { detail: '用户名或密码错误' },
      message: '用户名或密码错误',
    })
  })

  it('422 取第一条校验错误；非 JSON 错误体给状态码兜底文案', async () => {
    stubFetch(
      fakeResponse(422, { detail: [{ msg: '字段必填' }, { msg: '第二条' }] }),
      fakeResponse(502, 'Bad Gateway'),
    )
    const validation = await request('/posts/', { method: 'POST', body: {} }).catch(
      (err: unknown) => err,
    )
    expect(validation).toBeInstanceOf(ApiError)
    expect((validation as ApiError).message).toBe('字段必填')

    const upstream = await request('/posts/').catch((err: unknown) => err)
    expect(upstream).toBeInstanceOf(ApiError)
    expect(upstream).toMatchObject({
      status: 502,
      body: 'Bad Gateway',
      message: '请求失败（HTTP 502）',
    })
  })

  it('网络层异常原样抛出，不包装成 ApiError', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')))
    await expect(request('/posts/')).rejects.toBeInstanceOf(TypeError)
  })
})

describe('readToken / writeToken', () => {
  it('写入、读取、清除令牌', () => {
    const map = installStorage()
    writeToken('abc')
    expect(map.get('synthspark-token')).toBe('abc')
    expect(readToken()).toBe('abc')
    writeToken(null)
    expect(readToken()).toBeNull()
  })

  it('存储抛异常时读取按未登录、写入不抛', () => {
    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('denied')
      },
      setItem: () => {
        throw new Error('denied')
      },
      removeItem: () => {
        throw new Error('denied')
      },
    })
    expect(readToken()).toBeNull()
    expect(() => writeToken('x')).not.toThrow()
    expect(() => writeToken(null)).not.toThrow()
  })
})
