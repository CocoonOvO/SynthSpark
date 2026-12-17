import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from './test'

import { scanViolations } from './a11y-known'

import { FIXTURE_POSTS, FIXTURE_USER, stubFixtureApi } from './fixtures'
import { booted, press } from './helpers'

/**
 * P4 用户档案页（`/user/:username`）的用例。
 *
 * 这一页样机里没有，所以断言只钉「旧前端有的东西 + 本仓硬规则」：
 * 深链接能打开 · 用户卡与文章列表真的渲染出来 · 外壳底栏在 · 键盘与鼠标两条路径等价 ·
 * 用户不存在时是页内空态而不是整页 404 · 运行期零报错。
 *
 * FE-09 收口：旧写法先探真实 `/api/posts/` 拿作者与文章数，探不到就整组 `test.skip`；
 * 现在统一用**固定夹具**（夹具作者 `e2e_writer` + 两篇已发布文章 / 空列表 / 不存在的用户名 404），
 * 默认 dev 套件不依赖后端与库数据，也没有任何 skip。
 */

const USERNAME = String(FIXTURE_USER.username)
const DISPLAY_NAME = String(FIXTURE_USER.display_name)
const PROFILE_PATH = `/user/${USERNAME}`
const AUTHOR_POSTS = FIXTURE_POSTS.slice(0, 2)

async function stubProfile(
  page: Page,
  options: { posts?: Record<string, unknown>[] } = {},
): Promise<void> {
  await stubFixtureApi(page, {
    user: FIXTURE_USER,
    userPosts: options.posts ?? AUTHOR_POSTS,
  })
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
})

test('用户档案：深链接直接打开，用户卡 / 统计 / 文章列表 / 底栏都在', async ({ page }) => {
  await stubProfile(page)

  const errors: string[] = []
  const failed: string[] = []
  page.on('pageerror', (error) => errors.push(String(error)))
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    errors.push(message.text())
  })
  page.on('requestfailed', (request) => failed.push(request.url()))
  page.on('response', (response) => {
    if (response.status() < 400) return
    failed.push(`${response.status()} ${response.url()}`)
  })

  await page.goto(PROFILE_PATH)
  await booted(page)

  // 场景是 user：底栏点亮 USER 那一格，URL 就是 /user/:username
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'user')
  await expect(page).toHaveURL(new RegExp(`${PROFILE_PATH}$`))
  await expect(page.locator('[data-testid="deck"]')).toBeVisible()

  // 用户卡：h1 = 显示名（优先 display_name，旧前端口径）、@username、三项统计
  const card = page.locator('[data-testid="user-card"]')
  await expect(card).toBeVisible()
  await expect(card.locator('h1')).toHaveText(DISPLAY_NAME)
  await expect(card).toContainText(`@${USERNAME}`)
  await expect(page.locator('[data-testid="user-stats"] .pstat')).toHaveCount(3)

  // 文章列表：夹具给了两篇已发布文章，卡片要真的渲染出来
  await expect(page.locator('[data-testid="user-posts"]')).toBeVisible()
  await expect(page.locator('[data-testid="user-post-card"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="user-post-card"]').first()).toBeVisible()

  expect(failed).toEqual([])
  expect(errors).toEqual([])
})

test('用户档案：键盘能选卡并按回车进文章', async ({ page }) => {
  await stubProfile(page)

  await page.goto(PROFILE_PATH)
  await booted(page)
  await expect(page.locator('[data-testid="user-post-card"]').first()).toBeVisible()

  // 初始焦点在第一张卡上
  await expect(page.locator('[data-testid="user-post-card"]').first()).toHaveClass(/is-focused/)

  await page.keyboard.press('ArrowDown')
  await expect(page.locator('[data-testid="user-post-card"]').nth(1)).toHaveClass(/is-focused/)

  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/post\/fixture-post-2$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'article')
})

