import { expect, test, type Page, type Route } from './test'

import { queryPostsFixture } from './fixtures'
import { booted, press } from './helpers'

/**
 * FE-02 服务端分页/筛选：
 * · 列表页按 URL 状态请求后端（skip/limit/group_id/tag），total 驱动 pageCount；
 * · >60 篇的任意页可达；?group=可读名映射 group_id；旧分组名给出明确空态而非静默忽略；
 * · 无效 page 归一、失败重试、竞态旧响应不覆盖；
 * · 写作页文稿 >100 条按状态/group_id 服务端分页并可「加载更多」。
 */

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })
}

const USER = {
  id: 'u-fe02',
  username: 'fe02_author',
  email: 'fe02@example.com',
  display_name: '分页夹具作者',
  avatar_url: null,
  bio: null,
  user_type: 'user',
  is_active: true,
  is_superuser: false,
  created_at: '2026-01-01T00:00:00Z',
}

const GROUP_TECH = {
  id: 'g-tech',
  name: '技术',
  description: null,
  icon: null,
  sort_order: 1,
  post_count: 40,
  created_at: '2026-09-01T10:00:00',
  updated_at: '2026-09-01T10:00:00',
}
const GROUP_LIFE = {
  id: 'g-life',
  name: '随笔',
  description: null,
  icon: null,
  sort_order: 2,
  post_count: 30,
  created_at: '2026-09-02T10:00:00',
  updated_at: '2026-09-02T10:00:00',
}

/** 70 篇：前 40 篇属「技术」、后 30 篇属「随笔」；按模数打上标签，标签计数由内容现算 */
const POSTS = Array.from({ length: 70 }, (_, index) => {
  const n = index + 1
  const isTech = n <= 40
  const tags = n % 3 === 0 ? ['像素'] : n % 5 === 0 ? ['草图'] : n % 7 === 0 ? ['像素', '草图'] : []
  const label = String(n).padStart(2, '0')
  return {
    id: `p-${label}`,
    title: `长列表第 ${label} 篇`,
    slug: `fe02-post-${label}`,
    introduction: `第 ${n} 篇摘要`,
    cover_image: null,
    status: 'published',
    author_id: USER.id,
    author_name: USER.display_name,
    author_username: USER.username,
    author_avatar: null,
    author_type: 'user',
    tags,
    group_id: isTech ? GROUP_TECH.id : GROUP_LIFE.id,
    group_name: isTech ? GROUP_TECH.name : GROUP_LIFE.name,
    view_count: n,
    like_count: 0,
    created_at: `2026-08-${String((index % 28) + 1).padStart(2, '0')}T10:00:00`,
    updated_at: `2026-08-${String((index % 28) + 1).padStart(2, '0')}T10:00:00`,
    published_at: `2026-08-${String((index % 28) + 1).padStart(2, '0')}T10:00:00`,
  }
})

const PIXEL_COUNT = POSTS.filter((p) => p.tags.includes('像素')).length
const SKETCH_COUNT = POSTS.filter((p) => p.tags.includes('草图')).length
const TAGS = [
  {
    id: 't-pixel',
    name: '像素',
    description: null,
    color: null,
    post_count: PIXEL_COUNT,
    created_at: '2026-09-01T10:00:00',
  },
  {
    id: 't-sketch',
    name: '草图',
    description: null,
    color: null,
    post_count: SKETCH_COUNT,
    created_at: '2026-09-01T10:00:00',
  },
]

const TECH_POSTS = POSTS.filter((p) => p.group_id === GROUP_TECH.id)
const PIXEL_POSTS = POSTS.filter((p) => p.tags.includes('像素'))

interface ListStubOptions {
  failFirst?: boolean
  delayGroup?: string
}

async function stubListApi(
  page: Page,
  options: ListStubOptions = {},
): Promise<{ listRequests: URL[] }> {
  const listRequests: URL[] = []
  let failFirst = options.failFirst === true

  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await page.route(/\/api\/(posts|groups|tags)\//, async (route) => {
    const request = route.request()
    if (request.method() !== 'GET') return route.fallback()
    const url = new URL(request.url())
    const path = url.pathname

    if (path === '/api/posts/') {
      listRequests.push(url)
      if (failFirst) {
        failFirst = false
        return json(route, 500, { detail: '列表暂时不可用' })
      }
      if (options.delayGroup && url.searchParams.get('group_id') === options.delayGroup) {
        await new Promise((resolve) => setTimeout(resolve, 400))
      }
      return json(route, 200, queryPostsFixture(POSTS, url))
    }
    if (path === '/api/groups/') return json(route, 200, [GROUP_TECH, GROUP_LIFE])
    if (path === '/api/tags/') return json(route, 200, TAGS)
    if (path.startsWith('/api/comments/')) return json(route, 200, { total: 0, comments: [] })
    return route.fallback()
  })
  return { listRequests }
}

