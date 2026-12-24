import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page, type Route } from './test'

import { scanViolations } from './a11y-known'
import { booted } from './helpers'

/**
 * FE-06 文章页互动：真实点赞 + 真实评论（提交 / 回复 / 分页 / 失败 / 429 / a11y）。
 *
 * 全部用 `page.route` 打桩，不依赖真账号与库内数据；假 id 只活在夹具里。
 * 断言钉的是契约事实：请求路径 / 方法 / 请求头（Bearer 与 X-Anonymous-Token）/
 * 请求体（匿名字段与 parent_id）/ 页面上的真实计数与错误原文。
 */

const POST_ID = 'p-1'
const SLUG = 'fixture-post'

const ARTICLE = {
  id: POST_ID,
  slug: SLUG,
  title: '互动夹具文章',
  content: '# 互动夹具\n\n正文段落。',
  introduction: '摘要',
  cover_image: null,
  status: 'published',
  author_id: 'u-1',
  author_name: '作者甲',
  author_username: 'author',
  author_avatar: null,
  author_type: 'user',
  tags: ['像素'],
  group_id: 'g-1',
  group_name: '技术',
  view_count: 4,
  like_count: 0,
  created_at: '2026-09-20T10:00:00',
  updated_at: '2026-09-20T10:00:00',
  published_at: '2026-09-20T10:00:00',
}

