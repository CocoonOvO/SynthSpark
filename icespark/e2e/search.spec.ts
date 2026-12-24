import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page, type Route } from './test'

import { scanViolations } from './a11y-known'
import { booted, press } from './helpers'

/**
 * FE-06 独立搜索页 `/search`：URL 驱动、类型筛选、分页、竞态、结果跳转、
 * 暂停菜单入口与 a11y。全部 `page.route` 打桩，不依赖后端数据。
 */

const HIT_POST = {
  id: 'p-1',
  title: '像素艺术入门',
  slug: 'pixel-art',
  status: 'published',
  introduction: '一篇关于像素画的文章',
  cover_image: null,
  author_id: 'u-1',
  author_name: '作者甲',
  author_username: 'author',
  author_avatar: null,
  author_type: 'user',
  tags: ['像素'],
  group_id: 'g-1',
  group_name: '技术',
  view_count: 12,
  like_count: 3,
  created_at: '2026-09-20T10:00:00Z',
  published_at: '2026-09-20T10:00:00Z',
}

const HIT_COMMENT = {
  id: 'cm-1',
  post_id: 'p-comment',
  content: '评论里也提到了像素',
  author_id: 'u-2',
  author_name: '评论者',
  author_display_name: '评论者',
  author_avatar_url: null,
  parent_id: null,
  created_at: '2026-09-21T10:00:00Z',
}

const HIT_USER = {
  id: 'u-1',
  username: 'alice',
  display_name: '阿丽',
  avatar_url: null,
  bio: '写像素画的人',
  user_type: 'user',
  created_at: '2026-01-01T00:00:00Z',
}

const HIT_TAG = {
  id: 't-1',
  name: '像素',
  description: '像素艺术',
  color: null,
  post_count: 4,
  created_at: '2026-01-01T00:00:00Z',
}

const HIT_GROUP = {
  id: 'g-1',
  name: '技术',
  description: '技术分组',
  icon: null,
  post_count: 2,
  created_at: '2026-01-01T00:00:00Z',
}

const EMPTY = { total: 0, posts: [], comments: [], users: [], tags: [], groups: [] }

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

function postHit(over: Record<string, unknown> = {}) {
  return { ...HIT_POST, ...over }
}

