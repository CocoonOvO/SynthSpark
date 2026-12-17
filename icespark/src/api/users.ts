import { apiPath, getJson, request } from './client'
import type { components } from './schema'

/**
 * 用户接口（契约驱动，架构 §16.2）。
 *
 * 契约里的模型就叫 `User`（`username` / `display_name` / `avatar_url` / `bio` /
 * `user_type` / `created_at` …），**没有**任何统计字段 —— 用户档案页要的
 * 「文章数 / 获赞 / 阅读」三项统计在契约里不存在，只能在页面上按该用户的文章列表现算
 * （旧前端也是这个口径：`total` + 逐条累加，见交付报告的偏差表）。
 *
 * 类型别名直接写在数据层：`src/api/types.ts` 是 §16.2 的冻结清单，本轮不动它
 * （那份清单里没有 `User`，而 `components['schemas'][...]` 本来就是唯一真相）。
 */
export type User = components['schemas']['User']

/**
 * 按用户名取公开资料。
 *
 * `GET /api/users/by-username/{username}` —— 公开接口，无需登录。
 * 用户名放在**路径**里，由 `apiPath()` 统一做 `encodeURIComponent`（用户名可能含中文或点号）。
 * 用户不存在时后端返回 404（`{"detail":"用户不存在"}`），由页面转成「用户不存在」空态，
 * 这里不做任何兜底 —— 数据层只负责把契约结果取回来。
 */
export async function fetchUserByUsername(username: string): Promise<User> {
  return getJson<User>(apiPath('/users/by-username/{username}', { username }))
}

/** 更新当前用户的请求体（契约 `UserUpdate`：记录里有的字段只有这四个） */
export type UserUpdate = components['schemas']['UserUpdate']

/**
 * 读当前登录用户。
 *
 * `GET /api/users/me` —— **需登录**（`auth: true` 由客户端注入 Bearer）。
 * 个人信息编辑页刷新后要拿的是「后端现在记着的值」，不是登录时那份缓存：
 * 缓存（`stores/auth.ts` 的 `synthspark-icespark-user`）只是让昵称立刻可见。
 */
export async function fetchMe(): Promise<User> {
  return getJson<User>('/users/me', { auth: true })
}

/** 保存个人信息（`PUT /api/users/me`，只传要改的字段，返回更新后的整份用户） */
export async function updateMe(payload: UserUpdate): Promise<User> {
  return request<User>('/users/me', { method: 'PUT', body: payload, auth: true })
}
