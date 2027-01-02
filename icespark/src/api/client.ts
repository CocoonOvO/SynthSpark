import type { paths } from './schema'
import { hasLocalStorage } from '@/utils/storage'

/**
 * API 客户端（P0 只有通用能力，业务端点函数在 P3 起按域加）。
 *
 * 两条从第一天就上锁的规矩：
 *  1. **只打 `/api`**：dev 走 Vite 代理，生产同源反代，代码里不出现后端主机名。
 *  2. **类型来自后端契约**：`./schema` 由 `npm run api:gen` 从 /api/openapi.json 生成，
 *     手写响应类型即违约 —— 旧前端那 20 处不匹配就是这么攒出来的。
 */

/** 后端 API 前缀 */
export const API_BASE = '/api'

/** 后端契约里的全部路径（生成物） */
export type ApiPaths = paths

type ApiFullPath = Extract<keyof ApiPaths, `/api/${string}`>

/** 契约 `/api` 之后的路径联合（请求层 `path` 参数用；动态路径由 `apiPath()` 生成） */
export type ApiPath = ApiFullPath extends `/api${infer Rest}` ? Rest : never

type PathParams<P extends string> = P extends `${string}{${infer Key}}${infer Tail}`
  ? Key | PathParams<Tail>
  : never

/** 按契约路径模板填参数并编码；编译期拒绝不存在的模板与写错/漏写的参数名 */
export function apiPath<P extends ApiPath>(
  template: P,
  params: Record<PathParams<P>, string | number>,
): ApiPath {
  const path = template.replace(/\{([A-Za-z0-9_]+)\}/g, (_match, key: string) => {
    const value = (params as Record<string, string | number | undefined>)[key]
    if (value === undefined) throw new Error(`apiPath 缺少路径参数：${key}（${template}）`)
    return encodeURIComponent(String(value))
  })
  return path as ApiPath
}

/** 登录令牌的存储键（AGENTS.md：前端存储键只允许 synthspark 写法） */
export const TOKEN_KEY = 'synthspark-token'

export const DEFAULT_TIMEOUT_MS = 15_000

/** 查询参数：空值会被丢掉，数组按重复键展开 */
export type QueryValue = string | number | boolean | null | undefined | readonly (string | number)[]
export type Query = Record<string, QueryValue>

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  query?: Query
  /** JSON 请求体，会被 JSON.stringify；GET 请用 query */
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  /** 需要登录的接口传 true，自动带上 Bearer 令牌 */
  auth?: boolean
  timeoutMs?: number
}

export interface RawRequestOptions {
  method?: RequestOptions['method']
  query?: Query
  headers?: Record<string, string>
  body?: BodyInit | null
  signal?: AbortSignal
  auth?: boolean
  timeoutMs?: number
}

export type ApiErrorCode = 'http' | 'timeout' | 'network' | 'aborted' | 'invalid-response'

/** 接口报错：带上状态码与后端原文，页面据此决定提示文案 */
export class ApiError extends Error {
  readonly status: number
  readonly url: string
  readonly body: unknown
  readonly code: ApiErrorCode

  constructor(
    status: number,
    url: string,
    body: unknown,
    message: string,
    code: ApiErrorCode = 'http',
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.url = url
    this.body = body
    this.code = code
  }
}

type UnauthorizedHandler = (token: string | null) => void

let unauthorizedHandler: UnauthorizedHandler | null = null

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

export function reportUnauthorized(token: string | null): void {
  if (token) unauthorizedHandler?.(token)
}

/** 读出登录令牌；没有则 null */
export function readToken(): string | null {
  try {
    if (!hasLocalStorage()) return null
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    // 隐私模式下 localStorage 可能直接抛异常，此时按未登录处理
    return null
  }
}

/** 写入 / 清除登录令牌（传 null 表示登出） */
export function writeToken(token: string | null): void {
  try {
    if (!hasLocalStorage()) return
    if (token === null) localStorage.removeItem(TOKEN_KEY)
    else localStorage.setItem(TOKEN_KEY, token)
  } catch {
    // 存不进去也不算致命：本次会话仍可用，只是刷新后要重新登录
  }
}

/** 拼查询串：空值丢弃，数组展开成重复键 */
export function buildUrl(path: string, query?: Query): string {
  const url = path.startsWith('/') ? path : `/${path}`
  if (!query) return url

  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) {
      for (const item of value) params.append(key, String(item))
    } else {
      params.append(key, String(value))
    }
  }

  const search = params.toString()
  return search ? `${url}?${search}` : url
}

