import { expect, test, type Page } from './test'

import { stubFixtureApi } from './fixtures'
import { booted } from './helpers'

/**
 * **浏览器标题与页面描述**（用户 2026-10-01 裁决；实现见 `src/frame/documentMeta.ts`）。
 *
 * 口径：`<title>` = **`页面名 · 站点名`**，站点名与描述都取自**三级合并后的配置**
 * （后台改站名，标签页跟着变），页面名默认取路由 `meta.title`；文章页 / 用户主页
 * 这类「打开才知道名字」的页面由 `usePageTitle()` 覆盖。
 *
 * FE-09 收口：不再从运行期探测 `/api/site-config` / `/site.config.json`（那会随本机覆盖层
 * 与后端在不在而漂移，干净状态下还曾把标题/描述测成空覆盖层）。这里用**固定夹具**打桩
 * 最高优先级的 `/api/site-config`，断言标题与 `<meta name="description">` 必须逐字等于夹具值；
 * 底层 `public/site.config.json` 即使存在（模板），也必须被最高优先级覆盖层盖过。
 */

const SITE_FIXTURE = {
  site: { name: '夹具站名', description: '夹具站点描述（e2e 固定夹具，不依赖本机覆盖层）' },
  footer: { items: [{ text: '© 2026 夹具站' }] },
}

const SITE_NAME = SITE_FIXTURE.site.name

async function expectTitle(page: Page, pageName: string): Promise<void> {
  await expect(page).toHaveTitle(`${pageName} · ${SITE_NAME}`)
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('synthspark-icespark-sound-prompt', '1'))
  await stubFixtureApi(page, { siteConfig: SITE_FIXTURE })
})

test('逐页标题：`页面名 · 站点名`，两个名字分别来自路由表与配置', async ({ page }) => {
  await page.goto('/')
  await booted(page)

  const pages = [
    ['/', '首页'],
    ['/posts', '文章'],
    ['/links', '关联'],
    ['/about', '关于'],
    ['/nope-404', '页面不存在'],
    ['/search', '搜索'],
  ] as const

  for (const [path, name] of pages) {
    await page.goto(path)
    await booted(page)
    await expectTitle(page, name)
  }
})

test('文章页标题跟着文章走，离开后回到路由表那一页的名字', async ({ page }) => {
  const post = {
    id: 'p-title',
    slug: 'title-fixture',
    title: '标题夹具 · 一篇有名字的文章',
    introduction: '摘要',
    content: '# 正文\n\n内容。',
    cover_image: null,
    status: 'published',
    author_id: 'u-1',
    author_name: '作者',
    author_username: 'e2e_writer',
    author_avatar: null,
    author_type: 'user',
    tags: [],
    group_id: null,
    group_name: null,
    view_count: 0,
    like_count: 0,
    created_at: '2026-09-20T10:00:00',
    updated_at: '2026-09-20T10:00:00',
    published_at: '2026-09-20T10:00:00',
  }
  await page.route(/\/api\/(posts|comments|likes)\//, (route) => {
    const path = new URL(route.request().url()).pathname
    const body = path.startsWith('/api/comments/')
      ? { total: 0, comments: [] }
      : path.startsWith('/api/likes/')
        ? { post_id: 'p-title', like_count: 0, is_liked: false }
        : /^\/api\/posts\/(slug\/)?[^/]+$/.test(path)
          ? post
          : { items: [post], total: 1 }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body),
    })
  })

  await page.goto('/post/title-fixture')
  await booted(page)
  // 文章标题要等接口回来才进标题栏 —— 用可重试断言等它
  await expect(page.locator('.doc-title')).toHaveText(post.title)
  await expect
    .poll(() => page.title(), { message: '标题应当变成文章名 + 站点名' })
    .toBe(`${post.title} · ${SITE_NAME}`)

  await page.goto('/posts')
  await booted(page)
  await expectTitle(page, '文章')
})

test('页面描述：<meta name="description"> 等于最高优先级配置里的站点描述', async ({ page }) => {
  await page.goto('/')
  await booted(page)

  const meta = page.locator('head meta[name="description"]')
  await expect(meta).toHaveCount(1)
  await expect(meta).toHaveAttribute('content', SITE_FIXTURE.site.description)
})
