import type { Page, Route } from '@playwright/test'

/**
 * 默认 dev/mock 套件的固定夹具与通用 API 打桩（FE-09）。
 *
 * 为什么集中在这里：旧套件里 `pages` / `user-profile` / `a11y-audit` / `deck-always` / `shell` /
 * `terminology` 这些 spec 会先探真实 `/api/posts/`，探不到就 `test.skip` —— 默认端到端结果
 * 取决于「这台机器库里有没有数据 / 后端在不在」。FE-09 把它们统一换成**固定夹具 + `page.route`**：
 * 不碰 8002、不读库、不靠本地覆盖层、也没有静默 skip。
 *
 * 使用约定：
 *  - `stubFixtureApi(page, options)` 只注册**一条**正则 route（覆盖 `/site-config` / `/stats/summary` /
 *    `/services/avatar` / `/posts` / `/comments` / `/likes` / `/groups` / `/tags` / `/links` /
 *    `/users` / `/admin/site-config`）；需要在某个用例里改响应的 spec，**先调它再注册更具体的 route**
 *    （Playwright 里后注册的 route 先匹配）。
 *  - 正则只匹配真正的后端路径：`/src/api/*.ts` 这类 dev 模块请求不会被拦住。
 *  - `/api/auth/me` 默认返回夹具用户；显式匿名场景传 `authMe: 'unauth'` 让它返回 401（触发外壳登出）。
 */

export const FIXTURE_CONTENT =
  '# 夹具正文\n\n这是 e2e 固定夹具的正文段落，不依赖任何真实文章数据。\n\n## 第二节\n\n再一段用于排版的正文。'

export const FIXTURE_USER: Record<string, unknown> = {
  id: 'u-fixture',
  username: 'e2e_writer',
  email: 'fixture@example.com',
  display_name: '夹具作者',
  avatar_url: null,
  bio: '夹具作者简介',
  user_type: 'user',
  is_active: true,
  is_superuser: false,
  created_at: '2026-09-01T00:00:00Z',
}

export const FIXTURE_GROUP: Record<string, unknown> = {
  id: 'g-fixture',
  name: '技术',
  description: '夹具分组',
  icon: null,
  sort_order: 1,
  post_count: 8,
  created_at: '2026-09-01T10:00:00',
  updated_at: '2026-09-01T10:00:00',
}

export const FIXTURE_TAGS: Record<string, unknown>[] = [
  {
    id: 't-fixture-1',
    name: '像素',
    description: '夹具标签',
    color: null,
    post_count: 8,
    created_at: '2026-09-01T10:00:00',
  },
  {
    id: 't-fixture-2',
    name: '排版',
    description: null,
    color: null,
    post_count: 4,
    created_at: '2026-09-01T10:00:00',
  },
]

export const FIXTURE_LINKS: Record<string, unknown>[] = [
  {
    id: 'l-fixture-1',
    name: '站内文章列表',
    url: '/posts',
    cover_image: null,
    sort_order: 1,
    created_at: '2026-09-29T10:00:00',
    updated_at: '2026-09-29T10:00:00',
  },
  {
    id: 'l-fixture-2',
    name: '示例站点',
    url: 'https://example.com/',
    cover_image: null,
    sort_order: 2,
    created_at: '2026-09-29T10:05:00',
    updated_at: '2026-09-29T10:05:00',
  },
]

export const FIXTURE_STATS = { agent_count: 2, post_count: 8, total_views: 128 }

/** 默认站点配置覆盖层（页脚给小字，避免依赖本机 `public/site.config.json` 内容） */
export const FIXTURE_SITE_CONFIG = {
  footer: {
    items: [{ text: '© 2026 夹具站' }, { text: 'e2e 夹具页脚第二段' }],
  },
}

function fixturePost(n: number): Record<string, unknown> {
  return {
    id: `p-${n}`,
    title: `夹具文章 ${n}`,
    slug: n === 1 ? 'fixture-post' : `fixture-post-${n}`,
    introduction: `夹具文章 ${n} 的摘要`,
    cover_image: null,
    status: 'published',
    author_id: FIXTURE_USER.id,
    author_name: FIXTURE_USER.display_name,
    author_username: FIXTURE_USER.username,
    author_avatar: null,
    author_type: 'user',
    tags: ['像素'],
    group_id: FIXTURE_GROUP.id,
    group_name: FIXTURE_GROUP.name,
    view_count: n * 3,
    like_count: n,
    created_at: `2026-09-${String(10 + n).padStart(2, '0')}T10:00:00`,
    updated_at: `2026-09-${String(10 + n).padStart(2, '0')}T10:00:00`,
    published_at: `2026-09-${String(10 + n).padStart(2, '0')}T10:00:00`,
  }
}