async function stubShell(page: Page): Promise<void> {
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await page.route('**/api/site-config', (route) => json(route, 200, {}))
  await page.route('**/site.config.json', (route) => json(route, 200, {}))
  await page.route(/\/api\/services\/avatar\//, (route) => json(route, 404, { detail: 'Not Found' }))
}

function paramsOf(route: Route): URLSearchParams {
  return new URL(route.request().url()).searchParams
}

test.describe('搜索页：URL 驱动与分页', () => {
  test('深链接 q/type/page 带进请求；翻页、切类型、提交新词都回写 URL 并重发', async ({
    page,
  }) => {
    await stubShell(page)
    const calls: Record<string, string>[] = []
    await page.route(/\/api\/search\//, async (route) => {
      const params = paramsOf(route)
      calls.push(Object.fromEntries(params.entries()))
      const q = params.get('q')
      const type = params.get('type')
      const offset = Number(params.get('offset'))
      if (q === '像素' && type === 'posts') {
        const title = offset === 20 ? '第二页文章' : offset === 40 ? '第三页文章' : '第一页文章'
        await json(route, 200, {
          total: 45,
          posts: [postHit({ title, slug: `page-${offset}` })],
        })
        return
      }
      if (q === '像素' && type === 'comments') {
        await json(route, 200, { total: 1, comments: [HIT_COMMENT] })
        return
      }
      await json(route, 200, EMPTY)
    })

    await page.goto('/search?q=像素&type=posts&page=2')
    await booted(page)
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第二页文章')
    expect(calls[0]).toMatchObject({
      q: '像素',
      type: 'posts',
      limit: '20',
      offset: '20',
    })
    await expect(page.locator('[data-testid="search-count"]')).toContainText(
      '共 45 条结果 · 第 2 / 3 页',
    )
    await expect(page.locator('[data-testid="search-page-info"]')).toHaveText('PAGE 2 / 3')
    await expect(page.locator('[data-testid="search-prev"]')).toBeVisible()
    await expect(page.locator('[data-testid="search-next"]')).toBeVisible()

    await page.click('[data-testid="search-next"]')
    await expect(page).toHaveURL((url) => url.searchParams.get('page') === '3')
    await expect(page.locator('[data-testid="search-page-info"]')).toHaveText('PAGE 3 / 3')
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第三页文章')
    await expect(page.locator('[data-testid="search-next"]')).toHaveCount(0)
    expect(calls[calls.length - 1]).toMatchObject({ q: '像素', type: 'posts', offset: '40' })

    await page.click('[data-testid="search-prev"]')
    await expect(page).toHaveURL((url) => url.searchParams.get('page') === '2')
    expect(calls[calls.length - 1]).toMatchObject({ q: '像素', type: 'posts', offset: '20' })

    // 切类型：page 归 1，type 写回 URL，旧类型分区消失
    await page.click('[data-testid="search-type-comments"]')
    await expect(page).toHaveURL(
      (url) => url.searchParams.get('type') === 'comments' && !url.searchParams.has('page'),
    )
    await expect(page.locator('[data-testid="search-comment-0"]')).toContainText('评论里也提到了像素')
    await expect(page.locator('[data-testid="search-section-posts"]')).toHaveCount(0)
    await expect(page.locator('[data-testid="search-type-comments"]')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(calls[calls.length - 1]).toMatchObject({ q: '像素', type: 'comments', offset: '0' })

    // 提交新关键词：URL 的 q 更新、page 清掉、保留当前类型
    await page.fill('[data-testid="search-input"]', ' 新词 ')
    await page.click('[data-testid="search-submit"]')
    await expect(page).toHaveURL(
      (url) =>
        url.searchParams.get('q') === '新词' &&
        url.searchParams.get('type') === 'comments' &&
        !url.searchParams.has('page'),
    )
    await expect(page.locator('[data-testid="search-empty"]')).toBeVisible()
  })
})

test.describe('搜索页：空态 / 校验 / 错误重试 / 竞态', () => {
  test('空查询不发请求、非法 type/page 归一；空提交与超长关键词当场拦截；错误可重试', async ({
    page,
  }) => {
    await stubShell(page)
    let calls = 0
    let fail = true
    await page.route(/\/api\/search\//, async (route) => {
      calls += 1
      const q = paramsOf(route).get('q')
      if (q === '错误') {
        if (fail) await json(route, 500, { detail: '搜索后端开小差' })
        else await json(route, 200, { total: 1, posts: [postHit()] })
        return
      }
      await json(route, 200, EMPTY)
    })

    await page.goto('/search')
    await booted(page)
    await expect(page.locator('[data-testid="search-idle"]')).toBeVisible()
    await expect(page.locator('[data-testid="search-type-all"]')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(calls).toBe(0)

    await page.goto('/search?q=&type=bogus&page=-3')
    await booted(page)
    await expect(page.locator('[data-testid="search-idle"]')).toBeVisible()
    await expect(page.locator('[data-testid="search-type-all"]')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(calls).toBe(0)

    await page.fill('[data-testid="search-input"]', '   ')
    await page.click('[data-testid="search-submit"]')
    await expect(page.locator('[data-testid="search-query-error"]')).toContainText(
      '请输入搜索关键词',
    )
    await expect(page.locator('[data-testid="search-query-error"]')).toHaveCSS(
      'border-left-color',
      'rgb(18, 58, 82)',
    )
    await expect(page.locator('[data-testid="search-query-error"]')).toHaveCSS(
      'border-left-width',
      '3px',
    )
    await expect(page.locator('[data-testid="search-query-error"]')).toHaveCSS(
      'color',
      'rgb(27, 90, 125)',
    )
    expect(calls).toBe(0)

    await page.goto(`/search?q=${'a'.repeat(101)}`)
    await booted(page)
    await expect(page.locator('[data-testid="search-error"]')).toContainText(
      '搜索关键词不能超过 100 字',
    )
    expect(calls).toBe(0)

    await page.goto('/search?q=没有')
    await booted(page)
    await expect(page.locator('[data-testid="search-empty"]')).toContainText('没有找到相关结果')
    expect(calls).toBe(1)

    await page.goto('/search?q=错误')
    await booted(page)
    await expect(page.locator('[data-testid="search-error"]')).toContainText('搜索后端开小差')
    fail = false
    await page.click('[data-testid="search-retry"]')
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('像素艺术入门')
    await expect(page.locator('[data-testid="search-error"]')).toHaveCount(0)
    expect(calls).toBe(3)
  })

  test('竞态：先发后到的旧响应不覆盖新查询的结果', async ({ page }) => {
    await stubShell(page)
    let firstSeen = false
    let releaseFirst!: () => void
    await page.route(/\/api\/search\//, async (route) => {
      const q = paramsOf(route).get('q')
      if (q === 'first') {
        firstSeen = true
        await new Promise<void>((resolve) => {
          releaseFirst = resolve
        })
        await json(route, 200, { total: 1, posts: [postHit({ title: '第一个结果', slug: 'first' })] })
        return
      }
      await json(route, 200, { total: 1, posts: [postHit({ title: '第二个结果', slug: 'second' })] })
    })

    await page.goto('/search?q=first')
    await expect(page.locator('[data-testid="search-loading"]')).toBeVisible()
    await expect.poll(() => firstSeen).toBe(true)

    await page.fill('[data-testid="search-input"]', 'second')
    await page.click('[data-testid="search-submit"]')
    await expect(page).toHaveURL((url) => url.searchParams.get('q') === 'second')
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第二个结果')
    await expect(page.locator('[data-testid="search-loading"]')).toHaveCount(0)

    releaseFirst()
    await page.waitForTimeout(150)
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第二个结果')
    await expect(page.locator('[data-testid="search-page"]')).not.toContainText('第一个结果')
    await expect(page.locator('[data-testid="search-loading"]')).toHaveCount(0)
  })
})

test.describe('搜索页：结果类型与跳转', () => {
  test('五类结果都能渲染并跳到对应路由（文章 / 评论 / 用户 / 标签 / 分组）', async ({ page }) => {
    await stubShell(page)
    await page.route(/\/api\//, async (route) => {
      const path = new URL(route.request().url()).pathname
      // 只拦后端调用：`/src/api/*.ts` 这类 dev 模块请求也含 `/api/`，放行给 Vite
      if (!path.startsWith('/api/')) return route.fallback()
      if (path === '/api/search/') {
        await json(route, 200, {
          total: 5,
          posts: [postHit({ id: 'p-post', slug: 'hit-post', title: '文章命中' })],
          comments: [HIT_COMMENT],
          users: [HIT_USER],
          tags: [HIT_TAG],
          groups: [HIT_GROUP],
        })
        return
      }
      if (path === '/api/site-config') {
        await json(route, 200, {})
        return
      }
      if (path.startsWith('/api/services/avatar/')) {
        await json(route, 404, { detail: 'Not Found' })
        return
      }
      if (path.startsWith('/api/posts/slug/') || /^\/api\/posts\/[^/]+$/.test(path)) {
        const key = decodeURIComponent(path.replace(/^\/api\/posts\/(slug\/)?/, ''))
        await json(route, 200, {
          id: key === 'p-comment' ? 'p-comment' : 'p-post',
          slug: key,
          title: key === 'p-comment' ? '评论所属文章' : '文章命中',
          content: '# 正文\n\n内容。',
          status: 'published',
          author_id: 'u-1',
          author_name: '作者甲',
          author_username: 'author',
          author_type: 'user',
          view_count: 1,
          like_count: 0,
          created_at: '2026-09-20T10:00:00',
          updated_at: '2026-09-20T10:00:00',
        })
        return
      }
      if (path === '/api/posts/') {
        await json(route, 200, { items: [], total: 0 })
        return
      }
      if (path.startsWith('/api/comments/post/')) {
        await json(route, 200, { total: 0, comments: [] })
        return
      }
      if (path.startsWith('/api/likes/')) {
        await json(route, 200, { post_id: 'p-post', like_count: 0, is_liked: false })
        return
      }
      if (path.startsWith('/api/users/by-username/')) {
        await json(route, 200, HIT_USER)
        return
      }
      if (path === '/api/groups/' || path === '/api/tags/' || path === '/api/links/') {
        await json(route, 200, [])
        return
      }
      if (path === '/api/stats/summary') {
        await json(route, 200, { agent_count: 0, post_count: 0, total_views: 0 })
        return
      }
      await json(route, 200, {})
    })

    await page.goto('/search?q=命中')
    await booted(page)
    for (const section of ['posts', 'comments', 'users', 'tags', 'groups']) {
      await expect(page.locator(`[data-testid="search-section-${section}"]`)).toBeVisible()
    }
    await expect(page.locator('[data-testid="search-count"]')).toContainText('共 5 条结果')

    await page.click('[data-testid="search-post-0"]')
    await expect(page).toHaveURL(/\/post\/hit-post$/)
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'article')
    await expect(page.locator('.doc-title')).toHaveText('文章命中')

    await page.goto('/search?q=命中')
    await booted(page)
    await page.click('[data-testid="search-comment-0"]')
    await expect(page).toHaveURL(/\/post\/p-comment$/)
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'article')

    await page.goto('/search?q=命中')
    await booted(page)
    await page.click('[data-testid="search-user-0"]')
    await expect(page).toHaveURL(/\/user\/alice$/)
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'user')

    await page.goto('/search?q=命中')
    await booted(page)
    await page.click('[data-testid="search-tag-0"]')
    await expect(page).toHaveURL(
      (url) => url.pathname === '/posts' && url.searchParams.get('tag') === '像素',
    )
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'posts')

    await page.goto('/search?q=命中')
    await booted(page)
    await page.click('[data-testid="search-group-0"]')
    await expect(page).toHaveURL(
      (url) => url.pathname === '/posts' && url.searchParams.get('group') === '技术',
    )
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'posts')
  })
})

