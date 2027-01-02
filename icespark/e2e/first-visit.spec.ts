import { expect, test, type Page } from './test'

import { FIXTURE_ARTICLE_KEY, stubFixtureApi } from './fixtures'
import { booted, isOptionalServiceNoise } from './helpers'

/**
 * 首访回归门（task-35，2027-01-03 裁定：首次手势自动弹音效询问已移除）。
 *
 * 默认静音，音效由用户在暂停菜单 / 设置里手动开启。这里锁住的口径：
 * 1. 清空 localStorage 首访：首点文章链接（首页 / 列表 / 用户页）正常跳转、正文真的打开，
 *    全程没有任何首手势弹层 / 遮罩；默认静音、无 console error；
 * 2. 鼠标 / 键盘（方向键、TAB、ENTER）/ 触摸首手势都不弹层、不丢点击；
 * 3. 暂停菜单与设置里手动开音效：手势内试听、落盘、刷新后仍开；关闭恢复静音；
 * 4. 旧询问标记键 `synthspark-icespark-sound-prompt` 残留无害（不读不写、不影响行为）。
 *
 * 全部走固定夹具，不依赖真后端。
 */

const DEV_NOISE = /WebSocket connection to|\[vite\] failed to connect to websocket|ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS/

/**
 * 首访状态：只在本次文档第一次加载时清掉音效偏好与旧询问键，
 * 刷新后不再清（用于验证手动开启的音效持久化）。每个用例本来就是新上下文，这里只是显式声明。
 */
async function freshVisit(page: Page): Promise<void> {
  await page.addInitScript(() => {
    if (sessionStorage.getItem('synthspark-e2e-first-visit') === '1') return
    localStorage.removeItem('synthspark-icespark-sound')
    localStorage.removeItem('synthspark-icespark-sound-prompt')
    sessionStorage.setItem('synthspark-e2e-first-visit', '1')
  })
}

/** 首访不能出现任何首手势弹层：旧询问的 testid 与遮罩类名都不该存在 */
async function expectNoFirstGestureOverlay(page: Page): Promise<void> {
  await expect(page.locator('[data-testid="sound-prompt"]')).toHaveCount(0)
  await expect(page.locator('.prompt-mask')).toHaveCount(0)
}

/** 收集页面报错（首访要求无 console error / 未捕获异常；排除 dev 服务器与可选服务噪声） */
function trackErrors(page: Page): string[] {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(`pageerror: ${String(error)}`))
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    const text = message.text()
    if (DEV_NOISE.test(text)) return
    if (isOptionalServiceNoise(message.location().url)) return
    errors.push(`console: ${text}`)
  })
  return errors
}

/** 音效探针：数一数创建了多少个振荡器 —— 用来证明「手势内试听」真的发声 */
async function installSfxProbe(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const store = window as unknown as { __sfxTones: number }
    store.__sfxTones = 0
    const Ctor =
      window.AudioContext ??
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!Ctor) return
    const original = Ctor.prototype.createOscillator
    Ctor.prototype.createOscillator = function (this: AudioContext): OscillatorNode {
      store.__sfxTones += 1
      return original.call(this)
    }
  })
}

const sfxTones = (page: Page) =>
  page.evaluate(() => (window as unknown as { __sfxTones: number }).__sfxTones)

async function expectFirstClickNavigates(page: Page, entry: string): Promise<void> {
  const errors = trackErrors(page)
  await freshVisit(page)
  await page.goto(entry)
  await booted(page)

  const link = page.locator('.post-link').first()
  await expect(link, `${entry} 应有文章链接`).toBeVisible()
  const href = await link.getAttribute('href')
  expect(href, entry).toMatch(/^\/post\//)

  // 首访第一下真实鼠标点击：必须完成跳转，前面不能有任何遮罩
  await link.click()
  await page.waitForURL((url) => url.pathname === href)
  await expect(page.locator('.doc-title')).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  // 默认静音：软键 OFF，且没有落盘任何音效偏好
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBeNull()

  // 首点之后页面照常可交互：文章页点作者链接 → 用户页
  await page.locator('.article a[href="/user/e2e_writer"]').click()
  await page.waitForURL(/\/user\/e2e_writer$/)
  await expect(page.locator('.profile-name')).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)

  expect(errors, `${entry} 首访有报错：${errors.join(' | ')}`).toEqual([])
}

test('首访：列表页首点文章链接正常跳转，无首手势弹层，默认静音', async ({ page }) => {
  await expectFirstClickNavigates(page, '/posts')
})

test('首访：首页首点文章链接正常跳转，无首手势弹层，默认静音', async ({ page }) => {
  await expectFirstClickNavigates(page, '/')
})

test('首访：用户页首点文章链接正常跳转，无首手势弹层，默认静音', async ({ page }) => {
  await expectFirstClickNavigates(page, '/user/e2e_writer')
})

test('首访：文章页首点作者链接正常跳转，无首手势弹层，默认静音', async ({ page }) => {
  const errors = trackErrors(page)
  await freshVisit(page)
  await page.goto(`/post/${FIXTURE_ARTICLE_KEY}`)
  await booted(page)
  await expect(page.locator('.doc-title')).toBeVisible()

  await page.locator('.article a[href="/user/e2e_writer"]').click()
  await page.waitForURL(/\/user\/e2e_writer$/)
  await expect(page.locator('.profile-name')).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBeNull()
  expect(errors, `首访有报错：${errors.join(' | ')}`).toEqual([])
})

