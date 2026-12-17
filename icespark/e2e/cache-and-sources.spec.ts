import { expect, test, type Page, type Route } from './test'

import { booted, press } from './helpers'

const POST_ITEM = {
  id: 'p-1',
  title: '夹具文章',
  slug: 'fixture-post',
  introduction: '夹具简介',
  cover_image: null,
  author_name: '夹具作者',
  author_username: 'e2e_author',
  author_avatar: null,
  author_type: 'user',
  tags: ['像素'],
  group_name: '技术',
  view_count: 1,
  like_count: 0,
  created_at: '2026-01-01T00:00:00',
  status: 'published',
}

const GROUP = {
  id: 'g-1',
  name: '技术',
  description: null,
  icon: null,
  sort_order: 1,
  post_count: 1,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
}

const TAG = {
  id: 't-1',
  name: '像素',
  description: null,
  color: null,
  post_count: 1,
  created_at: '2026-01-01T00:00:00',
}

const LINK = {
  id: 'l-1',
  name: '夹具外链',
  url: 'https://example.com/',
  cover_image: null,
  sort_order: 1,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
}

const STATS = { agent_count: 1, post_count: 1, total_views: 10 }

const USER = {
  id: 'u-1',
  username: 'e2e_writer',
  email: 'e2e@example.com',
  display_name: '测试作者',
  avatar_url: '',
  bio: null,
  user_type: 'user',
  is_active: true,
  is_superuser: false,
  created_at: '2026-01-01T00:00:00Z',
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

async function stubShell(page: Page): Promise<void> {
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await page.route('**/api/site-config', (route) => json(route, 200, {}))
  await page.route('**/site.config.json', (route) => json(route, 200, {}))
  await page.route(/\/api\/services\/avatar\//, (route) =>
    json(route, 404, { detail: 'Not Found' }),
  )
}

interface Counts {
  posts: number
  groups: number
  tags: number
  stats: number
  links: number
  my: number
}

interface StubOptions {
  postsFail?: boolean
  groupsFail?: boolean
  tagsFail?: boolean
  statsFail?: boolean
  linksFail?: boolean
}

async function stubContent(page: Page, options: StubOptions = {}): Promise<Counts> {
  const counts: Counts = { posts: 0, groups: 0, tags: 0, stats: 0, links: 0, my: 0 }
  await page.route(/\/api\/(posts|groups|tags|links)\//, async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/posts/') {
      counts.posts += 1
      return options.postsFail
        ? json(route, 500, { detail: '文章挂了' })
        : json(route, 200, { items: [POST_ITEM], total: 1 })
    }
    if (pathname === '/api/posts/my') {
      counts.my += 1
      return json(route, 200, { items: [], total: 0 })
    }
    if (pathname === '/api/groups/') {
      counts.groups += 1
      return options.groupsFail
        ? json(route, 500, { detail: '分组挂了' })
        : json(route, 200, [GROUP])
    }
    if (pathname === '/api/tags/') {
      counts.tags += 1
      return options.tagsFail ? json(route, 500, { detail: '标签挂了' }) : json(route, 200, [TAG])
    }
    if (pathname === '/api/links/') {
      counts.links += 1
      return options.linksFail ? json(route, 500, { detail: '外链挂了' }) : json(route, 200, [LINK])
    }
    return route.fallback()
  })
  await page.route('**/api/stats/summary', (route) => {
    counts.stats += 1
    return options.statsFail ? json(route, 500, { detail: '统计挂了' }) : json(route, 200, STATS)
  })
  return counts
}

test('跨页缓存：主页→文章→关联→主页，分组/标签/统计/外链只拉一次', async ({ page }) => {
  await stubShell(page)
  const counts = await stubContent(page)
  await page.goto('/')
  await booted(page)

  await expect(page.locator('.home .src')).toContainText('● LIVE')
  await expect.poll(() => counts.posts).toBe(1)
  await expect.poll(() => counts.groups).toBe(1)
  await expect.poll(() => counts.tags).toBe(1)
  await expect.poll(() => counts.stats).toBe(1)

  await page.click('[data-testid="tab-posts"]')
  await expect(page).toHaveURL(/\/posts$/)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(1)
  await expect.poll(() => counts.posts).toBe(2)
  expect(counts.groups).toBe(1)
  expect(counts.tags).toBe(1)
  expect(counts.stats).toBe(1)

  await page.click('[data-testid="tab-links"]')
  await expect(page).toHaveURL(/\/links$/)
  await expect(page.locator('[data-testid="link-card"]')).toHaveCount(1)
  await expect.poll(() => counts.links).toBe(1)
  expect(counts.groups).toBe(1)
  expect(counts.tags).toBe(1)

  await page.click('[data-testid="tab-home"]')
  await expect(page).toHaveURL(/\/$/)
  await expect.poll(() => counts.posts).toBe(3)
  expect(counts.groups).toBe(1)
  expect(counts.tags).toBe(1)
  expect(counts.stats).toBe(1)
  expect(counts.links).toBe(1)
})

