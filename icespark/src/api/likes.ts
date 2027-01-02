import { apiPath, getJson, postJson, readToken, request } from './client'
import { hasLocalStorage } from '@/utils/storage'
import type { components } from './schema'

/**
 * 点赞接口（FE-06，契约驱动）。
 *
 * 后端 `POST /likes/{post_id}` 鉴权可选：登录用户带 Bearer；匿名用户首次点赞由服务端
 * 返回 `anonymous_token`，之后必须带 `X-Anonymous-Token`（查状态 / 取消点赞都靠它）。
 * 存储键走 AGENTS 命名规范（`synthspark-` 前缀），不存后端返回以外的值。
 */
export type LikeStatus = components['schemas']['LikeStatus']

export const ANON_LIKE_TOKEN_KEY = 'synthspark-anonymous-like-token'

export function readAnonymousLikeToken(): string | null {
  try {
    if (!hasLocalStorage()) return null
    return localStorage.getItem(ANON_LIKE_TOKEN_KEY)
  } catch {
    return null
  }
}

export function writeAnonymousLikeToken(token: string | null): void {
  try {
    if (!hasLocalStorage()) return
    if (token === null) localStorage.removeItem(ANON_LIKE_TOKEN_KEY)
    else localStorage.setItem(ANON_LIKE_TOKEN_KEY, token)
  } catch {
    /* 隐私模式下静默失败：本次会话仍可点赞，只是刷新后匿名身份会丢 */
  }
}

/**
 * 匿名令牌只在**未登录**时发送：登录用户的点赞身份由 Bearer 令牌决定，
 * 同时带两种头会让服务端忽略匿名头、徒增困惑。
 */
function likeHeaders(): Record<string, string> {
  if (readToken()) return {}
  const token = readAnonymousLikeToken()
  return token ? { 'X-Anonymous-Token': token } : {}
}

/** 记录首次匿名点赞服务端下发的令牌；返回原状态方便链式使用 */
function rememberToken(status: LikeStatus): LikeStatus {
  if (typeof status.anonymous_token === 'string' && status.anonymous_token) {
    writeAnonymousLikeToken(status.anonymous_token)
  }
  return status
}

/** 读点赞状态与计数（文章不存在也返回 0/false，不 404）；匿名用户带令牌才能读到自己是否点过 */
export async function fetchLikeStatus(postId: string): Promise<LikeStatus> {
  return getJson<LikeStatus>(apiPath('/likes/{post_id}/status', { post_id: postId }), {
    auth: true,
    headers: likeHeaders(),
  })
}

/** 点赞（幂等：已点过时后端返回当前状态与计数） */
export async function likePost(postId: string): Promise<LikeStatus> {
  const status = await postJson<LikeStatus>(apiPath('/likes/{post_id}', { post_id: postId }), undefined, {
    auth: true,
    headers: likeHeaders(),
  })
  return rememberToken(status)
}

/** 取消点赞（匿名用户必须带 `X-Anonymous-Token`，否则后端 400） */
export async function unlikePost(postId: string): Promise<LikeStatus> {
  return request<LikeStatus>(apiPath('/likes/{post_id}', { post_id: postId }), {
    method: 'DELETE',
    auth: true,
    headers: likeHeaders(),
  })
}
