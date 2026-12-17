import { ApiError, DEFAULT_TIMEOUT_MS, readToken, reportUnauthorized } from './client'

import type { AvatarRows } from '@/signal/pixel-grid'

/**
 * icespark **自己的**点阵头像接口（后端内置服务，不是主业务接口）。
 *
 * 它是后端 `app/services/builtin/avatar.py` 提供的一个服务挂载：
 *   `/api/services/avatar/`（集合）· `/api/services/avatar/<用户名>`（单条）
 *
 * 三条与普通接口不同的性质，调用方必须知道：
 *  1. **可能根本没挂载**。该服务默认关闭（`ICESPARK_AVATAR_ENABLED`），
 *     没开的部署请求会拿到 404 —— 这不是错误，是"这个部署没有点阵头像"。
 *  2. **还可能是"别人的 200"**。若反代/回退把未知路径交成首页 HTML，
 *     状态码是 200 但内容不是 JSON。所以这里**按 Content-Type 判**，
 *     非 JSON 一律当成"没有这条服务"，绝不当成一份空映射 —— 否则界面会以为
 *     服务可用（`ready`），却在保存时炸出 `undefined` 用户名。
 *  3. **读是公开的**：未登录也能看别人的脸；只有写要令牌。
 */

/**
 * 集合端点。**带尾斜杠**：服务挂在 `/api/services/avatar` + router 的 `/`，
 * 少一个斜杠会先吃一次 307，POST 还得多一跳。
 */
const AVATAR_ENDPOINT = '/api/services/avatar/'

/** 一条点阵头像记录 */
export interface AvatarRecord {
  rows: AvatarRows
  /** 保存时后端返回的用户 id（只作参考） */
  userId?: string
  /** ISO 时间串 */
  updatedAt?: string
}

/** 用户名 → 记录 */
export type AvatarMap = Record<string, AvatarRecord>

/** 保存 / 清除后的结果：一定带回「这份头像属于谁」（身份由服务端从令牌里解出来） */
export interface AvatarSaved extends AvatarRecord {
  username: string
}

/** 读响应体的结果：`json` 为 false 表示"这不是我们的接口"（HTML / 纯文本 / 空体） */
interface BodyRead {
  isJson: boolean
  value: unknown
  raw: string
}

/**
 * 读响应体。
 *
 * 先看 `Content-Type` 再解析，而不是"试着 JSON.parse 一下"：一个被 SPA 回退
 * 替换成 `index.html` 的 200 响应，parse 失败后如果退回文本，调用方很容易
 * 把它当成"成功的空数据"。这里明确分成两类交给上层判。
 */
async function readBody(res: Response): Promise<BodyRead> {
  const raw = await res.text()
  const type = res.headers.get('content-type') ?? ''
  const looksJson = type.includes('application/json') || type.includes('+json')
  if (!raw.trim()) return { isJson: false, value: null, raw }
  if (!looksJson) return { isJson: false, value: null, raw }
  try {
    return { isJson: true, value: JSON.parse(raw) as unknown, raw }
  } catch {
    return { isJson: false, value: null, raw }
  }
}

/** 后端 `detail` 原文优先；没有就按状态码兜底 —— 页面把它原样显示出来 */
function detailOf(body: BodyRead): string {
  const value = body.value
  if (value && typeof value === 'object' && 'detail' in value) {
    const detail = (value as { detail: unknown }).detail
    if (typeof detail === 'string' && detail) return detail
  }
  return ''
}

/**
 * 把响应变成「我们的 JSON」，否则抛 `ApiError`。
 *
 * 两种失败分得很清：
 *  · 非 2xx → 带后端原文的 `ApiError`（404 = 服务没开，401 = 没令牌）；
 *  · 2xx 但不是 JSON → 同样抛，理由写明"这个部署没有点阵头像服务"，
 *    这样 `stores/avatars.ts` 会把它记成 `unavailable`（粘性），而不是 `ready` 空表。
 */
async function ensureJson(res: Response, url: string, token: string | null = null): Promise<unknown> {
  const body = await readBody(res)
  if (!res.ok) {
    if (res.status === 401) reportUnauthorized(token)
    // 404 在这条服务上只有一个含义：**这个部署没启用它**（默认关闭）。
    // FastAPI 的裸文本 "Not Found" 会原样显示到个人页上，对用户没有信息量，所以在这里换掉。
    const detail =
      res.status === 404
        ? '点阵头像服务未启用（默认关闭）'
        : detailOf(body) || `HTTP ${res.status}`
    throw new ApiError(res.status, url, body.value ?? body.raw, detail)
  }
  if (!body.isJson) {
    throw new ApiError(
      res.status,
      url,
      body.raw.slice(0, 200),
      '响应不是 JSON —— 这个部署没有点阵头像服务（/api/services/avatar）',
      'invalid-response',
    )
  }
  return body.value
}

async function requestAvatar(
  url: string,
  init: RequestInit,
  token: string | null = null,
): Promise<unknown> {
  let res: Response
  try {
    res = await fetch(url, { ...init, signal: AbortSignal.timeout(DEFAULT_TIMEOUT_MS) })
  } catch (err) {
    if (err instanceof Error && err.name === 'TimeoutError') {
      throw new ApiError(0, url, null, '取不到头像服务（请求超时）', 'timeout')
    }
    // 网络层直接抛（后端没起来 / 断网）：当成「没有点阵头像」，不是页面错误
    throw new ApiError(
      0,
      url,
      null,
      err instanceof Error ? err.message : '取不到头像服务',
      'network',
    )
  }
  return ensureJson(res, url, token)
}

/** 拉整份映射（公开接口，无需登录）。前端一次拉完，session 内自己缓存。 */
export async function fetchAvatarMap(): Promise<AvatarMap> {
  const url = AVATAR_ENDPOINT
  const body = (await requestAvatar(url, {
    headers: { Accept: 'application/json' },
  })) as { avatars?: AvatarMap } | null
  return body?.avatars && typeof body.avatars === 'object' ? body.avatars : {}
}

/** 保存**我自己**的点阵头像；身份由服务端从令牌里解，客户端不传用户名 */
export async function saveMyAvatar(rows: AvatarRows): Promise<AvatarSaved> {
  const url = AVATAR_ENDPOINT
  const token = readToken()
  const body = (await requestAvatar(
    url,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ rows }),
    },
    token,
  )) as AvatarSaved
  if (typeof body?.username !== 'string' || !body.username) {
    // 服务端保证了这一点（用户名从令牌解出）；真出现说明响应被人替换过，
    // 绝不能把 undefined 当用户名写进缓存
    throw new ApiError(200, url, body, '保存成功但没有返回用户名')
  }
  return body
}

/** 清掉**我自己**的点阵头像（回到图片头像 / 名字回退） */
export async function clearMyAvatar(): Promise<{ username: string; removed: boolean }> {
  const url = AVATAR_ENDPOINT
  const token = readToken()
  return (await requestAvatar(
    url,
    {
      method: 'DELETE',
      headers: {
        Accept: 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    },
    token,
  )) as { username: string; removed: boolean }
}