function titles(page: Page): Promise<string[]> {
  return page.locator('[data-testid="post-card"] .card-title').allInnerTexts()
}

async function openList(page: Page, path = '/posts'): Promise<void> {
  await page.goto(path)
  await booted(page)
  await expect(page.locator('[data-testid="post-grid"]')).toBeVisible()
}

test('服务端分页：70 篇任意页可达，请求带 skip/limit，绝不整取 60 条', async ({ page }) => {
  const { listRequests } = await stubListApi(page)
  await openList(page)

  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  await expect(page.locator('.range')).toContainText('共 1-4 / 70')
  await expect(page.locator('.pcount')).toHaveText('PAGE 1 / 18')

  const first = listRequests[0]!
  expect(first.searchParams.get('limit')).toBe('4')
  expect(first.searchParams.get('skip')).toBe('0')
  expect(first.searchParams.get('status')).toBe('published')
  expect(first.searchParams.get('group_id')).toBeNull()
  expect(listRequests.every((u) => u.searchParams.get('limit') !== '60')).toBe(true)

  // 跳到第 18 页（70 篇 / 每页 4 → 末页只剩 2 篇），旧 60 条窗口外的文章可达
  await press(page, 'j')
  await page.locator('[data-testid="jump-input"]').fill('18')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/[?&]page=18/)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(2)
  await expect(page.locator('.range')).toContainText('共 69-70 / 70')
  await expect(page.locator('.pcount')).toHaveText('PAGE 18 / 18')
  const last = listRequests[listRequests.length - 1]!
  expect(last.searchParams.get('skip')).toBe('68')
  expect(last.searchParams.get('limit')).toBe('4')
  expect(await titles(page)).toEqual(['长列表第 69 篇', '长列表第 70 篇'])
})

test('分组筛选：?group=名 映射 group_id，total/pageCount 与分组计数一致，深链可用', async ({
  page,
}) => {
  const { listRequests } = await stubListApi(page)
  await openList(page, '/posts?group=技术&page=2')

  await expect(page.locator('[data-testid="group-技术"]')).toHaveClass(/on/)
  await expect(page.locator('[data-testid="group-row"] .fchip.on')).toContainText('技术')
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  await expect(page.locator('.range')).toContainText('共 5-8 / 40')
  await expect(page.locator('.pcount')).toHaveText('PAGE 2 / 10')

  expect(listRequests).toHaveLength(1)
  const req = listRequests[0]!
  expect(req.searchParams.get('group_id')).toBe(GROUP_TECH.id)
  expect(req.searchParams.get('tag')).toBeNull()
  expect(req.searchParams.get('skip')).toBe('4')
  expect(req.searchParams.get('limit')).toBe('4')
  expect(await titles(page)).toEqual(TECH_POSTS.slice(4, 8).map((p) => p.title))

  // 翻到下一页：URL 同步 page=3，请求 skip 跟着走
  await press(page, 'PageDown')
  await expect.poll(() => new URL(page.url()).searchParams.get('page')).toBe('3')
  await expect.poll(() => new URL(page.url()).searchParams.get('group')).toBe('技术')
  await expect(page.locator('[data-testid="post-grid"]')).toBeVisible()
  await expect(page.locator('.range')).toContainText('共 9-12 / 40')
  await expect(page.locator('.pcount')).toHaveText('PAGE 3 / 10')
  const next = listRequests[listRequests.length - 1]!
  expect(next.searchParams.get('group_id')).toBe(GROUP_TECH.id)
  expect(next.searchParams.get('skip')).toBe('8')
  expect(await titles(page)).toEqual(TECH_POSTS.slice(8, 12).map((p) => p.title))
})

test('标签筛选：服务端 tag 过滤，total 等于标签计数', async ({ page }) => {
  const { listRequests } = await stubListApi(page)
  await openList(page, '/posts?tag=像素')

  await expect(page.locator('[data-testid="tag-像素"]')).toHaveClass(/on/)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  await expect(page.locator('.range')).toContainText(`共 1-4 / ${PIXEL_COUNT}`)
  const pageCount = Math.ceil(PIXEL_COUNT / 4)
  await expect(page.locator('.pcount')).toHaveText(`PAGE 1 / ${pageCount}`)
  const first = listRequests[0]!
  expect(first.searchParams.get('tag')).toBe('像素')
  expect(first.searchParams.get('group_id')).toBeNull()
  expect(first.searchParams.get('skip')).toBe('0')
  expect(await titles(page)).toEqual(PIXEL_POSTS.slice(0, 4).map((p) => p.title))

  await press(page, 'PageDown')
  await expect.poll(() => new URL(page.url()).searchParams.get('page')).toBe('2')
  await expect(page.locator('[data-testid="post-grid"]')).toBeVisible()
  const second = listRequests[listRequests.length - 1]!
  expect(second.searchParams.get('tag')).toBe('像素')
  expect(second.searchParams.get('skip')).toBe('4')
  expect(await titles(page)).toEqual(PIXEL_POSTS.slice(4, 8).map((p) => p.title))
})