test('分域数据源：统计/分组/标签失败时主页仍按文章域显示 LIVE，关联页按外链域显示 LIVE', async ({
  page,
}) => {
  await stubShell(page)
  const counts = await stubContent(page, {
    groupsFail: true,
    tagsFail: true,
    statsFail: true,
  })
  await page.goto('/')
  await booted(page)

  await expect(page.locator('.home .src')).toContainText('● LIVE')
  await expect.poll(() => counts.groups).toBe(1)
  await expect.poll(() => counts.tags).toBe(1)

  await page.click('[data-testid="tab-links"]')
  await expect(page).toHaveURL(/\/links$/)
  await expect(page.locator('.links .head-tail span')).toContainText('● LIVE')
  await expect.poll(() => counts.links).toBe(1)
})

test('分域数据源：外链接口失败只让关联页标 DEMO，底栏站点域与主页文章域仍 LIVE', async ({
  page,
}) => {
  await stubShell(page)
  const counts = await stubContent(page, { linksFail: true })
  await page.goto('/links')
  await booted(page)

  await expect(page.locator('.links .head-tail span')).toContainText('○ DEMO')
  await expect(page.locator('[data-testid="deck-src"]')).toContainText('● LIVE')
  await expect.poll(() => counts.links).toBe(1)

  await page.click('[data-testid="tab-home"]')
  await expect(page).toHaveURL(/\/$/)
  await expect(page.locator('.home .src')).toContainText('● LIVE')
})

test('跨页缓存：主页加载过分组/标签后，进写作页与资料面板不再重复拉取', async ({ page }) => {
  await stubShell(page)
  await page.addInitScript((user) => {
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(user))
  }, USER)
  await page.route('**/api/auth/me', (route) => json(route, 200, USER))
  const counts = await stubContent(page)

  await page.goto('/')
  await booted(page)
  await expect.poll(() => counts.groups).toBe(1)
  await expect.poll(() => counts.tags).toBe(1)

  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await page.click('[data-testid="pause-edit"]')
  await expect(page).toHaveURL(/\/write$/)
  await expect(page.locator('[data-testid="write-title"]')).toBeVisible()
  // FE-02：写作页文稿按状态向服务端分页，首屏预取文章 / 草稿各一页（2 次 /posts/my）
  await expect.poll(() => counts.my).toBe(2)
  expect(counts.groups).toBe(1)

  await page.click('[data-testid="write-open-meta"]')
  await expect(page.locator('[data-testid="write-panel-meta"]')).toBeVisible()
  await page.waitForTimeout(300)
  expect(counts.tags).toBe(1)
})

test('外链管理保存后就地更新缓存：回到关联页直接看到新名称且不再重拉', async ({ page }) => {
  const boss = { ...USER, username: 'e2e_boss', display_name: '测试超管', is_superuser: true }
  const updatedLink = { ...LINK, name: '更新后的外链' }
  await stubShell(page)
  await page.addInitScript((user) => {
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(user))
  }, boss)
  await page.route('**/api/auth/me', (route) => json(route, 200, boss))
  await stubContent(page)

  let linkGets = 0
  let linkPuts = 0
  await page.route(/\/api\/links\//, async (route) => {
    const request = route.request()
    const pathname = new URL(request.url()).pathname
    if (request.method() === 'GET' && pathname === '/api/links/') {
      linkGets += 1
      return json(route, 200, [LINK])
    }
    if (request.method() === 'PUT' && pathname === '/api/links/l-1') {
      linkPuts += 1
      return json(route, 200, updatedLink)
    }
    return json(route, 400, { detail: 'unexpected' })
  })

  await page.goto('/')
  await booted(page)
  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await page.click('[data-testid="pause-links"]')
  await expect(page).toHaveURL(/\/admin\/links$/)
  await expect(page.locator('[data-testid="admin-link-card"]')).toHaveCount(1)
  await expect.poll(() => linkGets).toBe(1)

  await page.click('[data-testid="link-edit"]')
  await page.fill('[data-testid="link-name"]', '更新后的外链')
  await page.click('[data-testid="link-save"]')
  await expect(page.locator('[data-testid="link-form-note"]')).toContainText('已保存')
  expect(linkPuts).toBe(1)
  expect(linkGets).toBe(1)

  await press(page, 'q')
  await expect(page).toHaveURL(/\/$/)
  await page.click('[data-testid="tab-links"]')
  await expect(page).toHaveURL(/\/links$/)
  await expect(page.locator('.links .head-tail span')).toContainText('● LIVE')
  await expect(page.locator('[data-testid="link-card"]')).toContainText('更新后的外链')
  expect(linkGets).toBe(1)
})