test.describe('暂停菜单 → 独立搜索页', () => {
  async function stubHomeAndSearch(page: Page): Promise<void> {
    await stubShell(page)
    await page.route(/\/api\/(groups|links|posts|stats|tags)\//, async (route) => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/posts/') await json(route, 200, { items: [], total: 0 })
      else if (path === '/api/stats/summary') {
        await json(route, 200, { agent_count: 0, post_count: 0, total_views: 0 })
      } else await json(route, 200, [])
    })
    await page.route(/\/api\/search\//, async (route) => {
      const params = paramsOf(route)
      const q = params.get('q')
      if (q !== '命中') {
        await json(route, 200, EMPTY)
        return
      }
      if (params.get('type') === 'all') {
        await json(route, 200, {
          total: 2,
          posts: [
            postHit({ id: 'p-1', slug: 'hit-one', title: '全部结果一' }),
            postHit({ id: 'p-2', slug: 'hit-two', title: '全部结果二' }),
          ],
        })
        return
      }
      await json(route, 200, {
        total: 1,
        posts: [postHit({ id: 'h-1', slug: 'hit-one', title: '命中一' })],
      })
    })
  }

  test('鼠标：点「查看全部结果」关菜单并跳到 /search?q=', async ({ page }) => {
    await stubHomeAndSearch(page)
    await page.goto('/')
    await booted(page)
    await page.keyboard.press('p')
    await page.click('[data-testid="pause-search"]')
    await page.fill('[data-testid="pause-search-input"]', '命中')
    await expect(page.locator('[data-testid="pause-hit-0"]')).toContainText('命中一')

    await page.click('[data-testid="pause-search-all"]')
    await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
    await expect(page).toHaveURL((url) => url.pathname === '/search' && url.searchParams.get('q') === '命中')
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'search')
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('全部结果一')
    await expect(page.locator('[data-testid="search-post-1"]')).toContainText('全部结果二')
  })

  test('键盘：↓ 选到末项「查看全部结果」回车跳搜索页', async ({ page }) => {
    await stubHomeAndSearch(page)
    await page.goto('/')
    await booted(page)
    await press(page, 'p')
    await press(page, 'ArrowDown')
    await press(page, 'Enter')
    await expect(page.locator('[data-testid="pause-search-input"]')).toBeFocused()
    await page.fill('[data-testid="pause-search-input"]', '命中')
    await expect(page.locator('[data-testid="pause-hit-0"]')).toContainText('命中一')

    await press(page, 'ArrowDown')
    await expect(page.locator('[data-testid="pause-hit-0"]')).toHaveClass(/is-focused/)
    await press(page, 'ArrowDown')
    await expect(page.locator('[data-testid="pause-search-all"]')).toHaveClass(/is-focused/)
    await press(page, 'Enter')

    await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
    await expect(page).toHaveURL((url) => url.pathname === '/search' && url.searchParams.get('q') === '命中')
    await expect(page.locator('.app')).toHaveAttribute('data-scene', 'search')
    await expect(page.locator('[data-testid="search-post-0"]')).toContainText('全部结果一')
  })
})

test('a11y：搜索页空态与结果态无已知清单之外的违规', async ({ page }) => {
  await stubShell(page)
  await page.route(/\/api\/search\//, async (route) => {
    await json(route, 200, {
      total: 5,
      posts: [HIT_POST],
      comments: [HIT_COMMENT],
      users: [HIT_USER],
      tags: [HIT_TAG],
      groups: [HIT_GROUP],
    })
  })

  await page.goto('/search')
  await booted(page)
  await expect(page.locator('[data-testid="search-idle"]')).toBeVisible()
  const idle = scanViolations(await new AxeBuilder({ page }).analyze())
  expect(idle.violations, `空态违规：${JSON.stringify(idle.violations)}`).toEqual([])

  await page.goto('/search?q=像素')
  await booted(page)
  await expect(page.locator('[data-testid="search-section-posts"]')).toBeVisible()
  const results = scanViolations(await new AxeBuilder({ page }).analyze())
  expect(results.violations, `结果态违规：${JSON.stringify(results.violations)}`).toEqual([])
})
