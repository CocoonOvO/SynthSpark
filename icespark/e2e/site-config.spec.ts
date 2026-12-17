import { expect, test } from './test'

import { stubFixtureApi } from './fixtures'
import { booted } from './helpers'

/**
 * 三级配置接线（硬要求 2）：页面文案必须来自配置，而不是写死在模板里。
 *
 * FE-09 收口：旧写法是「从运行期探测当前最高优先级覆盖层，再拿它核对页面」——
 * 干净克隆（既没后台配置也没本地覆盖层）时三条用例都会 `test.skip`，本机手改过
 * `public/site.config.json` 时断言的又是「这台机器的数据」。
 * 现在改为**固定夹具**打桩最高优先级 `/api/site-config`：页面必须逐字等于夹具里的值；
 * 底层 `public/site.config.json`（模板或本机编辑）作为更低优先级被盖过，不参与判定。
 */

const SITE_FIXTURE = {
  site: {
    name: '夹具站名',
    title: '夹具站标题',
    description: '夹具站点描述（站点配置门固定夹具）',
  },
  navbar: {
    navItems: [
      { label: '主页X', path: '/' },
      { label: '文章库', path: '/posts' },
      { label: '关联X', path: '/links' },
      { label: '关于X', path: '/about' },
      { label: '多出来的项', path: '/extra' },
    ],
  },
  footer: {
    items: [{ text: '© 2026 夹具站' }, { text: '' }, { text: '夹具页脚第二段' }],
  },
  home: {
    title: '夹具首页标题',
    desc: '夹具首页副文（固定夹具）',
    stats: { creators: '作者数', articles: '文章数', reads: '浏览数' },
    articles: { title: '夹具最新文章', viewAll: '夹具查看全部 →' },
    groups: { title: '夹具分组区' },
    tags: { title: '夹具标签区' },
    allCard: { title: '夹具全部文章卡', hint: '夹具全部文章提示' },
  },
  about: {
    facts: [
      { key: '夹具键一', value: '夹具值一' },
      { key: '夹具键二', value: '夹具值二' },
    ],
    body: '## 夹具关于\n\n夹具关于正文第一段（固定夹具）。\n\n- 一个列表项',
  },
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('synthspark-icespark-sound-prompt', '1'))
  await stubFixtureApi(page, { siteConfig: SITE_FIXTURE })
})

test('首页与标签栏：显示的字等于最高优先级覆盖层给的字', async ({ page }) => {
  await page.goto('/')
  await booted(page)

  await expect(page.locator('.hero-name')).toHaveText(SITE_FIXTURE.home.title)
  await expect(page.locator('.hero-sub')).toHaveText(SITE_FIXTURE.home.desc)

  // 统计条三个标签（顺序：文章 / 作者 / 总浏览）
  await expect(page.locator('.hero-stats .stat:nth-child(1) i')).toHaveText(
    SITE_FIXTURE.home.stats.articles,
  )
  await expect(page.locator('.hero-stats .stat:nth-child(2) i')).toHaveText(
    SITE_FIXTURE.home.stats.creators,
  )
  await expect(page.locator('.hero-stats .stat:nth-child(3) i')).toHaveText(
    SITE_FIXTURE.home.stats.reads,
  )

  // 三段段标题与两张卡
  await expect(page.locator('.sec:nth-of-type(1) .cap-cn')).toHaveText(
    SITE_FIXTURE.home.articles.title,
  )
  await expect(page.locator('.sec:nth-of-type(2) .cap-cn')).toHaveText(
    SITE_FIXTURE.home.groups.title,
  )
  await expect(page.locator('.sec:nth-of-type(3) .cap-cn')).toHaveText(
    SITE_FIXTURE.home.tags.title,
  )
  await expect(page.locator('[data-testid="home-all"]')).toHaveText(
    SITE_FIXTURE.home.articles.viewAll,
  )
  await expect(page.locator('.post.all .all-text')).toContainText(
    SITE_FIXTURE.home.allCard.title,
  )
  await expect(page.locator('.post.all .all-text')).toContainText(
    SITE_FIXTURE.home.allCard.hint,
  )

  // 标签栏：四个固定页签，文字按 path 对齐覆盖层（多出来的项不该多出页签）
  const rendered = (await page.locator('.tabbar .tab-cn').allTextContents()).map((text) =>
    text.trim(),
  )
  expect(rendered).toEqual(['主页X', '文章库', '关联X', '关于X'])
})

test('关于页：要点块与正文都等于最高优先级覆盖层给的内容', async ({ page }) => {
  await page.goto('/about')
  await booted(page)

  const keys = await page.locator('[data-testid="about-facts"] .fact-k').allTextContents()
  const values = await page.locator('[data-testid="about-facts"] .fact-v').allTextContents()
  expect(keys.map((s) => s.trim())).toEqual(SITE_FIXTURE.about.facts.map((fact) => fact.key))
  expect(values.map((s) => s.trim())).toEqual(SITE_FIXTURE.about.facts.map((fact) => fact.value))

  const body = await page.locator('[data-testid="md-body"]').textContent()
  // 正文走 markdown 渲染：取夹具里第一段普通文字，去掉强调标记后核对（保留中文与标点）
  const prose = SITE_FIXTURE.about.body
    .split('\n')
    .map((line) => line.trim())
    .find(
      (line) =>
        line !== '' && !line.startsWith('#') && !line.startsWith('|') && !line.startsWith('-'),
    )!
  const plain = prose.replace(/[*`>]/g, '').replace(/\s+/g, '')
  expect((body ?? '').replace(/\s+/g, '')).toContain(plain.slice(0, 24))
})

test('页脚小字：逐条等于最高优先级覆盖层给的字（空条目跳过、分隔符数量匹配）', async ({
  page,
}) => {
  await page.goto('/')
  await booted(page)

  const expected = SITE_FIXTURE.footer.items
    .map((item) => item.text.trim())
    .filter((text) => text !== '')
  await expect(page.locator('.deck-footer .deck-seg')).toHaveText(expected)

  // 段间分隔符只在「真的有两段以上」时出现：不留下孤零零的 ` · `
  const dots = await page.locator('.deck-footer .deck-dot').count()
  const segments = await page.locator('.deck-footer .deck-seg').count()
  expect(dots, '分隔符数量应当是「段数 - 1」').toBe(Math.max(0, segments - 1))
})
