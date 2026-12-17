import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useAuthStore } from '@/stores/auth'

const TOKEN_KEY = 'synthspark-token'
const USER_KEY = 'synthspark-icespark-user'

const USER = {
  id: 'u-1',
  username: 'e2e_user',
  email: 'e2e@example.com',
  display_name: '测试用户',
  avatar_url: '/api/download/u-1/avatars/a.png',
  bio: null,
  user_type: 'user' as const,
  is_active: true,
  is_superuser: true,
  created_at: '2026-01-01T00:00:00Z',
}

function memoryStorage() {
  const data = new Map<string, string>()
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value)
    },
    removeItem: (key: string) => {
      data.delete(key)
    },
    clear: () => {
      data.clear()
    },
  }
}

function reply(status: number, body: unknown) {
  return { ok: status >= 200 && status < 300, status, json: async () => body }
}

let storage: ReturnType<typeof memoryStorage>

beforeEach(() => {
  storage = memoryStorage()
  vi.stubGlobal('localStorage', storage)
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('auth store', () => {
  it('loadMe 并发调用共用一次在飞请求，成功后写回 user 与缓存', async () => {
    storage.setItem(TOKEN_KEY, 't-1')
    let resolve!: (value: unknown) => void
    const pending = new Promise((r) => {
      resolve = r
    })
    const fetchMock = vi.fn(() => pending)
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    const p1 = auth.loadMe()
    const p2 = auth.loadMe()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith('/api/auth/me', {
      headers: { Authorization: 'Bearer t-1' },
      signal: expect.any(AbortSignal),
    })

    resolve(reply(200, USER))
    await Promise.all([p1, p2])

    expect(auth.user).toEqual(USER)
    expect(auth.displayName).toBe('测试用户')
    expect(auth.isSuperuser).toBe(true)
    expect(JSON.parse(storage.getItem(USER_KEY) ?? 'null')).toEqual(USER)
  })

  it('loadMe 只有 401 才登出并清掉两把键', async () => {
    storage.setItem(TOKEN_KEY, 't-1')
    storage.setItem(USER_KEY, JSON.stringify(USER))
    const fetchMock = vi.fn(async () => reply(401, { detail: '无效的认证凭证' }))
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    await auth.loadMe()

    expect(auth.token).toBeNull()
    expect(auth.user).toBeNull()
    expect(auth.isLoggedIn).toBe(false)
    expect(storage.getItem(TOKEN_KEY)).toBeNull()
    expect(storage.getItem(USER_KEY)).toBeNull()
  })

  it('loadMe 网络失败时保留 token 与缓存', async () => {
    storage.setItem(TOKEN_KEY, 't-1')
    storage.setItem(
      USER_KEY,
      JSON.stringify({ username: 'cached', display_name: '缓存用户', is_superuser: false }),
    )
    const fetchMock = vi.fn(async () => {
      throw new TypeError('fetch failed')
    })
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    await auth.loadMe()

    expect(auth.token).toBe('t-1')
    expect(auth.user?.username).toBe('cached')
    expect(auth.displayName).toBe('缓存用户')
    expect(storage.getItem(TOKEN_KEY)).toBe('t-1')
    expect(JSON.parse(storage.getItem(USER_KEY) ?? 'null')).toMatchObject({ username: 'cached' })
  })

  it('loadMe HTTP 500 时保留 token 与缓存', async () => {
    storage.setItem(TOKEN_KEY, 't-1')
    storage.setItem(
      USER_KEY,
      JSON.stringify({ username: 'cached', display_name: '缓存用户', is_superuser: false }),
    )
    const fetchMock = vi.fn(async () => reply(500, { detail: 'boom' }))
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    await auth.loadMe()

    expect(auth.token).toBe('t-1')
    expect(auth.user?.username).toBe('cached')
    expect(storage.getItem(TOKEN_KEY)).toBe('t-1')
  })

  it('bootstrapAuth 无令牌不发请求；有令牌时并发调用只发一次', async () => {
    const fetchMock = vi.fn(async () => reply(200, USER))
    vi.stubGlobal('fetch', fetchMock)

    const anon = useAuthStore()
    anon.bootstrapAuth()
    await Promise.resolve()
    expect(fetchMock).not.toHaveBeenCalled()

    storage.setItem(TOKEN_KEY, 't-2')
    setActivePinia(createPinia())
    const auth = useAuthStore()
    auth.bootstrapAuth()
    auth.bootstrapAuth()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await auth.loadMe()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(auth.user?.username).toBe('e2e_user')
  })

  it('bootstrapAuth 在 profile 场景跳过（页面自己读当前用户），其它场景才校验', async () => {
    storage.setItem(TOKEN_KEY, 't-p')
    const fetchMock = vi.fn(async () => reply(200, USER))
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    auth.bootstrapAuth('profile')
    await Promise.resolve()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(auth.token).toBe('t-p')

    auth.bootstrapAuth('home')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await auth.loadMe()
    expect(auth.user?.username).toBe('e2e_user')
  })

  it('setUser 写回 user、缓存与派生状态', () => {
    const auth = useAuthStore()
    auth.setUser({
      id: USER.id,
      username: USER.username,
      display_name: null,
      avatar_url: USER.avatar_url,
      user_type: USER.user_type,
      is_superuser: false,
    })

    expect(auth.user?.username).toBe('e2e_user')
    expect(auth.displayName).toBe('e2e_user')
    expect(auth.isSuperuser).toBe(false)
    expect(JSON.parse(storage.getItem(USER_KEY) ?? 'null')).toMatchObject({
      username: 'e2e_user',
      is_superuser: false,
    })
  })

  it('登录直接使用 /auth/token 返回的 user（不再补打 /auth/me）；换令牌后旧的在飞 401 不覆盖新登录态', async () => {
    storage.setItem(TOKEN_KEY, 't-old')
    let resolveOld!: (value: unknown) => void
    const oldPending = new Promise((r) => {
      resolveOld = r
    })
    const loginUser = { ...USER, username: 'new_user', display_name: '新用户' }
    const fetchMock = vi.fn(
      (
        url: string,
        init?: { method?: string; headers?: Record<string, string>; body?: string },
      ) => {
        if (url === '/api/auth/token') {
          return Promise.resolve(
            reply(200, {
              access_token: 't-new',
              refresh_token: 'r-new',
              token_type: 'bearer',
              expires_in: 3600,
              user: loginUser,
            }),
          )
        }
        const bearer = init?.headers?.Authorization
        if (bearer === 'Bearer t-old') return oldPending
        return Promise.reject(new Error(`unexpected request: ${url}`))
      },
    )
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    const old = auth.loadMe()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    const result = await auth.login('alice', 'pw')
    expect(result).toEqual({ ok: true })
    expect(auth.token).toBe('t-new')
    expect(auth.user?.username).toBe('new_user')
    expect(auth.displayName).toBe('新用户')
    expect(auth.isSuperuser).toBe(true)
    expect(JSON.parse(storage.getItem(USER_KEY) ?? 'null')).toMatchObject({
      username: 'new_user',
      display_name: '新用户',
      is_superuser: true,
    })

    const tokenCall = fetchMock.mock.calls.find(([url]) => url === '/api/auth/token')
    expect(tokenCall?.[1]).toMatchObject({
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: 'username=alice&password=pw',
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/auth/me')).toHaveLength(1)

    resolveOld(reply(401, { detail: '无效的认证凭证' }))
    await old

    expect(auth.token).toBe('t-new')
    expect(auth.user?.username).toBe('new_user')
    expect(storage.getItem(TOKEN_KEY)).toBe('t-new')
  })

  it('登录响应缺 user 时按失败处理：不写令牌、不动旧缓存', async () => {
    storage.setItem(TOKEN_KEY, 't-old')
    storage.setItem(USER_KEY, JSON.stringify({ username: 'cached', is_superuser: false }))
    const fetchMock = vi.fn(async () =>
      reply(200, { access_token: 't-new', token_type: 'bearer', expires_in: 3600 }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    const result = await auth.login('alice', 'pw')

    expect(result).toEqual({ ok: false, message: '后端没有返回用户信息' })
    expect(auth.token).toBe('t-old')
    expect(auth.user?.username).toBe('cached')
    expect(storage.getItem(TOKEN_KEY)).toBe('t-old')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('登录 401 保留后端 detail 原文，不写令牌', async () => {
    const fetchMock = vi.fn(async () => reply(401, { detail: '用户名或密码错误' }))
    vi.stubGlobal('fetch', fetchMock)

    const auth = useAuthStore()
    const result = await auth.login('alice', 'wrong')

    expect(result).toEqual({ ok: false, message: '用户名或密码错误' })
    expect(auth.token).toBeNull()
    expect(storage.getItem(TOKEN_KEY)).toBeNull()
  })
})
