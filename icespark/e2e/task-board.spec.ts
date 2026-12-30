import AxeBuilder from '@axe-core/playwright'
import { expect, test } from './test'

import { scanViolations } from './a11y-known'
import { booted, press } from './helpers'
import { localInputAfter, makeTask, stubTaskBoard } from './task-board-fixtures'

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
})

test('超管：标签栏多出第 5 个页签「任务板」，Tab 循环覆盖 5 枚', async ({ page }) => {
  await stubTaskBoard(page, { role: 'superuser' })
  await page.goto('/about')
  await booted(page)

  await expect(page.locator('[data-testid="tabbar"] .tab')).toHaveCount(5)
  await expect(page.locator('[data-testid="tab-tasks"]')).toContainText('任务板')

  await press(page, 'Tab')
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'tasks')
  await expect(page.locator('[data-testid="tab-tasks"]')).toHaveClass(/on/)
  await expect(page).toHaveTitle(/任务板/)

  await press(page, 'Tab')
  await expect(page).toHaveURL(/\/$/)
  await press(page, 'Shift+Tab')
  await expect(page).toHaveURL(/\/tasks$/)
  await press(page, 'Shift+Tab')
  await expect(page).toHaveURL(/\/about$/)
})

test('非超管：只看到 4 个页签，Tab 不经过任务板；直访 /tasks 仅超管可见且不发任务请求', async ({
  page,
}) => {
  const state = await stubTaskBoard(page, { role: 'user' })
  await page.goto('/about')
  await booted(page)

  await expect(page.locator('[data-testid="tabbar"] .tab')).toHaveCount(4)
  await expect(page.locator('[data-testid="tab-tasks"]')).toHaveCount(0)

  await press(page, 'Tab')
  await expect(page).toHaveURL(/\/$/)
  await press(page, 'Shift+Tab')
  await expect(page).toHaveURL(/\/about$/)
  await press(page, 'Shift+Tab')
  await expect(page).toHaveURL(/\/links$/)

  await page.goto('/tasks')
  await booted(page)

  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'tasks')
  await expect(page.locator('main h1')).toHaveText('任务板')
  await expect(page.locator('[data-testid="tasks-denied"]')).toContainText('仅超管可见')
  await expect(page.locator('[data-testid="tasks-new"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-form"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="login-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="tabbar"] .tab')).toHaveCount(4)
  await expect(page.locator('[data-testid="tab-tasks"]')).toHaveCount(0)
  expect(state.requests).toEqual([])

  await press(page, 'Tab')
  await expect(page).toHaveURL(/\/$/)
})

test('未登录深链接 /tasks：守卫送回主页并弹登录框，不发任务请求', async ({ page }) => {
  const state = await stubTaskBoard(page, { role: 'anonymous' })
  await page.goto('/tasks')
  await booted(page)

  await expect(page).toHaveURL(/\/$/)
  await expect(page.locator('[data-testid="login-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="login-notice"]')).toHaveText('这个页面要先登录')
  expect(state.requests).toEqual([])
})

test('冷缓存深链接 /tasks：/api/auth/me 异步确认超管后自动加载任务板与第 5 页签', async ({
  page,
}) => {
  await stubTaskBoard(page, { role: 'superuser', seedUserCache: false })
  await page.goto('/tasks')
  await booted(page)

  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(5)
  await expect(page.locator('[data-testid="tabbar"] .tab')).toHaveCount(5)
  await expect(page.locator('[data-testid="tab-tasks"]')).toHaveClass(/on/)
  await expect(page.locator('[data-testid="tasks-denied"]')).toHaveCount(0)
})