test('分组改名后的旧链接：明确提示「分组不存在」并可一键回全部，不静默忽略筛选', async ({
  page,
}) => {
  const { listRequests } = await stubListApi(page)
  await page.goto('/posts?group=已改名的旧分组')
  await booted(page)

  const missing = page.locator('[data-testid="group-missing"]')
  await expect(missing).toBeVisible()
  await expect(missing).toContainText('已改名的旧分组')
  await expect(missing).toContainText('不存在')
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(0)
  await expect(page.locator('.range')).toContainText('共 0 / 0')
  expect(listRequests).toHaveLength(0)

  await page.click('[data-testid="group-missing-clear"]')
  await expect(page).toHaveURL(/\/posts$/)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  await expect(page.locator('.range')).toContainText('共 1-4 / 70')
  expect(listRequests).toHaveLength(1)
  expect(listRequests[0]!.searchParams.get('group_id')).toBeNull()
})

test('无效 page 归一：非数字/0/1 从地址栏清掉，超界 page 收敛到最后一页', async ({ page }) => {
  await stubListApi(page)

  await page.goto('/posts?group=技术&page=abc')
  await booted(page)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  await expect.poll(() => new URL(page.url()).searchParams.get('group')).toBe('技术')
  expect(new URL(page.url()).searchParams.has('page')).toBe(false)
  await expect(page.locator('.range')).toContainText('共 1-4 / 40')

  await page.goto('/posts?group=技术&page=0')
  await booted(page)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  expect(new URL(page.url()).searchParams.has('page')).toBe(false)

  await page.goto('/posts?group=技术&page=1')
  await booted(page)
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  expect(new URL(page.url()).searchParams.has('page')).toBe(false)
  expect(new URL(page.url()).searchParams.get('group')).toBe('技术')

  // 99 页超出 10 页 → 收敛到第 10 页（技术 40 篇 / 每页 4）
  await page.goto('/posts?group=技术&page=99')
  await booted(page)
  await expect.poll(() => new URL(page.url()).searchParams.get('page')).toBe('10')
  await expect(page.locator('[data-testid="post-grid"]')).toBeVisible()
  await expect(page.locator('.range')).toContainText('共 37-40 / 40')
  await expect(page.locator('.pcount')).toHaveText('PAGE 10 / 10')
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
})

test('请求竞态：慢的旧筛选响应不会覆盖后点的新筛选结果', async ({ page }) => {
  await stubListApi(page, { delayGroup: GROUP_TECH.id })
  await openList(page)

  await page.click('[data-testid="group-技术"]')
  await expect(page).toHaveURL(/group=/)
  await page.click('[data-testid="group-随笔"]')
  await expect(page.locator('[data-testid="group-随笔"]')).toHaveClass(/on/)
  await expect(page.locator('[data-testid="post-grid"]')).toBeVisible()
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  const lifeTitles = POSTS.filter((p) => p.group_id === GROUP_LIFE.id)
    .slice(0, 4)
    .map((p) => p.title)
  expect(await titles(page)).toEqual(lifeTitles)

  // 等慢响应回来之后仍然是「随笔」的结果，不被旧响应覆盖
  await page.waitForTimeout(550)
  expect(new URL(page.url()).searchParams.get('group')).toBe('随笔')
  expect(await titles(page)).toEqual(lifeTitles)
})

test('加载失败：显示错误与重试按钮，重试成功后恢复列表', async ({ page }) => {
  const { listRequests } = await stubListApi(page, { failFirst: true })
  await page.goto('/posts')
  await booted(page)

  const error = page.locator('[data-testid="list-error"]')
  await expect(error).toBeVisible()
  await expect(error).toContainText('列表暂时不可用')
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(0)

  await page.click('[data-testid="list-retry"]')
  await expect(page.locator('[data-testid="post-card"]')).toHaveCount(4)
  await expect(error).toHaveCount(0)
  await expect(page.locator('.range')).toContainText('共 1-4 / 70')
  expect(listRequests).toHaveLength(2)
})