function timeoutMessage(ms: number): string {
  return ms >= 1000 ? `请求超时（${Math.round(ms / 1000)} 秒）` : `请求超时（${ms} 毫秒）`
}

/** 从后端响应体里抠出一句人能读的错误信息 */
function errorMessage(status: number, body: unknown): string {
  if (typeof body === 'object' && body !== null && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      // FastAPI 422：detail 是校验错误数组
      const first = detail[0] as { msg?: unknown } | undefined
      if (first && typeof first.msg === 'string') return first.msg
    }
  }
  return `请求失败（HTTP ${status}）`
}

/**
 * 发一次请求。`path` 用契约里的原样写法（静态路径直接传字面量；含 `{post_id}` 这类
 * 占位符的动态路径由 `apiPath()` 生成）。
 *
 * 204 或空响应体返回 undefined —— 删除类接口就是这样。
 */
export async function request<T>(path: ApiPath, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', query, body, headers = {}, signal, auth = false } = options

  const finalHeaders: Record<string, string> = { Accept: 'application/json', ...headers }
  if (body !== undefined) finalHeaders['Content-Type'] = 'application/json'

  return requestRaw<T>(path, {
    method,
    query,
    headers: finalHeaders,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
    auth,
    timeoutMs: options.timeoutMs,
  })
}

export async function requestRaw<T>(path: ApiPath, options: RawRequestOptions = {}): Promise<T> {
  const {
    method = 'GET',
    query,
    headers = {},
    body,
    signal,
    auth = false,
    timeoutMs = DEFAULT_TIMEOUT_MS,
  } = options

  const finalHeaders: Record<string, string> = { Accept: 'application/json', ...headers }
  let sentToken: string | null = null
  if (auth) {
    sentToken = readToken()
    if (sentToken) finalHeaders.Authorization = `Bearer ${sentToken}`
  }

  const url = buildUrl(`${API_BASE}${path.startsWith('/') ? path : `/${path}`}`, query)

  const controller = new AbortController()
  let timedOut = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const onCallerAbort = () => controller.abort()
  if (signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', onCallerAbort, { once: true })
  }
  if (timeoutMs > 0) {
    timer = setTimeout(() => {
      timedOut = true
      controller.abort()
    }, timeoutMs)
  }

  let response: Response
  try {
    response = await fetch(url, {
      method,
      headers: finalHeaders,
      body,
      signal: controller.signal,
    })
  } catch {
    if (timedOut) {
      throw new ApiError(0, url, null, timeoutMessage(timeoutMs), 'timeout')
    }
    if (signal?.aborted) throw new ApiError(0, url, null, '请求已取消', 'aborted')
    throw new ApiError(0, url, null, '连不上后端，请检查网络或稍后重试', 'network')
  } finally {
    if (timer !== undefined) clearTimeout(timer)
    signal?.removeEventListener('abort', onCallerAbort)
  }

  if (response.status === 401) reportUnauthorized(sentToken)

  // 204 / 205 一定没有响应体
  if (response.status === 204 || response.status === 205) {
    return undefined as T
  }

  const text = await response.text()
  if (!response.ok) {
    let parsed: unknown = undefined
    if (text !== '') {
      try {
        parsed = JSON.parse(text) as unknown
      } catch {
        parsed = text
      }
    }
    throw new ApiError(response.status, url, parsed, errorMessage(response.status, parsed), 'http')
  }

  if (text === '') return undefined as T

  const contentType = response.headers.get('content-type') ?? ''
  if (contentType !== '' && !contentType.includes('json')) {
    throw new ApiError(
      response.status,
      url,
      text,
      '接口返回的不是 JSON（可能被反向代理回退到了 HTML）',
      'invalid-response',
    )
  }
  try {
    return JSON.parse(text) as T
  } catch {
    throw new ApiError(response.status, url, text, '接口返回了无法解析的 JSON', 'invalid-response')
  }
}

/** GET 便捷写法 */
export function getJson<T>(path: ApiPath, options: Omit<RequestOptions, 'method' | 'body'> = {}) {
  return request<T>(path, { ...options, method: 'GET' })
}

/** POST 便捷写法 */
export function postJson<T>(
  path: ApiPath,
  body?: unknown,
  options: Omit<RequestOptions, 'method' | 'body'> = {},
) {
  return request<T>(path, { ...options, method: 'POST', body })
}