test('三分类与筛选：任务 / 定时任务 / 周期任务各自请求与渲染', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(5)
  await expect(page.locator('[data-testid="task-card"] h2').first()).toHaveText('写一篇像素文章')
  const firstGet = state.requests.find((item) => item.method === 'GET' && item.path === '/api/tasks')
  expect(firstGet?.search).toContain('scope=all')
  await expect(page.locator('[data-testid="task-card"]').nth(2).locator('[data-testid="task-status"]')).toHaveText('进行中')

  await page.click('[data-testid="filter-open"]')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(2)
  const filtered = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/tasks')
    .slice(-1)[0]
  expect(filtered?.search).toContain('status=open')
  await expect(page.locator('[data-testid="filter-open"]')).toHaveAttribute('aria-pressed', 'true')

  await page.click('[data-testid="filter-completed"]')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-card"] h2')).toHaveText('已完成的任务')

  await page.click('[data-testid="tasks-cat-once"]')
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'once')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="schedule-card"] h2')).toHaveText(['明早提醒', '已触发的定时'])
  await expect(page.locator('[data-testid="filter-all"]')).toHaveAttribute('aria-pressed', 'true')

  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'periodic')
  await expect(page.locator('[data-testid="schedule-card"] h2')).toHaveText(['每日日报', '周报（唯一）'])

  const per = page.locator('[data-testid="schedule-card"]').first()
  await expect(per).toContainText('每 1 天')
  await expect(per.locator('[data-testid="schedule-next-run"]')).not.toHaveText('—')
  await expect(per.locator('[data-testid="schedule-last-run"]')).not.toHaveText('—')
  await expect(per.locator('[data-testid="schedule-last-result"]')).toHaveText('created（已创建任务）')
  const skip = page.locator('[data-testid="schedule-card"]').nth(1)
  await expect(skip.locator('[data-testid="schedule-last-result"]')).toHaveText('skipped_unique（唯一性跳过）')

  await page.click('[data-testid="filter-disabled"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="schedule-card"] h2')).toHaveText('周报（唯一）')
})

test('分页与筛选联动：自适应每页 4 条走 offset；在「待接取」筛选下取消后从列表移出', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  const many = Array.from({ length: 12 }, (_, index) =>
    makeTask({
      id: `t-page-${index + 1}`,
      title: `分页任务 ${index + 1}`,
      description: '分页夹具',
      created_at: `2026-12-${String(22 - Math.floor(index / 6)).padStart(2, '0')}T${String(23 - (index % 6)).padStart(2, '0')}:00:00.000Z`,
    }),
  )
  const state = await stubTaskBoard(page, { tasks: many })
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="tasks-list-area"]')).toHaveAttribute('data-page-size', '4')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 3')
  await expect(page.locator('[data-testid="pager-prev"]')).toBeDisabled()
  await expect(page.locator('[data-testid="pager-next"]')).toBeEnabled()
  await page.click('[data-testid="pager-next"]')
  await expect(page).toHaveURL(/[?&]page=2/)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 3')
  const secondPageGet = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/tasks')
    .slice(-1)[0]
  expect(secondPageGet?.search).toContain('offset=4')

  await page.click('[data-testid="page-dot-3"]')
  await expect(page).toHaveURL(/[?&]page=3/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 3 / 3')
  await expect(page.locator('[data-testid="pager-next"]')).toBeDisabled()

  await page.click('[data-testid="filter-open"]')
  await expect(page).toHaveURL((url) => !url.searchParams.has('page'))
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 3')
  await page.locator('[data-testid="task-card"]').first().locator('[data-testid="task-cancel"]').click()
  await page.click('[data-testid="task-confirm-ok"]')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(3)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 3')
  expect(state.tasks.length).toBe(12)
})

test('四态：读取失败显示后端原文并可重试；空列表显式空态', async ({ page }) => {
  let fail = true
  const state = await stubTaskBoard(page, {
    onRequest: ({ method, path }) => {
      if (fail && method === 'GET' && path === '/api/tasks') {
        return { status: 500, body: { detail: '数据库开小差' } }
      }
      return null
    },
  })
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="tasks-error"]')).toBeVisible()
  await expect(page.locator('[data-testid="tasks-error-detail"]')).toHaveText('数据库开小差')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(0)

  fail = false
  await page.click('[data-testid="tasks-retry"]')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(5)

  state.tasks.splice(0, state.tasks.length)
  await page.click('[data-testid="filter-open"]')
  await expect(page.locator('[data-testid="tasks-empty"]')).toBeVisible()
  await expect(page.locator('[data-testid="tasks-empty"]')).toContainText('还没有符合条件的任务')
})

