import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  apiPath,
  buildUrl,
  DEFAULT_TIMEOUT_MS,
  postJson,
  readToken,
  request,
  requestRaw,
  setUnauthorizedHandler,
  writeToken,
} from '@/api/client'

interface FakeResponse {
  status: number
  ok: boolean
  text: () => Promise<string>
  headers: { get: (name: string) => string | null }
}

function fakeResponse(
  status: number,
  body?: unknown,
  contentType = 'application/json',
): FakeResponse {
  const text = body === undefined ? '' : typeof body === 'string' ? body : JSON.stringify(body)
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => text,
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? contentType : null),
    },
  }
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
  vi.useRealTimers()
  vi.unstubAllGlobals()
  setUnauthorizedHandler(null)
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
    await expect(request<void>(apiPath('/posts/{post_id}', { post_id: 'p1' }), { method: 'DELETE' })).resolves.toBeUndefined()
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/posts/p1',
      expect.objectContaining({
        method: 'DELETE',
        headers: { Accept: 'application/json' },
        signal: expect.any(AbortSignal),
      }),
    )
  })

  it('200 JSON 解析为对象；没写 content-type 的 JSON 也接受', async () => {
    stubFetch(fakeResponse(200, { id: 'p1' }), fakeResponse(200, { id: 'p2' }, ''))
    await expect(request<{ id: string }>(apiPath('/posts/{post_id}', { post_id: 'p1' }))).resolves.toEqual({ id: 'p1' })
    await expect(request<{ id: string }>(apiPath('/posts/{post_id}', { post_id: 'p2' }))).resolves.toEqual({ id: 'p2' })
  })

  it('200 非 JSON（HTML 回退）与非法 JSON 都归一化为 ApiError(invalid-response)', async () => {
    stubFetch(
      fakeResponse(200, '<!doctype html><html></html>', 'text/html'),
      fakeResponse(200, '{oops', 'application/json'),
      fakeResponse(200, '<html></html>', ''),
    )
    const html = await request(apiPath('/posts/{post_id}', { post_id: 'p1' })).catch((err: unknown) => err)
    expect(html).toBeInstanceOf(ApiError)
    expect(html).toMatchObject({ status: 200, code: 'invalid-response' })
    expect((html as ApiError).message).toContain('不是 JSON')

    const broken = await request(apiPath('/posts/{post_id}', { post_id: 'p1' })).catch((err: unknown) => err)
    expect(broken).toBeInstanceOf(ApiError)
    expect(broken).toMatchObject({ status: 200, code: 'invalid-response' })
    expect((broken as ApiError).message).toContain('无法解析的 JSON')

    const htmlNoType = await request(apiPath('/posts/{post_id}', { post_id: 'p1' })).catch((err: unknown) => err)
    expect(htmlNoType).toBeInstanceOf(ApiError)
    expect(htmlNoType).toMatchObject({ status: 200, code: 'invalid-response' })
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

  it('requestRaw 可发 multipart：不写 JSON Content-Type，200 JSON 正常解析', async () => {
    installStorage({ 'synthspark-token': 't-up' })
    const fetchMock = stubFetch(fakeResponse(200, { url: '/api/download/u/images/a.png' }))
    const form = new FormData()
    form.append('file', new Blob(['x'], { type: 'image/png' }), 'a.png')
    await expect(
      requestRaw('/upload/image', { method: 'POST', body: form, auth: true }),
    ).resolves.toEqual({
      url: '/api/download/u/images/a.png',
    })
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/upload/image')
    expect(init.body).toBe(form)
    expect(init.headers).toEqual({
      Accept: 'application/json',
      Authorization: 'Bearer t-up',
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

  it('401 抛 ApiError：带 status / url / body / detail 原文', async () => {
    stubFetch(fakeResponse(401, { detail: '用户名或密码错误' }))
    const error = await request('/auth/token', { method: 'POST' }).catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 401,
      url: '/api/auth/token',
      body: { detail: '用户名或密码错误' },
      message: '用户名或密码错误',
      code: 'http',
    })
  })

  it('401 + 带令牌请求时通知统一处理；没带令牌的 401 不通知', async () => {
    const handler = vi.fn()
    setUnauthorizedHandler(handler)
    installStorage({ 'synthspark-token': 't-old' })
    stubFetch(fakeResponse(401, { detail: '无效' }), fakeResponse(401, { detail: '无效' }))

    await request('/users/me', { auth: true }).catch(() => undefined)
    expect(handler).toHaveBeenCalledTimes(1)
    expect(handler).toHaveBeenCalledWith('t-old')

    installStorage()
    await request('/users/me', { auth: true }).catch(() => undefined)
    expect(handler).toHaveBeenCalledTimes(1)
  })

  it('422 取第一条校验错误；非 JSON 错误体给状态码兜底文案', async () => {
    stubFetch(
      fakeResponse(422, { detail: [{ msg: '字段必填' }, { msg: '第二条' }] }),
      fakeResponse(502, 'Bad Gateway', 'text/plain'),
    )
    const validation = await request('/posts/', { method: 'POST', body: {} }).catch(
      (err: unknown) => err,
    )
    expect(validation).toBeInstanceOf(ApiError)
    expect((validation as ApiError).message).toBe('字段必填')
    expect((validation as ApiError).code).toBe('http')

    const upstream = await request('/posts/').catch((err: unknown) => err)
    expect(upstream).toBeInstanceOf(ApiError)
    expect(upstream).toMatchObject({
      status: 502,
      body: 'Bad Gateway',
      message: '请求失败（HTTP 502）',
      code: 'http',
    })
  })

  it('网络异常归一化为 ApiError(network)，不抛原生 TypeError', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')))
    const error = await request('/posts/').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 0, url: '/api/posts/', code: 'network' })
    expect((error as ApiError).message).toContain('连不上后端')
  })

  it('默认超时（可配置）会中止请求并抛 ApiError(timeout)', async () => {
    vi.useFakeTimers()
    let aborted = false
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url: string, init?: RequestInit) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => {
              aborted = true
              reject(new DOMException('Aborted', 'AbortError'))
            })
          }),
      ),
    )

    const pending = request('/search/')
    const assertion = expect(pending).rejects.toMatchObject({
      status: 0,
      code: 'timeout',
      message: '请求超时（15 秒）',
    })
    await vi.advanceTimersByTimeAsync(DEFAULT_TIMEOUT_MS)
    await assertion
    expect(aborted).toBe(true)

    const custom = request('/search/', { timeoutMs: 50 })
    const customAssertion = expect(custom).rejects.toMatchObject({
      status: 0,
      code: 'timeout',
      message: '请求超时（50 毫秒）',
    })
    await vi.advanceTimersByTimeAsync(50)
    await customAssertion
  })

  it('调用方主动取消抛 ApiError(aborted)', async () => {
    const controller = new AbortController()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url: string, init?: RequestInit) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => {
              reject(new DOMException('Aborted', 'AbortError'))
            })
          }),
      ),
    )
    const pending = request('/search/', { signal: controller.signal })
    controller.abort()
    await expect(pending).rejects.toMatchObject({
      status: 0,
      code: 'aborted',
      message: '请求已取消',
    })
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