test('用户档案：鼠标点卡与键盘回车到达同一个落点', async ({ page }) => {
  await stubProfile(page)

  // 键盘路径：第一张卡 + 回车
  await page.goto(PROFILE_PATH)
  await booted(page)
  await expect(page.locator('[data-testid="user-post-card"]').first()).toBeVisible()
  await expect(page.locator('[data-testid="user-post-card"]').first()).toHaveClass(/is-focused/)
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/post\//)
  const byKeyboard = page.url()

  // 鼠标路径：点同一张卡
  await page.goto(PROFILE_PATH)
  await booted(page)
  await page.locator('[data-testid="user-post-card"]').first().click()
  await expect(page).toHaveURL(/\/post\//)

  expect(page.url()).toBe(byKeyboard)
})

test('用户档案：返回按钮与 Q 键都能回上一页', async ({ page }) => {
  await stubProfile(page)

  // 键盘 Q：从首页跳进来（历史里有上一页）→ 回到首页
  await page.goto('/')
  await booted(page)
  await page.goto(PROFILE_PATH)
  await booted(page)
  await page.keyboard.press('q')
  await expect(page).toHaveURL(/\/$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'home')

  // 鼠标点返回按钮：同样回到上一页（刚才那一次 /user/... 的上一页是首页）
  await page.goto(PROFILE_PATH)
  await booted(page)
  await page.click('[data-testid="user-back"]')
  await expect(page).toHaveURL(/\/$/)

  // 深链接（历史里没有上一页）：兜底回主页，键盘用户不会卡死在档案页
  await page.goto(PROFILE_PATH)
  await booted(page)
  await press(page, 'q')
  await expect(page).toHaveURL(/\/$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'home')
})

test('用户档案：不存在的用户名给页内空态，不是整页 404、也不是白屏', async ({ page }) => {
  // 固定夹具的用户名只有 e2e_writer；其余用户名一律 404 → 页内「用户不存在」空态
  await stubProfile(page)
  await page.goto('/user/no-such-user-zzz')
  await booted(page)

  // 场景仍然是 user（底栏点亮 USER），只有内容区说这个人不存在
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'user')
  await expect(page.locator('[data-testid="user-missing"]')).toBeVisible()
  await expect(page.locator('[data-testid="user-missing"]')).toContainText('用户不存在')
  // 用户卡还在（h1 仍然存在，这一页不会变成没有一级标题的页面）
  await expect(page.locator('[data-testid="user-card"]').locator('h1')).not.toBeEmpty()
  // 不能落到 404 兜底：404 场景是 error
  await expect(page.locator('.app')).not.toHaveAttribute('data-scene', 'error')
})

test('用户档案：自己出一个 h1（显示名）、文章标题是 h2，层级不跳级', async ({ page }) => {
  await stubProfile(page)
  await page.goto(PROFILE_PATH)
  await booted(page)

  // 外壳对 `user` 场景不发隐藏 h1（App.vue 的 SELF_TITLED_SCENES），所以整页有且只有一个 h1，
  // 而且它就是用户卡里的显示名
  const h1 = page.locator('main h1')
  await expect(h1).toHaveCount(1)
  await expect(h1).toHaveText(DISPLAY_NAME)

  await expect(page.locator('[data-testid="user-post-card"] h2').first()).toBeVisible()

  // axe 的这两条是本页的硬要求：有且只有一个 h1、标题层级不跳级。
  // 底栏小字的对比度是**全站已知取舍**（a11y.spec.ts 有清单），这里不重复判它。
  const report = await new AxeBuilder({ page }).analyze()
  const ids = report.violations.map((v) => v.id)
  expect(ids).not.toContain('page-has-heading-one')
  expect(ids).not.toContain('heading-order')
  // 清单级判定（`e2e/a11y-known.ts` 是唯一一份）：本页不该出现清单外的任何违规
  expect(scanViolations(report).violations).toEqual([])
})

test('用户档案：这个人没有已发布文章时给空态', async ({ page }) => {
  // 固定夹具把作者文章接口给成空列表：不依赖库里真的有一个「零文章的用户」
  await stubProfile(page, { posts: [] })
  await page.goto(PROFILE_PATH)
  await booted(page)

  await expect(page.locator('[data-testid="user-empty"]')).toBeVisible()
  await expect(page.locator('[data-testid="user-empty"]')).toContainText('该用户还没有发布文章')
  // 统计仍在（文章数 0），不是把整页也变成空态
  await expect(page.locator('[data-testid="user-stats"] .pstat')).toHaveCount(3)
})