test('发布任务：表单含模板字段，POST 请求体符合契约并重新读取列表', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await page.click('[data-testid="tasks-new"]')
  const dialog = page.locator('[data-testid="task-form-dialog"]')
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('h2')).toHaveText('发布任务')
  await expect(page.locator('[data-testid="task-form-title"]')).toBeFocused()
  await expect(page.locator('[data-testid="task-assignee"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="task-form-group"] option')).toHaveCount(3)
  await expect(page.locator('[data-testid^="task-tag-suggest-"]')).toHaveCount(3)
  await expect(page.locator('[data-testid="task-count"]')).toHaveValue('1')

  await page.fill('[data-testid="task-form-title"]', '新发布任务')
  await page.fill('[data-testid="task-form-description"]', '请完成一篇像素文章')
  await page.check('[data-testid="task-assignee"][data-userid="u-ai"]')
  await page.selectOption('[data-testid="task-form-group"]', 'g-2')
  await page.click('[data-testid="task-tag-suggest-像素"]')
  await page.click('[data-testid="task-tag-suggest-日记"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="日记"]')).toHaveCount(1)
  await page.fill('[data-testid="task-count"]', '2')

  await page.click('[data-testid="task-req-add"]')
  const reqTitles = page.locator('[data-testid="task-req-title"]')
  await expect(reqTitles).toHaveCount(1)
  await reqTitles.nth(0).fill('第一篇标题')
  await page.click('[data-testid="task-req-tag-suggest-0-排版"]')
  await page.click('[data-testid="task-req-add"]')
  await expect(reqTitles).toHaveCount(2)
  await reqTitles.nth(1).fill('第二篇标题')
  await page.click('[data-testid="task-req-tag-suggest-1-日记"]')
  await expect(page.locator('[data-testid="task-req-add"]')).toBeDisabled()

  const getsBefore = state.requests.filter((item) => item.method === 'GET' && item.path === '/api/tasks').length
  await page.click('[data-testid="task-form-submit"]')
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已发布任务')
  expect(state.writes).toHaveLength(1)
  expect(state.writes[0]).toMatchObject({
    method: 'POST',
    path: '/api/admin/tasks',
    body: {
      title: '新发布任务',
      description: '请完成一篇像素文章',
      target_group_id: 'g-2',
      target_tags: ['像素', '日记'],
      target_post_count: 2,
      post_requirements: [
        { title: '第一篇标题', tags: ['排版'] },
        { title: '第二篇标题', tags: ['日记'] },
      ],
      allowed_user_ids: ['u-ai'],
    },
  })

  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(6)
  await expect(page.locator('[data-testid="task-card"] h2').first()).toHaveText('新发布任务')
  await expect(page.locator('[data-testid="filter-all"]')).toHaveAttribute('aria-pressed', 'true')
  expect(state.requests.filter((item) => item.method === 'GET' && item.path === '/api/tasks').length).toBe(getsBefore + 1)
})

test('编辑任务：仅 open 卡片有编辑入口，PUT 整体替换并就地更新', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  const cards = page.locator('[data-testid="task-card"]')
  const openCard = cards.nth(0)
  await expect(openCard.locator('[data-testid="task-edit"]')).toHaveCount(1)
  await expect(openCard.locator('[data-testid="task-delete"]')).toHaveCount(1)
  const schedCard = cards.nth(1)
  await expect(schedCard.locator('[data-testid="task-edit"]')).toHaveCount(1)
  await expect(schedCard.locator('[data-testid="task-delete"]')).toHaveCount(0)
  const doing = cards.nth(2)
  await expect(doing.locator('[data-testid="task-edit"]')).toHaveCount(0)
  await expect(doing.locator('[data-testid="task-cancel"]')).toHaveCount(1)
  await expect(doing.locator('[data-testid="task-delete"]')).toHaveCount(0)
  const done = cards.nth(3)
  await expect(done.locator('[data-testid="task-edit"]')).toHaveCount(0)
  await expect(done.locator('[data-testid="task-cancel"]')).toHaveCount(0)
  await expect(done.locator('[data-testid="task-delete"]')).toHaveCount(0)

  await openCard.locator('[data-testid="task-edit"]').click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑任务')
  await expect(page.locator('[data-testid="task-form-title"]')).toHaveValue('写一篇像素文章')
  await expect(page.locator('[data-testid="task-form-description"]')).toHaveValue(
    '介绍 icespark 的像素皮肤与键盘交互。',
  )
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue('g-1')
  await expect(page.locator('[data-testid="task-count"]')).toHaveValue('2')
  await expect(page.locator('[data-testid="task-req-title"]')).toHaveValue('标题 A')
  await expect(page.locator('[data-testid="task-assignee"][data-userid="u-ai"]')).toBeChecked()
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-req-tag-chip"][data-tag="排版"]')).toHaveCount(1)

  await page.fill('[data-testid="task-form-title"]', '改过的任务')
  await page.fill('[data-testid="task-count"]', '1')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)

  expect(state.writes).toHaveLength(1)
  expect(state.writes[0]).toMatchObject({ method: 'PUT', path: '/api/admin/tasks/t-open' })
  expect(state.writes[0]?.body).toMatchObject({
    title: '改过的任务',
    target_post_count: 1,
    target_group_id: 'g-1',
    allowed_user_ids: ['u-ai'],
  })
  expect(state.requests.filter((item) => item.method === 'GET' && item.path === '/api/tasks')).toHaveLength(1)
  await expect(cards.first().locator('h2')).toHaveText('改过的任务')
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已保存任务')
})

