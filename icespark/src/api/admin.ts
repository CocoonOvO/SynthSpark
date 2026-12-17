import { getJson, request, requestRaw } from './client'
import { UploadError, type UploadResponse } from './upload'

/**
 * 超管接口（P5）。
 *
 * 三条端点各有各的鉴权口径，写在这里免得页面各猜一遍：
 *
 * | 端点 | 鉴权 | 说明 |
 * |---|---|---|
 * | `GET\|PUT /api/admin/site-config` | **业务库超管**（`is_superuser`） | 站点配置的「后台」那一级，公开读是 `/api/site-config` |
 * | `GET /api/admin/site-config/audit-logs` | **业务库超管** | 站点配置审计（每次保存一条） |
 * | `GET /api/admin/audit-logs` | **配置库超管** | 登录 / 切库等配置库操作。**现有登录弹窗拿不到这种令牌**（它走业务库 `POST /api/auth/token`），所以审计页不读它 |
 * | `POST /api/upload/avatar` | 登录用户 | 头像上传，multipart/form-data |
 *
 * 前两条实测：拿业务库超管令牌调 `GET /api/admin/site-config/audit-logs` 返回
 * `{"logs":[…],"total":1}`；同一令牌调 `GET /api/admin/audit-logs` 返回
 * `{"detail":"无效的认证凭证"}`（那是配置库超管的领域）。
 */

/** 站点配置是**自由结构的 dict**（契约里是两个 `additionalProperties: true` 的对象，没有具名 schema） */
export type SiteConfigPayload = Record<string, unknown>

/** 读后台保存的站点配置（超管）；从没保存过时后端返回 `{}` */
export async function fetchAdminSiteConfig(): Promise<SiteConfigPayload> {
  return getJson<SiteConfigPayload>('/admin/site-config', { auth: true })
}

/** 整份保存站点配置（超管，body 是完整配置 dict，不是补丁） */
export async function saveAdminSiteConfig(
  config: SiteConfigPayload,
): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>('/admin/site-config', {
    method: 'PUT',
    body: config,
    auth: true,
  })
}

/** 站点配置审计日志的一条（实测字段，与契约的 `additionalProperties` 一致） */
export interface SiteConfigAuditLog {
  id: number
  /** 操作者：配置库里的超管 id 与用户名 */
  admin_id: string
  admin_username: string
  /** 动作：目前只有 `update`（保存） */
  action: string
  /** 保存前 / 后的整份配置（较大，页面默认折叠） */
  old_value: unknown
  new_value: unknown
  ip_address?: string | null
  user_agent?: string | null
  /** 后端的本地时间字符串，形如 `2026-09-29 14:11:48`（不是 ISO，带不了时区，页面原样显示） */
  created_at: string
}

/** 审计日志分页响应（`total` 是总条数，不是本页条数） */
export interface SiteConfigAuditLogPage {
  logs: SiteConfigAuditLog[]
  total: number
}

/** 查站点配置审计日志（超管，按时间倒序；`limit` 默认 50、`offset` 默认 0） */
export async function fetchSiteConfigAuditLogs(params: {
  limit?: number
  offset?: number
}): Promise<SiteConfigAuditLogPage> {
  return getJson<SiteConfigAuditLogPage>('/admin/site-config/audit-logs', {
    query: { limit: params.limit, offset: params.offset },
    auth: true,
  })
}

/**
 * 上传头像（`POST /api/upload/avatar`，multipart/form-data）。
 *
 * 走 `requestRaw()`（不经过 JSON 序列化，也不手写 Content-Type）：文件上传必须让浏览器
 * 自己带 `multipart/form-data; boundary=…`；超时 / 网络异常 / 非 JSON 200 / HTTP 错误
 * 由请求层统一归一化成 `ApiError`，响应缺 `url` 时抛 `UploadError`。
 */
export async function uploadAvatar(file: File): Promise<UploadResponse> {
  const form = new FormData()
  form.append('file', file)

  const data =
    (await requestRaw<Partial<UploadResponse> | undefined>('/upload/avatar', {
      method: 'POST',
      body: form,
      auth: true,
    })) ?? {}
  if (typeof data.url !== 'string' || !data.url) {
    throw new UploadError('上传头像接口没有返回 url')
  }
  return {
    success: data.success === true,
    filename: typeof data.filename === 'string' ? data.filename : file.name,
    url: data.url,
    size: typeof data.size === 'number' ? data.size : file.size,
    content_type: typeof data.content_type === 'string' ? data.content_type : file.type,
  }
}
