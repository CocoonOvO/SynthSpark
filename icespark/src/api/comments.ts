import { apiPath, getJson, postJson } from './client'
import type { components } from './schema'

/**
 * 评论接口（契约驱动，架构 §16.2）。
 *
 * 用**路径参数版** `/comments/post/{post_id}`：契约里另有查询版 `/comments/?post_id=`，
 * 样机用的是查询版；两者响应同为 `CommentListResponse`（`{ total, comments }`，
 * 只对顶层评论分页、最多三层嵌套），路径版把文章 id 放进路径更明确，也不需要
 * client 的 query 拼装。口径差异已写进交付报告。
 */
export type CommentCreatePayload = components['schemas']['CommentCreate']
export type CommentListResponse = components['schemas']['CommentListResponse']
export type CommentItem = components['schemas']['Comment']

export const COMMENT_CONTENT_MAX = 2000
export const COMMENT_AUTHOR_NAME_MAX = 50

export async function fetchComments(
  postId: string,
  page = 1,
  pageSize = 20,
): Promise<CommentListResponse> {
  return getJson<CommentListResponse>(
    apiPath('/comments/post/{post_id}', { post_id: postId }),
    { query: { page, page_size: pageSize } },
  )
}

/**
 * 发表评论 / 回复（`POST /api/comments`，**无尾斜杠**）。
 * 鉴权可选：登录用户由后端从令牌取作者并忽略匿名字段；匿名用户需 `author_name`。
 */
export async function createComment(payload: CommentCreatePayload): Promise<CommentItem> {
  return postJson<CommentItem>('/comments', payload, { auth: true })
}

export interface CommentDraft {
  content: string
  authorName: string
  authorEmail: string
}

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

/** 表单前置校验：返回中文错误文案，通过返回 null（字段上限与后端 `CommentCreate` 对齐） */
export function validateCommentDraft(draft: CommentDraft, opts: { loggedIn: boolean }): string | null {
  const content = draft.content.trim()
  if (!content) return '评论内容不能为空'
  if (content.length > COMMENT_CONTENT_MAX) return `评论内容不能超过 ${COMMENT_CONTENT_MAX} 字`
  if (!opts.loggedIn) {
    const name = draft.authorName.trim()
    if (!name) return '匿名评论需要填写称呼'
    if (name.length > COMMENT_AUTHOR_NAME_MAX) {
      return `称呼不能超过 ${COMMENT_AUTHOR_NAME_MAX} 字`
    }
    const email = draft.authorEmail.trim()
    if (email && !EMAIL_PATTERN.test(email)) return '邮箱格式不正确'
  }
  return null
}

/** 按当前登录态拼提交体：登录用户不带匿名字段（后端也会忽略），匿名用户才补作者信息 */
export function buildCommentPayload(
  postId: string,
  draft: CommentDraft,
  opts: { loggedIn: boolean; parentId?: string | null },
): CommentCreatePayload {
  const payload: CommentCreatePayload = { post_id: postId, content: draft.content.trim() }
  if (opts.parentId) payload.parent_id = opts.parentId
  if (!opts.loggedIn) {
    payload.author_name = draft.authorName.trim()
    const email = draft.authorEmail.trim()
    if (email) payload.author_email = email
  }
  return payload
}