test('表单口径：不限制文章数量发 null，指定 0 篇允许且要求为空', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '不限制任务')
  await page.fill('[data-testid="task-form-description"]', '数量不限制')
  await page.check('[data-testid="task-count-unlimited"]')
  await expect(page.locator('[data-testid="task-count"]')).toBeDisabled()
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  expect(state.writes[0]?.body).toMatchObject({
    title: '不限制任务',
    target_post_count: null,
  })

  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '零篇任务')
  await page.fill('[data-testid="task-form-description"]', '不需要提交文章')
  await page.fill('[data-testid="task-count"]', '0')
  await expect(page.locator('[data-testid="task-req-add"]')).toBeDisabled()
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  expect(state.writes[1]?.body).toMatchObject({
    title: '零篇任务',
    target_post_count: 0,
    post_requirements: [],
  })
})

test('取消任务：二次确认后 POST cancel，状态与可用动作就地更新', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  const doing = page.locator('[data-testid="task-card"]').nth(2)
  await doing.locator('[data-testid="task-cancel"]').click()
  const dialog = page.locator('[data-testid="task-confirm-dialog"]')
  await expect(dialog).toBeVisible()
  await expect(page.locator('[data-testid="task-confirm-title"]')).toContainText('取消任务「进行中的任务」')
  await expect(page.locator('[data-testid="task-confirm-cancel"]')).toBeFocused()
  await page.click('[data-testid="task-confirm-cancel"]')
  await expect(dialog).toHaveCount(0)
  expect(state.writes).toEqual([])

  await doing.locator('[data-testid="task-cancel"]').click()
  await page.click('[data-testid="task-confirm-ok"]')
  await expect(dialog).toHaveCount(0)
  expect(state.writes).toHaveLength(1)
  expect(state.writes[0]).toMatchObject({ method: 'POST', path: '/api/admin/tasks/t-doing/cancel' })
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已取消任务「进行中的任务」')
  const updated = page.locator('[data-testid="task-card"]').nth(2)
  await expect(updated.locator('[data-testid="task-status"]')).toHaveText('已取消')
  await expect(updated.locator('[data-testid="task-cancel"]')).toHaveCount(0)
  await expect(updated.locator('[data-testid="task-edit"]')).toHaveCount(0)
  await expect(updated.locator('[data-testid="task-view"]')).toHaveCount(1)
})

test('删除任务：仅 open 且无 schedule_id 的卡片有删除；确认后 DELETE 并就地移除', async ({
  page,
}) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  const cards = page.locator('[data-testid="task-card"]')
  await cards.nth(0).locator('[data-testid="task-delete"]').click()
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toContainText('删除任务「写一篇像素文章」')
  await page.click('[data-testid="task-confirm-ok"]')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  expect(state.writes).toEqual([{ method: 'DELETE', path: '/api/admin/tasks/t-open', body: null }])
  await expect(cards).toHaveCount(4)
  await expect(cards.first().locator('h2')).toHaveText('排程生成的任务')
  expect(state.requests.filter((item) => item.method === 'GET' && item.path === '/api/tasks')).toHaveLength(1)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已删除任务「写一篇像素文章」')
})

