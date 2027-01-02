import { expect, test } from './test'

import { FIXTURE_ARTICLE_KEY, stubFixtureApi } from './fixtures'
import { booted } from './helpers'

/**
 * 纯键盘门 —— 硬要求：**单独用键盘**能完成全部交互。
 *
 * 怎么算「纯键盘」：全程不碰 `page.mouse` / `page.click()`（那会产生 pointer 事件），
 * 只用 `page.keyboard`；并且页面里装了一个记录器，最后断言
 * 「一次 pointerdown / mousedown / click 都没发生过」。
 *
 * 走的是最小但完整的一条真实路径：暂停菜单（模态 + ←→ 改音效 + 回车关菜单）
 * → 用 Tab 走到外壳软键上按回车切换。这条路径把输入内核的四件事全串起来：
 * 按键映射、两趟派发、模态作用域、原生 Tab 交还（未消费就不 preventDefault）。
 */

/** 事件记录器：所有用例共用，装在最前面 */
async function installRecorder(page: import('@playwright/test').Page): Promise<void> {
  await page.addInitScript(() => {
    const store = window as unknown as { __mouse: string[]; __keys: string[] }
    store.__mouse = []
    store.__keys = []
    // 只记指针设备事件：键盘激活按钮时浏览器同样会派发 click，
    // 把 click 算进来会把「按回车确认」误判成用了鼠标。
    for (const type of ['pointerdown', 'mousedown']) {
      document.addEventListener(type, () => store.__mouse.push(type), true)
    }
    document.addEventListener('keydown', (event) => store.__keys.push(event.key), true)
  })
}

const readRecorder = (page: import('@playwright/test').Page) =>
  page.evaluate(() => {
    const store = window as unknown as { __mouse: string[]; __keys: string[] }
    return { mouse: store.__mouse, keys: store.__keys }
  })

// FE-09：全部用例走固定夹具，不探真实后端、不依赖库内文章
test.beforeEach(async ({ page }) => {
  await stubFixtureApi(page)
})

test('纯键盘：暂停菜单（←→ 改音效 + 回车关菜单）与外壳软键（Tab + 回车）', async ({ page }) => {
  await installRecorder(page)
  await page.goto('/')
  await booted(page)

  // 首访没有任何自动弹层：第一次按键直接归外壳
  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'pause')

  // 行序：继续 / 搜索 / 音效…；←→ 切音效（ON ↔ OFF）
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowDown')
  await expect(page.locator('[data-testid="pause-sound"]')).toHaveClass(/is-focused/)
  await page.keyboard.press('ArrowRight')
  await expect(page.locator('[data-testid="pause-sound"] .seg-cell.on')).toHaveText('ON')
  await page.keyboard.press('ArrowLeft')
  await expect(page.locator('[data-testid="pause-sound"] .seg-cell.on')).toHaveText('OFF')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)

  // 回到「继续」按回车关菜单（模态里的回车确认）
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('ArrowUp')
  await expect(page.locator('[data-testid="pause-resume"]')).toHaveClass(/is-focused/)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')

  // 有标签栏的页面上，Tab 是外壳的「切标签页」键（样机口径：它被消费，不还给浏览器）
  await page.keyboard.press('Tab')
  await expect(page).toHaveURL(/\/posts$/)

  // 没有标签栏的页面（这里用 404）：Tab 必须**还给浏览器** —— 它按 DOM 顺序
  // 走到外壳软键这个真按钮上，回车走浏览器原生激活（手柄层不拦、不重复触发）。
  // 样机的这条口径写在同一处：`onTabScene` 为假时 `tabNext` 直接 return false。
  await page.goto('/no/such/path')
  await booted(page)
  // 页内可聚焦项有四个（返回首页 / 文章列表 / 个人中心 / 返回上一页），
  // 之后才轮到外壳的两个软键 —— 上界给宽一点，别把「页内多几个链接」当成回归
  let reached = false
  for (let i = 0; i < 10 && !reached; i += 1) {
    await page.keyboard.press('Tab')
    reached = await page.evaluate(
      () => document.activeElement?.getAttribute('data-testid') === 'softkey-sound',
    )
  }
  expect(reached).toBe(true)

  // 焦点在真按钮上时按回车 → 浏览器原生激活（手柄层不拦截、不重复触发）
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/ON/)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)

  const log = await readRecorder(page)
  expect(log.keys.length).toBeGreaterThan(0)
  // 全程零鼠标事件 —— 这就是「单独用键盘」的可执行定义
  expect(log.mouse).toEqual([])
})