test('写作页文稿：>100 条按状态/group_id 服务端分页，加载更多后第 101 条可达', async ({ page }) => {
  const groups = [GROUP_TECH, { ...GROUP_LIFE, name: '旧名分组' }]
  const baseDoc = (id: string, title: string, status: 'published' | 'draft', index: number) => ({
    id,
    title,
    slug: id,
    introduction: null,
    cover_image: null,
    status,
    author_id: USER.id,
    author_name: USER.display_name,
    author_username: USER.username,
    author_avatar: null,
    author_type: 'user',
    tags: [],
    group_id: GROUP_TECH.id,
    group_name: '已改名的分组',
    view_count: 0,
    like_count: 0,
    created_at: `2026-07-${String((index % 28) + 1).padStart(2, '0')}T10:00:00`,
  })
  const publishedDocs = Array.from({ length: 105 }, (_, i) =>
    baseDoc(`p-${i + 1}`, `文稿 ${i + 1}`, 'published', i),
  )
  const draftDocs = Array.from({ length: 3 }, (_, i) =>
    baseDoc(`d-${i + 1}`, `草稿 ${i + 1}`, 'draft', i),
  )
  const myRequests: URL[] = []

  await page.addInitScript((user) => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(user))
  }, USER)

  await page.route(/\/api\/(auth\/me|groups|posts|tags)(?:\/|$)/, async (route) => {
    const request = route.request()
    if (request.method() !== 'GET') return route.fallback()
    const url = new URL(request.url())
    const path = url.pathname
    if (path === '/api/auth/me') return json(route, 200, USER)
    if (path === '/api/groups/') return json(route, 200, groups)
    if (path === '/api/tags/') return json(route, 200, [])
    if (path === '/api/posts/my') {
      myRequests.push(url)
      const status = url.searchParams.get('status')
      const pool = status === 'draft' ? draftDocs : status === 'published' ? publishedDocs : []
      return json(route, 200, queryPostsFixture(pool, url))
    }
    return route.fallback()
  })

  await page.goto('/write')
  await booted(page)
  await page.click('[data-testid="write-open-docs"]')
  const panel = page.locator('[data-testid="write-panel-docs"]')
  await expect(panel).toBeVisible()

  // 初始停在第一个分组（技术）；doc.group_name 是旧名仍按 group_id 命中
  await expect(panel.locator('[data-testid="write-group-g-tech"]')).toHaveClass(/on/)
  await expect(panel.locator('[data-testid="write-tab-published"]')).toHaveText(/文章 105/)
  await expect(panel.locator('[data-testid="write-tab-draft"]')).toHaveText(/草稿 3/)
  await expect(panel.locator('[data-testid="write-doc-p-1"]')).toBeVisible()
  await expect(panel.locator('[data-testid="write-doc-p-21"]')).toHaveCount(0)

  expect(myRequests).toHaveLength(2)
  expect(new Set(myRequests.map((u) => u.searchParams.get('status')))).toEqual(
    new Set(['published', 'draft']),
  )
  expect(
    myRequests.every(
      (u) =>
        u.searchParams.get('group_id') === GROUP_TECH.id &&
        u.searchParams.get('skip') === '0' &&
        u.searchParams.get('limit') === '20',
    ),
  ).toBe(true)

  for (let i = 0; i < 5; i += 1) {
    await panel.locator('[data-testid="write-docs-more"]').click()
    await expect.poll(() => myRequests.length).toBe(2 + i + 1)
  }
  await expect(panel.locator('[data-testid="write-doc-p-101"]')).toBeVisible()
  await expect(panel.locator('[data-testid="write-doc-p-105"]')).toBeVisible()
  await expect(panel.locator('[data-testid="write-docs-more"]')).toHaveCount(0)
  const moreRequests = myRequests.slice(2)
  expect(moreRequests.map((u) => u.searchParams.get('skip'))).toEqual([
    '20',
    '40',
    '60',
    '80',
    '100',
  ])
  expect(
    moreRequests.every(
      (u) =>
        u.searchParams.get('status') === 'published' &&
        u.searchParams.get('group_id') === GROUP_TECH.id &&
        u.searchParams.get('limit') === '20',
    ),
  ).toBe(true)

  // 草稿页签已预取，切换不额外请求；切分组按 group_id 重新拉取
  await panel.locator('[data-testid="write-tab-draft"]').click()
  await expect(panel.locator('[data-testid="write-doc-d-1"]')).toBeVisible()
  await expect(panel.locator('[data-testid="write-docs-more"]')).toHaveCount(0)
  expect(myRequests).toHaveLength(7)

  await panel.locator('[data-testid="write-group-g-life"]').click()
  await expect.poll(() => myRequests.length).toBe(9)
  expect(myRequests.slice(7).every((u) => u.searchParams.get('group_id') === GROUP_LIFE.id)).toBe(
    true,
  )
  await expect(panel.locator('[data-testid="write-tab-draft"]')).toHaveText(/草稿 0/)
  await expect(panel.locator('[data-testid="write-tab-published"]')).toHaveText(/文章 0/)
  await expect(panel.locator('[data-testid="write-doc-d-1"]')).toHaveCount(0)
})