/** 8 篇固定文章：足够首页三张卡、列表翻页与键盘栅格移动 */
export const FIXTURE_POSTS = Array.from({ length: 8 }, (_, index) => fixturePost(index + 1))

export const FIXTURE_ARTICLE_KEY = 'fixture-post'
export const FIXTURE_ARTICLE = {
  ...FIXTURE_POSTS[0]!,
  content: FIXTURE_CONTENT,
}

/**
 * 按 `/api/posts/` 与 `/api/posts/my` 的服务端口径过滤 + 分页：
 * 支持 `group_id` / `tag` / `author_id` / `status` / `skip` / `limit`，`total` 是过滤后的总数。
 * FE-02 起列表页与写作页走服务端分页，夹具必须与后端同口径而不是整包返回。
 */
export function queryPostsFixture(
  pool: Record<string, unknown>[],
  url: URL,
): { items: Record<string, unknown>[]; total: number } {
  const groupId = url.searchParams.get('group_id')
  const tag = url.searchParams.get('tag')
  const authorId = url.searchParams.get('author_id')
  const status = url.searchParams.get('status')
  const rawSkip = Number(url.searchParams.get('skip') ?? 0)
  const skip = Number.isFinite(rawSkip) && rawSkip > 0 ? Math.trunc(rawSkip) : 0
  const rawLimit = Number(url.searchParams.get('limit') ?? 20)
  const limit = Number.isFinite(rawLimit) && rawLimit > 0 ? Math.min(Math.trunc(rawLimit), 100) : 20

  const filtered = pool.filter((post) => {
    if (groupId && post.group_id !== groupId) return false
    if (authorId && post.author_id !== authorId) return false
    if (tag && !(Array.isArray(post.tags) && (post.tags as unknown[]).includes(tag))) return false
    if (status && post.status !== status) return false
    return true
  })
  return { items: filtered.slice(skip, skip + limit), total: filtered.length }
}

export function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })
}

export interface FixtureApiOptions {
  authMe?: 'user' | 'unauth'
  user?: Record<string, unknown>
  userPosts?: Record<string, unknown>[]
  posts?: Record<string, unknown>[]
  groups?: unknown[]
  tags?: unknown[]
  links?: unknown[]
  stats?: unknown
  siteConfig?: unknown
  comments?: unknown
  avatars?: Record<string, string[]> | null
  adminSiteConfig?: unknown
  auditLogs?: unknown
}

const FIXTURE_API =
  /\/api\/(?:auth\/(?:me|token)|site-config|stats\/summary|services\/avatar|posts|comments|likes|groups|tags|links|users|admin\/site-config|admin\/task-schedules|admin\/tasks|tasks)(?:\/|\?|$)/

function postDetail(item: Record<string, unknown>): Record<string, unknown> {
  return {
    ...item,
    content: item.content ?? FIXTURE_CONTENT,
    updated_at: item.updated_at ?? item.created_at ?? '2026-09-20T10:00:00',
  }
}