const USER = {
  id: 'u-1',
  username: 'e2e_user',
  email: 'e2e@example.com',
  display_name: '测试用户',
  avatar_url: null,
  bio: null,
  user_type: 'user',
  is_active: true,
  is_superuser: false,
  created_at: '2026-01-01T00:00:00Z',
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

function comment(over: Record<string, unknown> = {}) {
  return {
    id: 'c-1',
    post_id: POST_ID,
    author: { id: 'u-1', username: 'alice', display_name: '阿丽' },
    content: '一条评论',
    parent_id: null,
    is_deleted: false,
    created_at: '2026-09-20T10:00:00Z',
    updated_at: '2026-09-20T10:00:00Z',
    replies: [],
    reply_count: 0,
    total_reply_count: 0,
    ...over,
  }
}

async function stubShell(page: Page): Promise<void> {
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await page.route('**/api/site-config', (route) => json(route, 200, {}))
  await page.route('**/site.config.json', (route) => json(route, 200, {}))
  await page.route(/\/api\/services\/avatar\//, (route) => json(route, 404, { detail: 'Not Found' }))
}

async function loggedIn(page: Page): Promise<void> {
  await page.addInitScript((u) => {
    localStorage.setItem('synthspark-token', 'jwt-1')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(u))
  }, USER)
  await page.route(/\/api\/auth\/me$/, (route) => json(route, 200, USER))
}

async function stubArticle(
  page: Page,
  comments: { total: number; comments: unknown[] } = { total: 0, comments: [] },
): Promise<void> {
  await page.route(/\/api\/posts\//, (route) => json(route, 200, ARTICLE))
  await page.route(/\/api\/comments\/post\//, (route) => json(route, 200, comments))
}

function header(route: Route, name: string): string | null {
  return route.request().headers()[name.toLowerCase()] ?? null
}

test.describe('点赞（FE-06）', () => {
  test('匿名点赞：首次 POST 持久化 anonymous_token，刷新后读回已点赞，取消带 X-Anonymous-Token', async ({
    page,
  }) => {
    await stubShell(page)
    await stubArticle(page)

    let serverLiked = false
    const seen: { method: string; auth: string | null; anon: string | null }[] = []
    await page.route(/\/api\/likes\//, async (route) => {
      const method = route.request().method()
      const path = new URL(route.request().url()).pathname
      const auth = header(route, 'authorization')
      const anon = header(route, 'x-anonymous-token')
      seen.push({ method, auth, anon })
      if (path.endsWith('/status')) {
        await json(route, 200, {
          post_id: POST_ID,
          like_count: serverLiked ? 1 : 0,
          is_liked: serverLiked && anon === 'anon-1',
        })
        return
      }
      if (method === 'POST') {
        serverLiked = true
        await json(route, 201, {
          post_id: POST_ID,
          like_count: 1,
          is_liked: true,
          anonymous_token: 'anon-1',
        })
        return
      }
      if (method === 'DELETE') {
        serverLiked = false
        await json(route, 200, { post_id: POST_ID, like_count: 0, is_liked: false })
        return
      }
      await route.fallback()
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    const likeBtn = page.locator('[data-testid="action-like"]')
    await expect(likeBtn).toContainText('点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('0')

    // 首次点赞：匿名、无令牌 → 服务端下发 anonymous_token
    await likeBtn.click()
    await expect(likeBtn).toContainText('已点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('1')
    expect(
      await page.evaluate(() => localStorage.getItem('synthspark-anonymous-like-token')),
    ).toBe('anon-1')
    expect(seen[1]).toEqual({ method: 'POST', auth: null, anon: null })

    // 刷新：带着持久化的匿名令牌查状态，读回「已点赞 / 1」
    await page.reload()
    await booted(page)
    await expect(likeBtn).toContainText('已点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('1')
    expect(seen[seen.length - 1]).toEqual({ method: 'GET', auth: null, anon: 'anon-1' })

    // 取消点赞：DELETE 带 X-Anonymous-Token；不出现 Bearer
    await likeBtn.click()
    await expect(likeBtn).toContainText('点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('0')
    expect(seen[seen.length - 1]).toEqual({ method: 'DELETE', auth: null, anon: 'anon-1' })
    expect(seen.every((call) => call.auth === null)).toBe(true)
  })

  test('登录用户点赞与取消：只带 Bearer，不带旧的匿名令牌', async ({ page }) => {
    await stubShell(page)
    await stubArticle(page)
    await loggedIn(page)
    await page.addInitScript(() => {
      localStorage.setItem('synthspark-anonymous-like-token', 'anon-old')
    })

    let serverLiked = true
    const seen: { method: string; auth: string | null; anon: string | null }[] = []
    await page.route(/\/api\/likes\//, async (route) => {
      const method = route.request().method()
      const path = new URL(route.request().url()).pathname
      seen.push({
        method,
        auth: header(route, 'authorization'),
        anon: header(route, 'x-anonymous-token'),
      })
      if (path.endsWith('/status')) {
        await json(route, 200, {
          post_id: POST_ID,
          like_count: serverLiked ? 5 : 4,
          is_liked: serverLiked,
        })
        return
      }
      if (method === 'DELETE') {
        serverLiked = false
        await json(route, 200, { post_id: POST_ID, like_count: 4, is_liked: false })
        return
      }
      if (method === 'POST') {
        serverLiked = true
        await json(route, 201, { post_id: POST_ID, like_count: 5, is_liked: true })
        return
      }
      await route.fallback()
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await expect(page.locator('[data-testid="action-like"]')).toContainText('已点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('5')
    await expect(page.locator('[data-testid="action-like"]')).toHaveClass(/\bon\b/)
    await expect(page.locator('[data-testid="action-like"]')).toHaveCSS(
      'color',
      'rgb(255, 92, 138)',
    )
    await expect(page.locator('[data-testid="action-like"]')).toHaveCSS(
      'border-top-color',
      'rgb(255, 92, 138)',
    )

    await page.click('[data-testid="action-like"]')
    await expect(page.locator('[data-testid="action-like"]')).toContainText('点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('4')
    expect(seen[seen.length - 1]).toEqual({ method: 'DELETE', auth: 'Bearer jwt-1', anon: null })
    expect(seen.every((call) => call.auth === 'Bearer jwt-1')).toBe(true)
    expect(seen.every((call) => call.anon === null)).toBe(true)
  })

  test('登录态变化：匿名态登录后重新读取点赞状态（Bearer）并更新计数', async ({ page }) => {
    await stubShell(page)
    await stubArticle(page)

    const statusCalls: (string | null)[] = []
    await page.route(/\/api\/likes\//, async (route) => {
      const auth = header(route, 'authorization')
      statusCalls.push(auth)
      await json(route, 200, {
        post_id: POST_ID,
        like_count: auth === 'Bearer jwt-1' ? 3 : 0,
        is_liked: auth === 'Bearer jwt-1',
      })
    })
    await page.route(/\/api\/auth\/token$/, (route) =>
      json(route, 200, {
        access_token: 'jwt-1',
        refresh_token: 'refresh-1',
        token_type: 'bearer',
        expires_in: 3600,
        user: USER,
      }),
    )
    await page.route(/\/api\/auth\/me$/, (route) => json(route, 200, USER))

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await expect(page.locator('[data-testid="action-like"]')).toContainText('点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('0')

    // 走真实登录弹窗路径（暂停菜单 → 登录）
    await page.keyboard.press('p')
    await page.click('[data-testid="pause-account"]')
    await expect(page.locator('[data-testid="login-dialog"]')).toBeVisible()
    await page.fill('[data-testid="login-username"]', 'e2e_user')
    await page.fill('[data-testid="login-password"]', 'pw')
    await page.click('[data-testid="login-submit"]')

    await expect(page.locator('[data-testid="action-like"]')).toContainText('已点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('3')
    expect(statusCalls.length).toBeGreaterThanOrEqual(2)
    expect(statusCalls[statusCalls.length - 1]).toBe('Bearer jwt-1')
  })

  test('点赞失败与 429：展示后端 detail 原文，不翻转状态/计数，无未捕获异常', async ({ page }) => {
    await stubShell(page)
    await stubArticle(page)

    const errors: string[] = []
    page.on('pageerror', (error) => errors.push(String(error)))

    let reply: { status: number; body: unknown } = {
      status: 429,
      body: { detail: '点赞太频繁，请稍后再试' },
    }
    await page.route(/\/api\/likes\//, async (route) => {
      if (route.request().method() === 'GET') {
        await json(route, 200, { post_id: POST_ID, like_count: 2, is_liked: false })
        return
      }
      await json(route, reply.status, reply.body)
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    const likeBtn = page.locator('[data-testid="action-like"]')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('2')

    await likeBtn.click()
    await expect(page.locator('[data-testid="like-error"]')).toContainText(
      '点赞太频繁，请稍后再试',
    )
    await expect(page.locator('[data-testid="like-error"]')).toHaveCSS(
      'border-left-color',
      'rgb(18, 58, 82)',
    )
    await expect(page.locator('[data-testid="like-error"]')).toHaveCSS(
      'border-left-width',
      '3px',
    )
    await expect(page.locator('[data-testid="like-error"]')).toHaveCSS('color', 'rgb(27, 90, 125)')
    await expect(likeBtn).toContainText('点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('2')

    reply = { status: 500, body: { detail: '点赞服务暂时不可用' } }
    await likeBtn.click()
    await expect(page.locator('[data-testid="like-error"]')).toContainText('点赞服务暂时不可用')
    await expect(likeBtn).toContainText('点赞')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('2')

    expect(errors).toEqual([])
  })
})

test.describe('评论（FE-06）', () => {
  test('匿名评论：称呼必填、邮箱可选且校验；成功提交后插入列表、总数更新、表单清空', async ({
    page,
  }) => {
    await stubShell(page)
    await stubArticle(page)

    const posts: { body: Record<string, unknown>; auth: string | null }[] = []
    await page.route(/\/api\/comments$/, async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback()
        return
      }
      const body = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>
      posts.push({ body, auth: header(route, 'authorization') })
      await json(
        route,
        201,
        comment({
          id: 'c-new',
          content: body.content,
          author: { id: 'anon', username: String(body.author_name), display_name: '路人甲' },
          created_at: '2026-09-21T08:00:00Z',
          updated_at: '2026-09-21T08:00:00Z',
        }),
      )
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('0')
    await expect(page.locator('.record-empty')).toContainText('还没有人留言')

    await page.fill('[data-testid="comment-content"]', '路过留个脚印')
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toContainText('匿名评论需要填写称呼')
    await expect(page.locator('[data-testid="comment-error"]')).toHaveCSS(
      'border-left-color',
      'rgb(18, 58, 82)',
    )
    await expect(page.locator('[data-testid="comment-error"]')).toHaveCSS(
      'border-left-width',
      '3px',
    )
    await expect(page.locator('[data-testid="comment-error"]')).toHaveCSS(
      'color',
      'rgb(27, 90, 125)',
    )
    expect(posts).toHaveLength(0)

    await page.fill('[data-testid="comment-author-name"]', '路人甲')
    await page.fill('[data-testid="comment-author-email"]', 'not-an-email')
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toContainText('邮箱格式不正确')
    expect(posts).toHaveLength(0)

    await page.fill('[data-testid="comment-author-email"]', 'guest@example.com')
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-c-new"]')).toContainText('路过留个脚印')
    await expect(page.locator('[data-testid="comment-c-new"]')).toContainText('路人甲')
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('1')
    await expect(page.locator('[data-testid="comments-total"]')).toHaveText('1')
    await expect(page.locator('[data-testid="comment-notice"]')).toHaveText('评论已提交')
    await expect(page.locator('[data-testid="comment-content"]')).toHaveValue('')
    await expect(page.locator('[data-testid="comment-author-name"]')).toHaveValue('路人甲')

    expect(posts[0]).toEqual({
      auth: null,
      body: {
        post_id: POST_ID,
        content: '路过留个脚印',
        author_name: '路人甲',
        author_email: 'guest@example.com',
      },
    })

    // 超长内容：前端先拦（≥2000 字），不发请求
    await page.fill('[data-testid="comment-content"]', '字'.repeat(2001))
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toContainText(
      '评论内容不能超过 2000 字',
    )
    expect(posts).toHaveLength(1)
  })

  test('登录用户评论与回复：匿名字段隐藏；回复带 parent_id 挂到父评论下；第三层不再给回复按钮', async ({
    page,
  }) => {
    await stubShell(page)
    await loggedIn(page)

    const reply2 = comment({
      id: 'r-2',
      parent_id: 'r-1',
      author: { id: 'u-3', username: 'carol', display_name: '小卡' },
      content: '三层回复',
      created_at: '2026-09-20T10:02:00Z',
    })
    const reply1 = comment({
      id: 'r-1',
      parent_id: 'c-1',
      author: { id: 'u-2', username: 'bob', display_name: '小波' },
      content: '二层回复',
      created_at: '2026-09-20T10:01:00Z',
      replies: [reply2],
      reply_count: 1,
      total_reply_count: 1,
    })
    const top1 = comment({
      id: 'c-1',
      content: '一层评论',
      replies: [reply1],
      reply_count: 1,
      total_reply_count: 2,
    })
    await stubArticle(page, { total: 2, comments: [top1, comment({ id: 'c-2', content: '另一条' })] })

    const posts: { body: Record<string, unknown>; auth: string | null }[] = []
    let seq = 0
    await page.route(/\/api\/comments$/, async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback()
        return
      }
      const body = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>
      posts.push({ body, auth: header(route, 'authorization') })
      seq += 1
      const parentId = body.parent_id as string | undefined
      await json(
        route,
        201,
        comment({
          id: parentId ? `r-new-${seq}` : `c-new-${seq}`,
          parent_id: parentId ?? null,
          content: body.content,
          author: { id: USER.id, username: USER.username, display_name: USER.display_name },
          created_at: `2026-09-21T08:0${seq}:00Z`,
        }),
      )
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await expect(page.locator('[data-testid="comment-author-name"]')).toHaveCount(0)
    await expect(page.locator('[data-testid="comment-identity"]')).toContainText('测试用户')
    await expect(page.locator('[data-testid="comment-c-1"]')).toBeVisible()
    await expect(page.locator('[data-testid="comment-r-1"]')).toBeVisible()
    await expect(page.locator('[data-testid="comment-r-2"]')).toBeVisible()
    // 最多三层：顶层与第二层能给回复按钮，第三层没有
    await expect(page.locator('[data-testid="reply-c-1"]')).toHaveCount(1)
    await expect(page.locator('[data-testid="reply-r-1"]')).toHaveCount(1)
    await expect(page.locator('[data-testid="reply-r-2"]')).toHaveCount(0)

    // 顶层评论：不带匿名字段、不带 parent_id
    await page.fill('[data-testid="comment-content"]', '顶层新评论')
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-c-new-1"]')).toContainText('顶层新评论')
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('3')
    expect(posts[0]).toEqual({
      auth: 'Bearer jwt-1',
      body: { post_id: POST_ID, content: '顶层新评论' },
    })

    // 回复第二层评论：带 parent_id，挂到 comment-r-1 下面
    await page.click('[data-testid="reply-r-1"]')
    await expect(page.locator('[data-testid="reply-banner"]')).toContainText('回复 @小波')
    await expect(page.locator('[data-testid="comment-content"]')).toBeFocused()
    await page.fill('[data-testid="comment-content"]', '回复二层')
    await expect(page.locator('[data-testid="comment-submit"]')).toContainText('提交回复')
    await page.click('[data-testid="comment-submit"]')
    await expect(
      page.locator('[data-testid="comment-r-1"] [data-testid="comment-r-new-2"]'),
    ).toContainText('回复二层')
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('3')
    await expect(page.locator('[data-testid="comment-notice"]')).toHaveText('回复已提交')
    await expect(page.locator('[data-testid="reply-banner"]')).toHaveCount(0)
    expect(posts[1]).toEqual({
      auth: 'Bearer jwt-1',
      body: { post_id: POST_ID, content: '回复二层', parent_id: 'r-1' },
    })
  })

  test('评论失败：429 / 嵌套过深 / 未发布文章都显示后端 detail 原文，输入不清空', async ({
    page,
  }) => {
    await stubShell(page)
    await stubArticle(page)

    const errors: string[] = []
    page.on('pageerror', (error) => errors.push(String(error)))

    let reply: { status: number; body: unknown } = {
      status: 429,
      body: { detail: '评论太频繁，请稍后再试' },
    }
    await page.route(/\/api\/comments$/, async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback()
        return
      }
      await json(route, reply.status, reply.body)
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await page.fill('[data-testid="comment-content"]', '保留的内容')
    await page.fill('[data-testid="comment-author-name"]', '访客')

    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toContainText(
      '评论太频繁，请稍后再试',
    )
    await expect(page.locator('[data-testid="comment-content"]')).toHaveValue('保留的内容')
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('0')

    reply = {
      status: 400,
      body: { detail: '评论嵌套层数超过限制（最多3层）' },
    }
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toContainText(
      '评论嵌套层数超过限制（最多3层）',
    )

    reply = { status: 400, body: { detail: '只能评论已发布的文章' } }
    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toContainText('只能评论已发布的文章')
    await expect(page.locator('[data-testid="comment-content"]')).toHaveValue('保留的内容')
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('0')
    expect(errors).toEqual([])
  })

  test('评论分页：总数显示 total，首页 20 条，加载更多拿下一页并追加', async ({ page }) => {
    await stubShell(page)
    const all = Array.from({ length: 25 }, (_, i) =>
      comment({
        id: `c-${String(i + 1).padStart(2, '0')}`,
        content: `第 ${i + 1} 条评论`,
        created_at: `2026-09-${String((i % 28) + 1).padStart(2, '0')}T10:00:00Z`,
      }),
    )
    const pages: { page: string; pageSize: string }[] = []
    await page.route(/\/api\/posts\//, (route) => json(route, 200, ARTICLE))
    await page.route(/\/api\/comments\/post\//, async (route) => {
      const query = new URL(route.request().url()).searchParams
      const pageNo = query.get('page') ?? '1'
      pages.push({ page: pageNo, pageSize: query.get('page_size') ?? '' })
      const slice = pageNo === '1' ? all.slice(0, 20) : all.slice(20)
      await json(route, 200, { total: 25, comments: slice })
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await expect(page.locator('[data-testid="comments-total"]')).toHaveText('25')
    await expect(page.locator('[data-testid="comment-count"]')).toHaveText('25')
    await expect(page.locator('.record[data-depth="0"]')).toHaveCount(20)
    await expect(page.locator('[data-testid="comments-more"]')).toContainText('还有 5 条')

    await page.click('[data-testid="comments-more"]')
    await expect(page.locator('.record[data-depth="0"]')).toHaveCount(25)
    await expect(page.locator('[data-testid="comment-c-25"]')).toContainText('第 25 条评论')
    await expect(page.locator('[data-testid="comments-more"]')).toHaveCount(0)
    await expect(page.locator('[data-testid="comments-total"]')).toHaveText('25')
    expect(pages).toEqual([
      { page: '1', pageSize: '20' },
      { page: '2', pageSize: '20' },
    ])
  })

  test('评论加载失败可重试；加载更多失败保留已加载评论并可重试', async ({ page }) => {
    await stubShell(page)
    await page.route(/\/api\/posts\//, (route) => json(route, 200, ARTICLE))

    let commentCalls = 0
    await page.route(/\/api\/comments\/post\//, async (route) => {
      commentCalls += 1
      const pageNo = new URL(route.request().url()).searchParams.get('page') ?? '1'
      if (commentCalls === 1) {
        await json(route, 500, { detail: '评论服务暂时不可用' })
        return
      }
      if (pageNo === '1' || commentCalls === 2) {
        await json(route, 200, {
          total: 3,
          comments: [
            comment({ id: 'c-1', content: '第一条' }),
            comment({ id: 'c-2', content: '第二条' }),
          ],
        })
        return
      }
      if (commentCalls === 3) {
        await json(route, 504, { detail: '第二页超时' })
        return
      }
      await json(route, 200, { total: 3, comments: [comment({ id: 'c-3', content: '第三条' })] })
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    // 评论失败不影响正文
    await expect(page.locator('.doc-title')).toHaveText('互动夹具文章')
    await expect(page.locator('[data-testid="comments-error"]')).toContainText(
      '评论服务暂时不可用',
    )

    await page.click('[data-testid="comments-retry"]')
    await expect(page.locator('[data-testid="comment-c-1"]')).toContainText('第一条')
    await expect(page.locator('[data-testid="comment-c-2"]')).toContainText('第二条')
    await expect(page.locator('[data-testid="comments-total"]')).toHaveText('3')
    await expect(page.locator('[data-testid="comments-error"]')).toHaveCount(0)

    await page.click('[data-testid="comments-more"]')
    await expect(page.locator('[data-testid="comments-more-error"]')).toContainText('第二页超时')
    await expect(page.locator('[data-testid="comment-c-1"]')).toContainText('第一条')

    await page.click('[data-testid="comments-more-retry"]')
    await expect(page.locator('[data-testid="comment-c-3"]')).toContainText('第三条')
    await expect(page.locator('[data-testid="comments-more-error"]')).toHaveCount(0)
    await expect(page.locator('[data-testid="comments-more"]')).toHaveCount(0)
  })

  test('a11y：文章页评论区与错误态无已知清单之外的违规', async ({ page }) => {
    await stubShell(page)
    await stubArticle(page, {
      total: 1,
      comments: [
        comment({
          id: 'c-1',
          content: '有一层回复的评论',
          replies: [comment({ id: 'r-1', parent_id: 'c-1', content: '二层回复' })],
          reply_count: 1,
          total_reply_count: 1,
        }),
      ],
    })

    await page.goto(`/post/${SLUG}`)
    await booted(page)
    await expect(page.locator('[data-testid="comment-form"]')).toBeVisible()

    const clean = scanViolations(await new AxeBuilder({ page }).analyze())
    expect(clean.violations, `空表单时出现违规：${JSON.stringify(clean.violations)}`).toEqual([])

    await page.click('[data-testid="comment-submit"]')
    await expect(page.locator('[data-testid="comment-error"]')).toBeVisible()
    const withError = scanViolations(await new AxeBuilder({ page }).analyze())
    expect(
      withError.violations,
      `错误态出现违规：${JSON.stringify(withError.violations)}`,
    ).toEqual([])
  })
})