test('纯键盘：ESC 关闭暂停菜单，默认音效保持 OFF', async ({ page }) => {
  await installRecorder(page)
  await page.goto('/')
  await booted(page)

  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)

  expect((await readRecorder(page)).mouse).toEqual([])
})

test('纯键盘：模态作用域生效 —— 暂停菜单打开时按键不会穿透到外壳', async ({ page }) => {
  await installRecorder(page)
  await page.goto('/')
  await booted(page)

  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'pause')

  // 菜单开着时，外壳的 Tab 切页必须让位：URL 不动、菜单还在
  await page.keyboard.press('Tab')
  await expect(page).toHaveURL(/\/$/)
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'pause')

  // P 由菜单自己消费：关菜单而不是再叠一层
  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
})

test('纯键盘：焦点落点真的画出蓝底（懒加载后样式源序反转曾把它压成白底）', async ({ page }) => {
  await page.goto('/')
  await booted(page)

  // 键盘走到内容区（首页 `查看全部` / 卡片 / 标签芯片都是 .focusable）
  await page.keyboard.press('ArrowDown')
  const focused = page.locator('.focusable.is-focused').first()
  await expect(focused).toBeVisible()

  // 对照色：把 --blue-200 交给浏览器解析（他归一成 rgb()），避免在这里写死色值
  const expected = await page.evaluate(() => {
    const probe = document.createElement('div')
    probe.style.backgroundColor = 'var(--blue-200)'
    document.body.appendChild(probe)
    const value = getComputedStyle(probe).backgroundColor
    probe.remove()
    return value
  })

  // 焦点蓝底由 pixel.css 的 `.app .focusable:is(.is-focused, :focus-visible)` 提供。
  // 它必须压过组件 scoped 的 `background: var(--paper)`：视图是懒加载的，
  // 组件样式永远在 pixel.css 之后注入，平局（同为 (0,2,0)）会判给白底。
  await expect(focused).toHaveCSS('background-color', expected)
})

test('纯键盘：Tab 进正文后按方向键，键盘不会失效（焦点必须收回外壳内）', async ({ page }) => {
  // 这是一条**回归门**。曾经的写法是「把原生焦点 `blur()` 掉」，焦点于是落到 `body`；
  // 而键盘事件只沿**当前焦点的祖先链**冒泡，外壳的监听器挂在 `.app` 上 ——
  // 焦点一掉出去，整块键盘当场失灵：Tab 进正文链接 → 按方向键 → 之后连 P 都打不开菜单。
  // 正确做法是收回到外壳根节点（`src/input/index.ts` 的 `focusShellRoot()`）。
  await installRecorder(page)
  // FE-09：固定夹具文章（不探后端、无 skip）
  await page.goto(`/post/${FIXTURE_ARTICLE_KEY}`)
  await booted(page)
  await expect(page.locator('[data-testid="md-body"]')).toBeVisible()

  // Tab 若干次，直到焦点落进正文（页内原生焦点）。
  // 注意：文章页在 Tab 时会先把原生焦点收回一次（见下），所以「一直按 Tab 往后走」
  // 这件事在这一页本来就不成立（样机同行为，不在本轮改动范围内）—— 这里只要
  // 「焦点确实进过正文」这个前置条件，后面验的才是收焦点那一下。
  let inPage = false
  for (let i = 0; i < 8 && !inPage; i += 1) {
    await page.keyboard.press('Tab')
    inPage = await page.evaluate(() => !!document.activeElement?.closest('.screen-inner'))
  }
  expect(inPage).toBe(true)

  // 方向键一动，原生焦点必须被收回外壳内（不是 `body`）
  await page.keyboard.press('ArrowDown')
  const owner = await page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null
    return { tag: el?.tagName ?? '', inShell: !!el?.closest('.app') }
  })
  expect(owner.tag).not.toBe('BODY')
  expect(owner.inShell).toBe(true)

  // 键盘仍然活着：P 还能呼出菜单
  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)

  const log = await readRecorder(page)
  expect(log.mouse).toEqual([])
})