export async function stubFixtureApi(page: Page, options: FixtureApiOptions = {}): Promise<void> {
  const user = options.user ?? FIXTURE_USER
  const userPosts = options.userPosts ?? FIXTURE_POSTS.slice(0, 2)
  const posts = options.posts ?? FIXTURE_POSTS
  const tags = options.tags ?? FIXTURE_TAGS
  const groups = options.groups ?? [FIXTURE_GROUP]
  const links = options.links ?? FIXTURE_LINKS

  await page.route(FIXTURE_API, async (route) => {
    const request = route.request()
    const method = request.method()
    const url = new URL(request.url())
    const path = url.pathname

    if (path === '/api/auth/token') {
      // 默认桩只给「密码错误」：需要成功登录的用例会自己注册更具体的 token 桩（后注册优先）
      await json(route, 401, { detail: '用户名或密码错误' })
      return
    }

    if (path === '/api/auth/me') {
      if (options.authMe === 'unauth') {
        await json(route, 401, { detail: '无效的认证凭证' })
        return
      }
      await json(route, 200, user)
      return
    }

    if (path === '/api/site-config') {
      await json(route, 200, options.siteConfig ?? FIXTURE_SITE_CONFIG)
      return
    }

    if (path === '/api/stats/summary') {
      await json(route, 200, options.stats ?? FIXTURE_STATS)
      return
    }

    if (path === '/api/services/avatar' || path === '/api/services/avatar/') {
      if (options.avatars === null) {
        await json(route, 404, { detail: 'Not Found' })
        return
      }
      const avatars: Record<string, unknown> = {}
      for (const [name, rows] of Object.entries(options.avatars ?? {})) {
        avatars[name] = { rows, updatedAt: '2026-09-20T10:00:00Z' }
      }
      await json(route, 200, { version: 1, avatars })
      return
    }
    if (path.startsWith('/api/services/avatar/')) {
      const name = decodeURIComponent(path.slice('/api/services/avatar/'.length))
      const rows = (options.avatars ?? {})[name]
      if (options.avatars !== null && rows) {
        await json(route, 200, { username: name, rows, updatedAt: '2026-09-20T10:00:00Z' })
      } else {
        await json(route, 404, { detail: '没有这个用户' })
      }
      return
    }

    if (path === '/api/groups/') {
      await json(route, 200, groups)
      return
    }
    if (path === '/api/tags/') {
      await json(route, 200, tags)
      return
    }
    if (path === '/api/links/') {
      await json(route, 200, links)
      return
    }

    if (path === '/api/tasks' || path === '/api/admin/task-schedules') {
      await json(route, 200, { items: [], total: 0 })
      return
    }
    if (path === '/api/admin/tasks/assignable-users') {
      await json(route, 200, { items: [], total: 0 })
      return
    }

    if (path === '/api/admin/site-config/audit-logs') {
      await json(route, 200, options.auditLogs ?? { logs: [], total: 0 })
      return
    }
    if (path === '/api/admin/site-config') {
      if (method === 'PUT') {
        await json(route, 200, { success: true })
        return
      }
      await json(route, 200, options.adminSiteConfig ?? {})
      return
    }

    if (path === '/api/users/me') {
      if (method === 'PUT') {
        const payload = JSON.parse(request.postData() ?? '{}') as Record<string, unknown>
        await json(route, 200, { ...user, ...payload })
        return
      }
      await json(route, 200, user)
      return
    }
    if (path.startsWith('/api/users/by-username/')) {
      const username = decodeURIComponent(path.slice('/api/users/by-username/'.length))
      if (username === String(user.username)) {
        await json(route, 200, user)
      } else {
        await json(route, 404, { detail: '用户不存在' })
      }
      return
    }

    if (path === '/api/posts/my') {
      await json(route, 200, queryPostsFixture(userPosts, url))
      return
    }
    if (path === '/api/posts/') {
      const authorId = url.searchParams.get('author_id')
      const pool = authorId ? userPosts : posts
      await json(route, 200, queryPostsFixture(pool, url))
      return
    }
    if (path.startsWith('/api/posts/')) {
      const raw = path.slice('/api/posts/'.length)
      const key = decodeURIComponent(raw.replace(/^slug\//, ''))
      const pool = [...posts, ...userPosts] as Record<string, unknown>[]
      const hit = pool.find((item) => item.slug === key || item.id === key)
      if (hit) {
        await json(route, 200, postDetail(hit))
      } else {
        await json(route, 404, { detail: '文章不存在' })
      }
      return
    }

    if (path.startsWith('/api/comments/post/')) {
      await json(route, 200, options.comments ?? { total: 0, comments: [] })
      return
    }
    if (path === '/api/comments') {
      await json(route, 201, { total: 0, comments: [] })
      return
    }

    if (path.startsWith('/api/likes/')) {
      const key = decodeURIComponent(path.split('/')[3] ?? '')
      const liked = method === 'POST'
      await json(
        route,
        method === 'POST' ? 201 : 200,
        { post_id: key, like_count: liked ? 1 : 0, is_liked: liked },
      )
      return
    }

    await json(route, 404, { detail: 'e2e 固定夹具没有这个接口' })
  })
}