test('查看完成情况：接取者、进度文本、提交文章 id 与标题都在详情里', async ({ page }) => {
  await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  const cards = page.locator('[data-testid="task-card"]')
  await cards.nth(3).locator('[data-testid="task-view"]').click()
  const dialog = page.locator('[data-testid="task-detail-dialog"]')
  await expect(dialog).toBeVisible()
  await expect(page.locator('[data-testid="task-detail-status"]')).toHaveText('已完成')
  await expect(page.locator('[data-testid="task-detail-claimer"]')).toHaveText('AI 写手')
  await expect(page.locator('[data-testid="task-detail-progress"]')).toContainText('已完成全部章节')
  const posts = page.locator('[data-testid="task-submitted-post"]')
  await expect(posts).toHaveCount(2)
  await expect(posts.nth(0)).toContainText('p-1')
  await expect(posts.nth(0).locator('[data-testid="task-submitted-title"]')).toHaveText('《夹具文章 1》')
  await expect(posts.nth(1)).toContainText('p-2')
  await expect(posts.nth(1).locator('[data-testid="task-submitted-title"]')).toHaveText('《夹具文章 2》')
  await page.click('[data-testid="task-detail-close"]')
  await expect(dialog).toHaveCount(0)

  await cards.nth(2).locator('[data-testid="task-view"]').click()
  await expect(page.locator('[data-testid="task-detail-claimer"]')).toHaveText('AI 写手')
  await expect(page.locator('[data-testid="task-detail-progress"]')).toContainText('正在整理提纲，已完成第一节')
  await expect(page.locator('[data-testid="task-detail-no-submitted"]')).toContainText('尚未提交文章')
  await press(page, 'Escape')
  await expect(dialog).toHaveCount(0)

  await cards.nth(0).locator('[data-testid="task-view"]').click()
  await expect(page.locator('[data-testid="task-detail-requirement"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-detail-requirement"]')).toContainText('标题「标题 A」')
  await expect(page.locator('[data-testid="task-detail-requirement"]')).toContainText('标签 排版')
  await press(page, 'Escape')
  await expect(dialog).toHaveCount(0)
})