test('首访：首点空白处不弹层、不拦截，随后点链接照常跳转', async ({ page }) => {
  const errors = trackErrors(page)
  await freshVisit(page)
  await page.goto('/')
  await booted(page)

  // 点底栏的状态显示（非控件）＝空白处手势
  await page.locator('[data-testid="deck-src"]').click()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBeNull()

  const link = page.locator('.post-link').first()
  const href = await link.getAttribute('href')
  await link.click()
  await page.waitForURL((url) => url.pathname === href)
  await expect(page.locator('.doc-title')).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  expect(errors, `首访有报错：${errors.join(' | ')}`).toEqual([])
})

test('首访：键盘方向键 / TAB 首手势不弹层（TAB 照常切页）', async ({ page }) => {
  const errors = trackErrors(page)
  await freshVisit(page)
  await page.goto('/')
  await booted(page)

  await page.keyboard.press('ArrowDown')
  await expect(page.locator('.focusable.is-focused').first()).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)

  await page.keyboard.press('Tab')
  await expect(page).toHaveURL(/\/posts$/)
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(errors, `首访有报错：${errors.join(' | ')}`).toEqual([])
})

test('首访：键盘 ENTER 首手势落在链接上 —— 照常跳转且无弹层', async ({ page }) => {
  const errors = trackErrors(page)
  await freshVisit(page)
  await page.goto('/posts')
  await booted(page)

  const link = page.locator('.post-link').first()
  const href = await link.getAttribute('href')
  await link.focus()
  await page.keyboard.press('Enter')
  await page.waitForURL((url) => url.pathname === href)
  await expect(page.locator('.doc-title')).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(errors, `首访有报错：${errors.join(' | ')}`).toEqual([])
})

test('首访：触摸首点文章链接正常跳转且无弹层', async ({ browser }) => {
  const baseURL = test.info().project.use.baseURL ?? 'http://localhost:5174'
  const context = await browser.newContext({
    baseURL,
    hasTouch: true,
    viewport: { width: 390, height: 844 },
  })
  const page = await context.newPage()
  try {
    await stubFixtureApi(page)
    const errors = trackErrors(page)
    await freshVisit(page)
    await page.goto('/posts')
    await booted(page)

    const link = page.locator('.post-link').first()
    const href = await link.getAttribute('href')
    await link.tap()
    await page.waitForURL((url) => url.pathname === href)
    await expect(page.locator('.doc-title')).toBeVisible()
    await expectNoFirstGestureOverlay(page)
    await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
    await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
    expect(errors, `首访有报错：${errors.join(' | ')}`).toEqual([])
  } finally {
    await context.close()
  }
})

test('旧询问标记键残留无害：不影响默认静音与首访无弹层', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
    localStorage.removeItem('synthspark-icespark-sound')
  })
  await page.goto('/posts')
  await booted(page)

  const link = page.locator('.post-link').first()
  const href = await link.getAttribute('href')
  await link.click()
  await page.waitForURL((url) => url.pathname === href)
  await expect(page.locator('.doc-title')).toBeVisible()
  await expectNoFirstGestureOverlay(page)
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  // 旧键原样留着（代码不再读它，也不再写它）
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound-prompt'))).toBe(
    '1',
  )
})

test('默认静音；暂停菜单键盘开音效 → 手势内试听 → 刷新后仍开', async ({ page }) => {
  await freshVisit(page)
  await installSfxProbe(page)
  await page.goto('/')
  await booted(page)

  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(await sfxTones(page)).toBe(0)

  await page.keyboard.press('p')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowDown')
  await expect(page.locator('[data-testid="pause-sound"]')).toHaveClass(/is-focused/)

  // 开：手势内试听（confirm 两段音），状态与底栏软键一致，并落盘
  await page.keyboard.press('ArrowRight')
  await expect(page.locator('[data-testid="pause-sound"] .seg-cell.on')).toHaveText('ON')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/ON/)
  expect(await sfxTones(page)).toBeGreaterThanOrEqual(2)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBe('1')

  // 关：不试听、恢复静音
  const tonesAfterOn = await sfxTones(page)
  await page.keyboard.press('ArrowLeft')
  await expect(page.locator('[data-testid="pause-sound"] .seg-cell.on')).toHaveText('OFF')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(await sfxTones(page)).toBe(tonesAfterOn)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBe('0')

  // 再开一次并关菜单；刷新后仍是开（持久化）
  await page.keyboard.press('ArrowRight')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/ON/)
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)

  await page.reload()
  await booted(page)
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/ON/)
  await expectNoFirstGestureOverlay(page)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBe('1')
})

test('设置弹窗鼠标开/关音效 → 手势内试听 → 刷新后持久化', async ({ page }) => {
  await freshVisit(page)
  await installSfxProbe(page)
  await page.goto('/')
  await booted(page)
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)

  await page.click('[data-testid="softkey-menu"]')
  await page.click('[data-testid="pause-settings"]')
  const dialog = page.locator('[data-testid="settings-dialog"]')
  await expect(dialog).toBeVisible()
  const soundRow = page.locator('[data-testid="set-sound"]')
  await expect(soundRow).toContainText('关')

  // 开：鼠标点行切换 + 试听
  await soundRow.click()
  await expect(soundRow).toContainText('开')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/ON/)
  expect(await sfxTones(page)).toBeGreaterThanOrEqual(2)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBe('1')

  // 关：恢复静音，不再试听
  const tonesAfterOn = await sfxTones(page)
  await soundRow.click()
  await expect(soundRow).toContainText('关')
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
  expect(await sfxTones(page)).toBe(tonesAfterOn)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBe('0')

  // 再开，关设置与菜单；刷新后仍是开
  await soundRow.click()
  await expect(soundRow).toContainText('开')
  await page.click('[data-testid="settings-close"]')
  await expect(dialog).toHaveCount(0)
  await page.click('[data-testid="pause-resume"]')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)

  await page.reload()
  await booted(page)
  await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/ON/)
  await expectNoFirstGestureOverlay(page)
  expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBe('1')
})