test('定时任务：新建（分钟精度）、编辑未触发、启停、删除未生成任务的', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await page.click('[data-testid="tasks-cat-once"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  const first = page.locator('[data-testid="schedule-card"]').first()
  const triggered = page.locator('[data-testid="schedule-card"]').nth(1)
  await expect(first.locator('[data-testid="schedule-state"]')).toHaveText('启用中')
  await expect(triggered.locator('[data-testid="schedule-state"]')).toHaveText('已发布')
  await expect(triggered.locator('[data-testid="schedule-triggered"]')).toHaveCount(0)
  await expect(triggered.locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  await expect(triggered.locator('[data-testid="schedule-toggle"]')).toHaveCount(0)
  await expect(triggered.locator('[data-testid="schedule-delete"]')).toHaveCount(0)

  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('新建定时任务')
  await expect(page.locator('[data-testid="schedule-run-at"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-interval"]')).toHaveCount(0)
  await page.fill('[data-testid="task-form-title"]', '一次性排程')
  await page.fill('[data-testid="task-form-description"]', '到点发布任务')
  const runLocal = localInputAfter(180)
  await page.fill('[data-testid="schedule-run-at"]', runLocal)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)

  const createWrite = state.writes.find(
    (item) => item.method === 'POST' && item.path === '/api/admin/task-schedules',
  )
  expect(createWrite?.body).toMatchObject({
    kind: 'once',
    title: '一次性排程',
    description: '到点发布任务',
    run_at: new Date(runLocal).toISOString(),
    interval: null,
    unit: null,
    unique: false,
    enabled: true,
    target_post_count: 1,
    target_tags: [],
    post_requirements: [],
    allowed_user_ids: [],
    target_group_id: null,
  })
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(3)
  await expect(page.locator('[data-testid="schedule-card"] h2').first()).toHaveText('一次性排程')
  await expect(
    page.locator('[data-testid="schedule-card"]').first().locator('[data-testid="schedule-next-run"]'),
  ).not.toHaveText('—')

  const onceCard = page.locator('[data-testid="schedule-card"]').filter({ hasText: '明早提醒' })
  await onceCard.locator('[data-testid="schedule-edit"]').click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑定时任务')
  const originalRun = await page.locator('[data-testid="schedule-run-at"]').inputValue()
  await page.fill('[data-testid="task-form-title"]', '明早提醒 v2')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const editWrite = state.writes.find(
    (item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-once-1',
  )
  expect(editWrite?.body).toMatchObject({
    kind: 'once',
    title: '明早提醒 v2',
    run_at: new Date(originalRun).toISOString(),
    enabled: true,
    interval: null,
    unit: null,
    unique: false,
  })
  await expect(
    page.locator('[data-testid="schedule-card"]').filter({ hasText: '明早提醒 v2' }),
  ).toHaveCount(1)

  const editedCard = page.locator('[data-testid="schedule-card"]').filter({ hasText: '明早提醒 v2' })
  await editedCard.locator('[data-testid="schedule-toggle"]').click()
  await expect(editedCard.locator('[data-testid="schedule-state"]')).toHaveText('已停用')
  const toggles = state.writes.filter(
    (item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-once-1',
  )
  expect(toggles.slice(-1)[0]?.body).toMatchObject({
    enabled: false,
    title: '明早提醒 v2',
    kind: 'once',
  })
  await editedCard.locator('[data-testid="schedule-toggle"]').click()
  await expect(editedCard.locator('[data-testid="schedule-state"]')).toHaveText('启用中')

  await editedCard.locator('[data-testid="schedule-delete"]').click()
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toContainText('删除定时任务「明早提醒 v2」')
  await page.click('[data-testid="task-confirm-ok"]')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  expect(state.writes.slice(-1)[0]).toMatchObject({ method: 'DELETE', path: '/api/admin/task-schedules/s-once-1' })
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await expect(
    page.locator('[data-testid="schedule-card"]').filter({ hasText: '已触发的定时' }).locator('[data-testid="schedule-delete"]'),
  ).toHaveCount(0)
})

test('周期任务：新建含周期与唯一性、展示 next/last/last_result、编辑与启停、未生成任务才可删', async ({
  page,
}) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  const per = page.locator('[data-testid="schedule-card"]').filter({ hasText: '每日日报' })
  const skip = page.locator('[data-testid="schedule-card"]').filter({ hasText: '周报（唯一）' })
  await expect(per.locator('[data-testid="schedule-unique-state"]')).toContainText('开')
  await expect(per.locator('[data-testid="schedule-last-result"]')).toHaveText('created（已创建任务）')
  await expect(per.locator('[data-testid="schedule-next-run"]')).not.toHaveText('—')
  await expect(per.locator('[data-testid="schedule-last-run"]')).not.toHaveText('—')
  await expect(per.locator('[data-testid="schedule-delete"]')).toHaveCount(0)
  await expect(skip.locator('[data-testid="schedule-delete"]')).toHaveCount(1)
  await expect(skip.locator('[data-testid="schedule-last-result"]')).toHaveText('skipped_unique（唯一性跳过）')
  await expect(skip.locator('[data-testid="schedule-toggle"]')).toHaveText('启用')

  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('新建周期任务')
  await page.fill('[data-testid="task-form-title"]', '双周周刊')
  await page.fill('[data-testid="task-form-description"]', '每两周出一篇总结')
  const runLocal = localInputAfter(240)
  await page.fill('[data-testid="schedule-run-at"]', runLocal)
  await page.fill('[data-testid="schedule-interval"]', '2')
  await page.selectOption('[data-testid="schedule-unit"]', 'week')
  await page.check('[data-testid="schedule-unique"]')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const createWrite = state.writes.find(
    (item) => item.method === 'POST' && item.path === '/api/admin/task-schedules',
  )
  expect(createWrite?.body).toMatchObject({
    kind: 'periodic',
    title: '双周周刊',
    description: '每两周出一篇总结',
    run_at: new Date(runLocal).toISOString(),
    interval: 2,
    unit: 'week',
    unique: true,
    enabled: true,
    target_post_count: 1,
  })
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(3)
  const created = page.locator('[data-testid="schedule-card"]').filter({ hasText: '双周周刊' })
  await expect(created).toContainText('每 2 周')
  await expect(created.locator('[data-testid="schedule-unique-state"]')).toContainText('开')

  await skip.locator('[data-testid="schedule-edit"]').click()
  await expect(page.locator('[data-testid="schedule-interval"]')).toHaveValue('1')
  await expect(page.locator('[data-testid="schedule-unit"]')).toHaveValue('week')
  await expect(page.locator('[data-testid="schedule-unique"]')).toBeChecked()
  await expect(page.locator('[data-testid="schedule-enabled"]')).not.toBeChecked()
  await page.fill('[data-testid="schedule-interval"]', '3')
  await page.selectOption('[data-testid="schedule-unit"]', 'day')
  await page.check('[data-testid="schedule-enabled"]')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const editWrite = state.writes.find(
    (item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-per-skip',
  )
  expect(editWrite?.body).toMatchObject({
    kind: 'periodic',
    interval: 3,
    unit: 'day',
    unique: true,
    enabled: true,
  })
  await expect(skip).toContainText('每 3 天')
  await expect(skip.locator('[data-testid="schedule-state"]')).toHaveText('启用中')

  await per.locator('[data-testid="schedule-toggle"]').click()
  await expect(per.locator('[data-testid="schedule-state"]')).toHaveText('已停用')
  const toggleWrite = state.writes.find(
    (item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-per',
  )
  expect(toggleWrite?.body).toMatchObject({
    kind: 'periodic',
    enabled: false,
    interval: 1,
    unit: 'day',
    unique: true,
  })

  await skip.locator('[data-testid="schedule-delete"]').click()
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toContainText('删除周期任务「周报（唯一）」')
  await page.click('[data-testid="task-confirm-ok"]')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  expect(state.writes.slice(-1)[0]).toMatchObject({ method: 'DELETE', path: '/api/admin/task-schedules/s-per-skip' })
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
})

test('校验与错误原文：本地校验拦住，后端 400 原文留在弹窗；一次性时间必须在未来', async ({
  page,
}) => {
  const state = await stubTaskBoard(page, {
    onRequest: ({ method, path }) => {
      if (method === 'POST' && path === '/api/admin/tasks') {
        return { status: 400, body: { detail: '指定分组不存在' } }
      }
      return null
    },
  })
  await page.goto('/tasks')
  await booted(page)

  await page.click('[data-testid="tasks-new"]')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toHaveText('✕ 标题必填（1–200 字）')
  expect(state.writes).toEqual([])

  await page.fill('[data-testid="task-form-title"]', '检验任务')
  await page.fill('[data-testid="task-form-description"]', '描述')
  await page.fill('[data-testid="task-count"]', '2')
  await page.click('[data-testid="task-req-add"]')
  await page.click('[data-testid="task-req-add"]')
  await expect(page.locator('[data-testid="task-req-title"]')).toHaveCount(2)
  await page.locator('[data-testid="task-req-title"]').nth(0).fill('A')
  await page.locator('[data-testid="task-req-title"]').nth(1).fill('B')
  await page.fill('[data-testid="task-count"]', '1')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toHaveText(
    '✕ 单篇要求 2 条，不能超过指定文章数量 1',
  )
  expect(state.writes).toEqual([])

  await page.locator('[data-testid="task-req-remove"]').nth(1).click()
  await expect(page.locator('[data-testid="task-req-title"]')).toHaveCount(1)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toHaveText('✕ 指定分组不存在')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  expect(state.writes).toHaveLength(1)
  await page.click('[data-testid="task-form-cancel"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)

  await page.click('[data-testid="tasks-cat-once"]')
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '过去时间')
  await page.fill('[data-testid="task-form-description"]', '描述')
  await page.fill('[data-testid="schedule-run-at"]', localInputAfter(-60))
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toHaveText('✕ 触发时间必须晚于当前时间')
  expect(state.writes).toHaveLength(1)
  await page.click('[data-testid="task-form-cancel"]')
})

test('纯键盘：方向键/WASD 栅格走位，回车开详情与详情动作，二次确认与 ESC 菜单', async ({
  page,
}) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  const cards = page.locator('[data-testid="task-card"]')
  await expect(cards.first()).toHaveClass(/is-focused/)

  // 2 列栅格：→ 同列下一张，s/down 换行同列，a/left 回同行前一列，w/up 回上一行
  await press(page, 'ArrowRight')
  await expect(cards.nth(1)).toHaveClass(/is-focused/)
  await press(page, 's')
  await expect(cards.nth(3)).toHaveClass(/is-focused/)
  await press(page, 'a')
  await expect(cards.nth(2)).toHaveClass(/is-focused/)
  await press(page, 'ArrowUp')
  await expect(cards.nth(0)).toHaveClass(/is-focused/)

  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-detail-close"]')).toBeFocused()
  await press(page, 'Escape')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toHaveCount(0)
  await expect(cards.nth(0)).toHaveClass(/is-focused/)

  // ↑ 从栅格首行到筛选行 → 切到「待接取」筛选（URL 同步、回到第 1 页）
  await press(page, 'ArrowUp')
  await expect(page.locator('[data-testid="filter-all"]')).toHaveClass(/is-focused/)
  await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="filter-open"]')).toHaveClass(/is-focused/)
  await press(page, 'Enter')
  await expect(page).toHaveURL(/[?&]status=open/)
  await expect(cards).toHaveCount(2)
  await press(page, 'ArrowDown')
  await expect(cards.nth(0)).toHaveClass(/is-focused/)

  // 详情弹窗里 Tab 到动作按钮：编辑
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await page.keyboard.press('Tab')
  await expect(page.locator('[data-testid="task-detail-edit"]')).toBeFocused()
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-form-title"]')).toBeFocused()
  await press(page, 'Escape')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await press(page, 'Escape')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(cards.nth(0)).toHaveClass(/is-focused/)

  // 详情弹窗里 Tab 到「取消」→ 二次确认 → ESC 取消 → 再确认
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await page.keyboard.press('Tab')
  await page.keyboard.press('Tab')
  await expect(page.locator('[data-testid="task-detail-cancel"]')).toBeFocused()
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-confirm-cancel"]')).toBeFocused()
  await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="task-confirm-ok"]')).toHaveClass(/is-focused/)
  await press(page, 'Escape')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  await expect(cards.nth(0)).toHaveClass(/is-focused/)

  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await page.keyboard.press('Tab')
  await page.keyboard.press('Tab')
  await expect(page.locator('[data-testid="task-detail-cancel"]')).toBeFocused()
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toBeVisible()
  await press(page, 'ArrowRight')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  expect(state.writes).toHaveLength(1)
  expect(state.writes[0]).toMatchObject({ method: 'POST', path: '/api/admin/tasks/t-open/cancel' })
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已取消任务「写一篇像素文章」')
  await expect(cards).toHaveCount(1)
  await expect(cards.nth(0)).toHaveClass(/is-focused/)
  expect(state.tasks.find((item) => item.id === 't-open')?.status).toBe('cancelled')

  await press(page, 'Escape')
  await expect(page.locator('[data-testid="pause"]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
})

test('纯键盘：Tab 进模态循环跑完表单并回车提交，焦点回位到「发布任务」', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await press(page, 'ArrowUp')
  for (let i = 0; i < 5; i += 1) await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="tasks-new"]')).toHaveClass(/is-focused/)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-form-title"]')).toBeFocused()

  await page.keyboard.type('键盘发布任务')
  await press(page, 'Tab')
  await expect(page.locator('[data-testid="task-form-description"]')).toBeFocused()
  await page.keyboard.type('用键盘填写描述')

  const submit = page.locator('[data-testid="task-form-submit"]')
  let reached = false
  for (let i = 0; i < 40 && !reached; i += 1) {
    await page.keyboard.press('Tab')
    reached = await submit.evaluate((el) => el === document.activeElement)
  }
  expect(reached, 'Tab 应能在模态内走到提交按钮').toBe(true)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已发布任务「键盘发布任务」')
  expect(state.writes[0]).toMatchObject({
    method: 'POST',
    path: '/api/admin/tasks',
    body: {
      title: '键盘发布任务',
      description: '用键盘填写描述',
      target_post_count: 1,
      allowed_user_ids: [],
    },
  })
  await expect(page.locator('[data-testid="tasks-new"]')).toHaveClass(/is-focused/)
})

test('无障碍：任务板列表、表单弹窗与详情弹窗 axe 无已知清单外的违规', async ({ page }) => {
  await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)
  await expect(page.locator('[data-testid="task-card"]').first()).toBeVisible()

  let report = await new AxeBuilder({ page }).analyze()
  expect(scanViolations(report).violations).toEqual([])

  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-assignee"]').first()).toBeVisible()
  report = await new AxeBuilder({ page }).analyze()
  expect(scanViolations(report).violations).toEqual([])
  await page.click('[data-testid="task-form-cancel"]')

  await page.locator('[data-testid="task-card"]').nth(3).locator('[data-testid="task-view"]').click()
  await expect(page.locator('[data-testid="task-submitted-post"]')).toHaveCount(2)
  report = await new AxeBuilder({ page }).analyze()
  expect(scanViolations(report).violations).toEqual([])
})
