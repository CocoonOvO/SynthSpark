import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from './test'

import { scanViolations } from './a11y-known'
import { booted, press } from './helpers'
import { makeSchedule, makeTask, stubTaskBoard } from './task-board-fixtures'

function makeManyTasks(count: number): Record<string, unknown>[] {
  return Array.from({ length: count }, (_, index) =>
    makeTask({
      id: `t-${index + 1}`,
      title: `分页任务 ${index + 1}`,
      description: `第 ${index + 1} 条任务描述`,
      created_at: new Date(Date.UTC(2026, 11, 22, 12, 0, 0) - index * 60_000).toISOString(),
      updated_at: new Date(Date.UTC(2026, 11, 22, 12, 0, 0) - index * 60_000).toISOString(),
    }),
  )
}

async function pageSizeOf(page: Page): Promise<number> {
  return Number(await page.locator('[data-testid="tasks-list-area"]').getAttribute('data-page-size'))
}

async function waitLayoutSettled(page: Page): Promise<void> {
  await expect
    .poll(() =>
      page.evaluate(() => {
        const app = document.querySelector('.app') as HTMLElement | null
        const la = document.querySelector('[data-testid="tasks-list-area"]') as HTMLElement | null
        const sc = document.querySelector('.screen-inner') as HTMLElement | null
        if (!app || !la || !sc) return false
        const cols = Number(la.dataset.columns)
        const size = Number(la.dataset.pageSize)
        const expected = Math.max(1, Math.floor((la.clientHeight + 10) / 160)) * cols
        return (
          Math.abs(app.clientHeight - window.innerHeight) <= 2 &&
          size === expected &&
          sc.scrollHeight <= sc.clientHeight + 1
        )
      }),
    )
    .toBe(true)
}

async function expectNoVerticalScroll(page: Page): Promise<void> {
  await waitLayoutSettled(page)
  const metrics = await page.evaluate(() => {
    const scroller = document.querySelector('.screen-inner') as HTMLElement
    const screen = document.querySelector('[data-testid="screen"]')!.getBoundingClientRect()
    const list = document.querySelector('[data-testid="tasks-list-area"]')!.getBoundingClientRect()
    const foot = document.querySelector('[data-testid="tasks-pager"]')!.getBoundingClientRect()
    const grid = document.querySelector('.grid')?.getBoundingClientRect() ?? null
    return {
      sh: scroller.scrollHeight,
      ch: scroller.clientHeight,
      screenTop: screen.top,
      screenBottom: screen.bottom,
      listTop: list.top,
      listBottom: list.bottom,
      footTop: foot.top,
      footBottom: foot.bottom,
      gridTop: grid?.top ?? null,
      gridBottom: grid?.bottom ?? null,
      innerHeight: window.innerHeight,
    }
  })
  expect(metrics.sh, '列表页整体不应产生纵向滚动').toBeLessThanOrEqual(metrics.ch + 1)
  expect(metrics.footTop).toBeGreaterThanOrEqual(metrics.screenTop - 1)
  expect(metrics.footBottom).toBeLessThanOrEqual(metrics.screenBottom + 1)
  expect(metrics.footBottom).toBeLessThanOrEqual(metrics.innerHeight + 1)
  expect(metrics.listBottom).toBeLessThanOrEqual(metrics.footTop + 1)
  if (metrics.gridTop !== null && metrics.gridBottom !== null) {
    expect(metrics.gridTop).toBeGreaterThanOrEqual(metrics.listTop - 1)
    expect(metrics.gridBottom).toBeLessThanOrEqual(metrics.listBottom + 1)
  }
}

/* ────────────── 多视口 / 自适应 ────────────── */

test('多视口：1280×800 / 1440×900 / 1920×1080 / 窄屏都无纵向滚动，标题到翻页条全在一屏', async ({
  page,
}) => {
  await stubTaskBoard(page, { tasks: makeManyTasks(15) })

  for (const [width, height] of [
    [1280, 800],
    [1440, 900],
    [1920, 1080],
    [720, 800],
  ] as const) {
    await page.setViewportSize({ width, height })
    await page.goto('/tasks')
    await booted(page)
    await expect(page.locator('[data-testid="task-card"]').first()).toBeVisible()
    await expectNoVerticalScroll(page)

    const layout = await page.evaluate(() => {
      const rect = (selector: string) =>
        document.querySelector(selector)!.getBoundingClientRect()
      const screen = rect('[data-testid="screen"]')
      const head = rect('.scene-head')
      const title = rect('main h1')
      const cats = rect('.cat-row')
      const tools = rect('.toolbar')
      const list = rect('[data-testid="tasks-list-area"]')
      const foot = rect('[data-testid="tasks-pager"]')
      const grid = document.querySelector('[data-testid="tasks-cards"]')
      const listEl = document.querySelector('[data-testid="tasks-list-area"]') as HTMLElement
      const inScreen = (r: DOMRect) => r.top >= screen.top - 1 && r.bottom <= screen.bottom + 1
      const cards = [...document.querySelectorAll('[data-testid="task-card"]')]
      return {
        allInScreen: [head, title, cats, tools, list, foot].every(inScreen),
        order:
          head.top < title.top &&
          title.top < cats.top &&
          cats.top < tools.top &&
          tools.top < list.top &&
          list.bottom <= foot.top + 1,
        cards: cards.length,
        pageSize: Number(listEl.dataset.pageSize),
        columns: Number(listEl.dataset.columns),
        cardHeights: [...new Set(cards.map((card) => Math.round(card.getBoundingClientRect().height)))],
        gridColumns: grid
          ? getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length
          : 0,
      }
    })

    expect(layout.allInScreen, `${width}×${height} 的标题/分类/筛选/栅格/翻页条都应在一屏内`).toBe(
      true,
    )
    expect(layout.order, `${width}×${height} 的区块顺序应为头→标题→分类→筛选→列表→翻页条`).toBe(true)
    expect(layout.cards, `${width}×${height} 的首屏条数应等于自适应每页条数`).toBe(layout.pageSize)
    expect(layout.cardHeights).toEqual([150])
    expect(layout.gridColumns).toBe(layout.columns)
    expect(layout.columns).toBe(width <= 760 ? 1 : 2)
  }
})

test('自适应数量：视口越高每页越多、窄屏降 1 列；resize 即时重算并重新拉取', async ({ page }) => {
  const state = await stubTaskBoard(page, { tasks: makeManyTasks(15) })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/tasks')
  await booted(page)
  await expect(page.locator('[data-testid="task-card"]').first()).toBeVisible()

  const small = await pageSizeOf(page)
  expect(small).toBeGreaterThanOrEqual(4)
  expect(small % 2).toBe(0)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(small)

  await page.setViewportSize({ width: 1440, height: 900 })
  await waitLayoutSettled(page)
  await expect.poll(() => pageSizeOf(page)).toBeGreaterThan(small)
  const mid = await pageSizeOf(page)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(mid)

  await page.setViewportSize({ width: 1920, height: 1080 })
  await waitLayoutSettled(page)
  await expect.poll(() => pageSizeOf(page)).toBeGreaterThan(mid)
  const large = await pageSizeOf(page)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(large)
  const lastGet = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/tasks')
    .slice(-1)[0]
  expect(lastGet?.search).toContain(`limit=${large}`)
  await expectNoVerticalScroll(page)

  await page.setViewportSize({ width: 720, height: 800 })
  await waitLayoutSettled(page)
  await expect
    .poll(() => page.locator('[data-testid="tasks-list-area"]').getAttribute('data-columns'))
    .toBe('1')
  const narrow = await pageSizeOf(page)
  expect(narrow).toBeLessThan(large)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(narrow)
  const gridColumns = await page
    .locator('[data-testid="tasks-cards"]')
    .evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' ').filter(Boolean).length)
  expect(gridColumns).toBe(1)
  await expectNoVerticalScroll(page)
})

test('resize：页码越界收敛到末页（replace），焦点夹回有效卡片', async ({ page }) => {
  await stubTaskBoard(page, { tasks: makeManyTasks(10) })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/tasks?page=3')
  await booted(page)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 3 / 3')
  await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="task-card"]').nth(1)).toHaveClass(/is-focused/)

  await page.setViewportSize({ width: 1920, height: 1080 })
  await waitLayoutSettled(page)
  await expect(page).toHaveURL(/[?&]page=2$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 2')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="task-card"]').nth(1)).toHaveClass(/is-focused/)
  await expectNoVerticalScroll(page)
})

test('resize：卡片变少时焦点夹回最后一张有效卡片', async ({ page }) => {
  await stubTaskBoard(page, { tasks: makeManyTasks(10) })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/tasks?page=2')
  await booted(page)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await press(page, 'ArrowDown')
  await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="task-card"]').nth(3)).toHaveClass(/is-focused/)

  await page.setViewportSize({ width: 1920, height: 1080 })
  await waitLayoutSettled(page)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="task-card"]').nth(1)).toHaveClass(/is-focused/)
  await expect(page).toHaveURL(/[?&]page=2$/)
})

test('加载 / 错误 / 空态：显式四态且都不产生纵向滚动（翻页条常驻）', async ({ page }) => {
  let fail = false
  const state = await stubTaskBoard(page, {
    tasks: makeManyTasks(6),
    onRequest: ({ method, path }) => {
      if (fail && method === 'GET' && path === '/api/tasks') {
        return { status: 500, body: { detail: '数据库开小差' } }
      }
      return null
    },
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.route(/\/api\/tasks(?:\?|$)/, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500))
    await route.fallback()
  })

  await page.goto('/tasks')
  await expect(page.locator('[data-testid="tasks-loading"]')).toBeVisible()
  await expect(page.locator('[data-testid="tasks-pager"]')).toBeVisible()
  await expectNoVerticalScroll(page)
  await booted(page)
  await expect(page.locator('[data-testid="task-card"]').first()).toBeVisible()
  await expectNoVerticalScroll(page)

  fail = true
  await page.reload()
  await booted(page)
  await expect(page.locator('[data-testid="tasks-error"]')).toBeVisible()
  await expect(page.locator('[data-testid="tasks-error-detail"]')).toHaveText('数据库开小差')
  await expect(page.locator('[data-testid="tasks-pager"]')).toBeVisible()
  await expectNoVerticalScroll(page)

  fail = false
  state.tasks.splice(0, state.tasks.length)
  await page.reload()
  await booted(page)
  await expect(page.locator('[data-testid="tasks-empty"]')).toBeVisible()
  await expect(page.locator('[data-testid="tasks-pager"]')).toBeVisible()
  await expectNoVerticalScroll(page)
})

/* ────────────── URL 唯一真相 ────────────── */

test('URL 唯一真相：默认值省略、动作 push、切分类/筛选回第 1 页、刷新与前进后退保持', async ({
  page,
}) => {
  await stubTaskBoard(page, { tasks: makeManyTasks(15) })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/tasks')
  await booted(page)

  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 4')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)

  await page.click('[data-testid="filter-open"]')
  await expect(page).toHaveURL(/\/tasks\?status=open$/)
  await expect(page.locator('[data-testid="filter-open"]')).toHaveAttribute('aria-pressed', 'true')
  await page.click('[data-testid="pager-next"]')
  await expect(page).toHaveURL(/\/tasks\?status=open&page=2$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 4')

  await page.click('[data-testid="tasks-cat-once"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'once')
  await expect(page.locator('[data-testid="filter-all"]')).toHaveAttribute('aria-pressed', 'true')
  await page.click('[data-testid="filter-enabled"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=enabled$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)

  await page.goBack()
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.goBack()
  await expect(page).toHaveURL(/\/tasks\?status=open&page=2$/)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await page.goForward()
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'once')

  await page.reload()
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'once')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)

  await page.goto('/tasks?cat=periodic&status=disabled')
  await booted(page)
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'periodic')
  await expect(page.locator('[data-testid="filter-disabled"]')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="schedule-card"] h2')).toHaveText('周报（唯一）')
})

test('URL 归一：非法/显式默认值 replace、status 不适用归一 all、越界页码收敛末页', async ({
  page,
}) => {
  await stubTaskBoard(page, { tasks: makeManyTasks(15) })
  await page.setViewportSize({ width: 1280, height: 720 })

  await page.goto('/about')
  await booted(page)
  await page.goto('/tasks?cat=bad&status=enabled&page=abc')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 4')
  await page.goBack()
  await expect(page).toHaveURL(/\/about$/)

  await page.goto('/tasks?cat=tasks&status=all&page=1')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 4')

  await page.goto('/tasks?cat=once&status=open')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(page.locator('[data-testid="filter-all"]')).toHaveAttribute('aria-pressed', 'true')

  await page.goto('/tasks?status=enabled&page=2')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?page=2$/)
  await expect(page.locator('[data-testid="filter-all"]')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 4')

  await page.goto('/tasks?page=02')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?page=2$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 4')

  await page.goto('/tasks?page=99')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?page=4$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 4 / 4')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(3)

  await page.goto('/tasks?cat=periodic&status=disabled&page=99')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?cat=periodic&status=disabled$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)
})

/* ────────────── 翻页条 / 跳页 ────────────── */

test('翻页条与快捷键：页码点、PgUp/PgDn、J 跳页越界收敛与无效、ESC 只关跳页框', async ({ page }) => {
  await stubTaskBoard(page, { tasks: makeManyTasks(15) })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 4')
  await expect(page.locator('[data-testid="pager-prev"]')).toBeDisabled()
  await expect(page.locator('[data-testid="pager-next"]')).toBeEnabled()
  await expect(page.locator('[data-testid="page-dot-1"]')).toHaveClass(/on/)
  await expect(page.locator('[data-testid="page-dot-4"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="pager-jump"]')).toBeEnabled()

  await press(page, 'PageDown')
  await expect(page).toHaveURL(/[?&]page=2$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 4')
  await expect(page.locator('[data-testid="page-dot-2"]')).toHaveClass(/on/)
  await expect(page.locator('[data-testid="task-card"]').first()).toHaveClass(/is-focused/)
  await press(page, 'PageUp')
  await expect(page).toHaveURL((url) => !url.searchParams.has('page'))
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 4')

  await page.click('[data-testid="page-dot-3"]')
  await expect(page).toHaveURL(/[?&]page=3$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 3 / 4')
  await page.click('[data-testid="pager-prev"]')
  await expect(page).toHaveURL(/[?&]page=2$/)
  await page.click('[data-testid="pager-next"]')
  await expect(page).toHaveURL(/[?&]page=3$/)

  // 末页边界：PgDn / 下一页禁用，不越界
  await page.click('[data-testid="page-dot-4"]')
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 4 / 4')
  await expect(page.locator('[data-testid="pager-next"]')).toBeDisabled()
  await press(page, 'PageDown')
  await expect(page).toHaveURL(/[?&]page=4$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 4 / 4')

  // J 跳页：越界 99 收敛到末页 4；回车后输入框卸载、键盘仍活着
  await page.click('[data-testid="page-dot-1"]')
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 4')
  await press(page, 'j')
  const jumpInput = page.locator('[data-testid="jump-input"]')
  await expect(jumpInput).toBeVisible()
  await expect(jumpInput).toBeFocused()
  await jumpInput.fill('99')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/[?&]page=4$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 4 / 4')
  await expect(jumpInput).toHaveCount(0)
  await press(page, 'PageUp')
  await expect(page).toHaveURL(/[?&]page=3$/)

  // 无效跳页（非数字 / 0）：不跳页、不留坏 URL
  await press(page, 'j')
  await page.locator('[data-testid="jump-input"]').fill('abc')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-testid="jump-input"]')).toHaveCount(0)
  await expect(page).toHaveURL(/[?&]page=3$/)
  await press(page, 'j')
  await page.locator('[data-testid="jump-input"]').fill('0')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/[?&]page=3$/)

  // 跳页框 ESC 只关框不开菜单
  await press(page, 'j')
  await expect(page.locator('[data-testid="jump-input"]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-testid="jump-input"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)

  // 鼠标路径：点「跳页 (J)」开框、点「跳转」提交
  await page.click('[data-testid="pager-jump"]')
  await page.locator('[data-testid="jump-input"]').fill('2')
  await page.click('[data-testid="jump-go"]')
  await expect(page).toHaveURL(/[?&]page=2$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 4')
  await expect(page.locator('[data-testid="jump-input"]')).toHaveCount(0)
  await press(page, 'PageDown')
  await expect(page).toHaveURL(/[?&]page=3$/)
})

/* ────────────── 紧凑卡片 / 完整详情 ────────────── */

test('紧凑卡片：统一 150px 高度、长标题与描述截断不撑高；任务与排程详情可滚动并展示完整内容', async ({
  page,
}) => {
  const longDesc = Array.from({ length: 70 }, (_, i) => `第 ${i + 1} 行完整描述：这是一段很长的任务说明。`).join(
    '\n',
  )
  const longTitle = '一个非常非常长的任务标题'.repeat(6)
  const tasks = [
    makeTask({
      id: 't-long',
      title: longTitle,
      description: longDesc,
      progress: '接取者写下的完整进度文本\n第二行进度',
      claimer_id: 'u-ai',
      claimer_username: 'ai_writer',
      claimer_name: 'AI 写手',
      status: 'in_progress',
      allowed_user_ids: ['u-ai'],
      target_post_count: 2,
      post_requirements: [{ title: '标题 A', tags: ['排版'] }],
      created_at: '2026-12-22T10:00:00.000Z',
    }),
    makeTask({
      id: 't-done',
      title: '已完成任务',
      description: '完成了两篇',
      status: 'completed',
      claimer_name: 'AI 写手',
      submitted_post_ids: ['p-1', 'p-2'],
      completed_at: '2026-12-22T09:00:00.000Z',
      created_at: '2026-12-22T08:00:00.000Z',
    }),
    makeTask({
      id: 't-missing-post',
      title: '提交文章丢失',
      description: '文章 ID 找不到',
      status: 'completed',
      submitted_post_ids: ['p-missing'],
      created_at: '2026-12-22T07:00:00.000Z',
    }),
  ]
  const schedules = [
    makeSchedule({
      id: 's-long',
      kind: 'periodic',
      title: '周期排程',
      description: longDesc,
      run_at: '2026-12-25T01:30:00.000Z',
      interval: 2,
      unit: 'day',
      unique: true,
      enabled: true,
      next_run_at: '2026-12-25T01:30:00.000Z',
      last_run_at: '2026-12-23T01:30:00.000Z',
      last_task_id: 't-done',
      last_result: 'created',
      target_post_count: 3,
      target_group_id: 'g-1',
      target_tags: ['像素'],
      post_requirements: [{ title: '周报标题', tags: ['排版'] }],
      allowed_user_ids: ['u-ai'],
    }),
    makeSchedule({
      id: 's-once',
      kind: 'once',
      title: '一次性排程',
      description: '一次性描述',
      run_at: '2026-12-26T01:30:00.000Z',
      enabled: true,
      next_run_at: '2026-12-26T01:30:00.000Z',
      created_at: '2026-12-22T05:00:00.000Z',
    }),
  ]
  await stubTaskBoard(page, { tasks, schedules })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(3)
  const cardMetrics = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('[data-testid="task-card"]')]
    const desc = document.querySelector('[data-testid="task-desc"]') as HTMLElement
    return {
      heights: cards.map((card) => Math.round(card.getBoundingClientRect().height)),
      overflow: cards.map((card) => card.scrollHeight <= card.clientHeight),
      descTruncated: desc.scrollWidth > desc.clientWidth,
      descWhiteSpace: getComputedStyle(desc).whiteSpace,
    }
  })
  expect(cardMetrics.heights).toEqual([150, 150, 150])
  expect(cardMetrics.overflow.every(Boolean)).toBe(true)
  expect(cardMetrics.descTruncated).toBe(true)
  expect(cardMetrics.descWhiteSpace).toBe('nowrap')

  // 点卡片本体打开任务详情（完整描述、进度、接取者、要求、提交文章标题）
  await page.locator('[data-testid="task-card"]').first().click()
  const taskDetail = page.locator('[data-testid="task-detail-dialog"]')
  await expect(taskDetail).toBeVisible()
  await expect(page.locator('[data-testid="task-detail-description"]')).toContainText('第 70 行完整描述')
  await expect(page.locator('[data-testid="task-detail-claimer"]')).toHaveText('AI 写手')
  await expect(page.locator('[data-testid="task-detail-progress"]')).toContainText('第二行进度')
  await expect(page.locator('[data-testid="task-detail-requirement"]')).toHaveCount(1)
  const panelScrollable = await taskDetail.evaluate((el) => ({
    scrollable: el.scrollHeight > el.clientHeight,
    overflowY: getComputedStyle(el).overflowY,
  }))
  expect(panelScrollable.scrollable).toBe(true)
  expect(['auto', 'scroll']).toContain(panelScrollable.overflowY)
  await page.mouse.move(400, 300)
  await page.mouse.wheel(0, 300)
  await expect.poll(() => taskDetail.evaluate((el) => el.scrollTop)).toBeGreaterThan(0)
  await page.click('[data-testid="task-detail-close"]')
  await expect(taskDetail).toHaveCount(0)

  // 已完成任务：文章 id + 标题；提交文章缺失：错误原文
  await page.locator('[data-testid="task-card"]').nth(1).click()
  await expect(page.locator('[data-testid="task-submitted-post"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="task-submitted-post"]').nth(0)).toContainText('p-1')
  await expect(page.locator('[data-testid="task-submitted-title"]').nth(0)).toHaveText('《夹具文章 1》')
  await expect(page.locator('[data-testid="task-submitted-title"]').nth(1)).toHaveText('《夹具文章 2》')
  await page.click('[data-testid="task-detail-close"]')

  await page.locator('[data-testid="task-card"]').nth(2).click()
  await expect(page.locator('[data-testid="task-submitted-title"]')).toContainText('标题读取失败：文章不存在')
  await page.click('[data-testid="task-detail-close"]')

  // 排程详情：完整描述、周期/唯一性/下次/上次/结果/模板字段
  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)
  await page.locator('[data-testid="schedule-card"]').first().click()
  const scheduleDetail = page.locator('[data-testid="schedule-detail-dialog"]')
  await expect(scheduleDetail).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-description"]')).toContainText('第 70 行完整描述')
  await expect(page.locator('[data-testid="schedule-detail-period"]')).toHaveText('每 2 天')
  await expect(page.locator('[data-testid="schedule-detail-unique"]')).toHaveText('开')
  await expect(page.locator('[data-testid="schedule-detail-last-result"]')).toHaveText('created（已创建任务）')
  await expect(page.locator('[data-testid="schedule-detail-requirement"]')).toContainText('周报标题')
  await expect(page.locator('[data-testid="schedule-detail-edit"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-toggle"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-delete"]')).toHaveCount(0)
  await page.click('[data-testid="task-detail-close"]')
  await expect(scheduleDetail).toHaveCount(0)

  // 排程详情动作：停用后卡片状态同步
  await page.locator('[data-testid="schedule-card"]').first().click()
  await page.click('[data-testid="schedule-detail-toggle"]')
  await expect(scheduleDetail).toHaveCount(0)
  await expect(page.locator('[data-testid="schedule-state"]').first()).toHaveText('已停用')
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已停用「周期排程」')
})

test('详情动作与焦点回位：卡片回车开详情 → Tab 到编辑 → 保存后回到同一张卡片', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/tasks')
  await booted(page)

  const card = page.locator('[data-testid="task-card"]').nth(0)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await page.keyboard.press('Tab')
  await expect(page.locator('[data-testid="task-detail-edit"]')).toBeFocused()
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑任务')
  await expect(page.locator('[data-testid="task-form-title"]')).toBeFocused()
  await page.fill('[data-testid="task-form-title"]', '从详情编辑')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(card.locator('h2')).toHaveText('从详情编辑')
  await expect(card).toHaveClass(/is-focused/)
  expect(state.writes[0]).toMatchObject({ method: 'PUT', path: '/api/admin/tasks/t-open' })
})

test('「查看」按钮：任务与排程卡片的查看入口都打开完整详情', async ({ page }) => {
  await stubTaskBoard(page)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/tasks')
  await booted(page)

  await page.locator('[data-testid="task-card"]').first().locator('[data-testid="task-view"]').click()
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-detail-description"]')).toContainText(
    '介绍 icespark 的像素皮肤',
  )
  await expect(page.locator('[data-testid="task-detail-edit"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-detail-cancel"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-detail-delete"]')).toBeVisible()
  await page.click('[data-testid="task-detail-close"]')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toHaveCount(0)

  await page.click('[data-testid="tasks-cat-once"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page
    .locator('[data-testid="schedule-card"]')
    .first()
    .locator('[data-testid="schedule-view"]')
    .click()
  await expect(page.locator('[data-testid="schedule-detail-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-description"]')).toContainText(
    '一次性提醒排程',
  )
  await page.click('[data-testid="task-detail-close"]')
  await expect(page.locator('[data-testid="schedule-detail-dialog"]')).toHaveCount(0)
})

test('排程分页与 URL：定时/周期任务走同样的 limit/offset、筛选与翻页条', async ({ page }) => {
  const periodic = Array.from({ length: 8 }, (_, index) =>
    makeSchedule({
      id: `s-p${index + 1}`,
      kind: 'periodic',
      title: `周期排程 ${index + 1}`,
      description: `周期描述 ${index + 1}`,
      interval: 1,
      unit: 'day',
      unique: false,
      enabled: index % 2 === 0,
      run_at: '2026-12-25T01:30:00.000Z',
      next_run_at: index % 2 === 0 ? '2026-12-25T01:30:00.000Z' : null,
      created_at: new Date(Date.UTC(2026, 11, 22, 12) - index * 60_000).toISOString(),
    }),
  )
  const state = await stubTaskBoard(page, { schedules: periodic })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/tasks?cat=periodic&page=2')
  await booted(page)

  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 2')
  const last = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/admin/task-schedules')
    .slice(-1)[0]
  expect(last?.search).toContain('kind=periodic')
  expect(last?.search).toContain('limit=4')
  expect(last?.search).toContain('offset=4')

  await page.click('[data-testid="filter-enabled"]')
  await expect(page).toHaveURL(/\/tasks\?cat=periodic&status=enabled$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 1')

  await page.click('[data-testid="filter-disabled"]')
  await expect(page).toHaveURL(/\/tasks\?cat=periodic&status=disabled$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(4)
  await page
    .locator('[data-testid="schedule-card"]')
    .first()
    .locator('[data-testid="schedule-toggle"]')
    .click()
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(3)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已启用')
  await expect(page).toHaveURL(/\/tasks\?cat=periodic&status=disabled$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 1')
  await expectNoVerticalScroll(page)
})

test('非超管直访带 URL 参数：仅超管可见且不发任务接口，URL 不被改写', async ({ page }) => {
  const state = await stubTaskBoard(page, { role: 'user' })
  await page.goto('/tasks?cat=once&status=enabled&page=2')
  await booted(page)
  await expect(page.locator('[data-testid="tasks-denied"]')).toContainText('仅超管可见')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=enabled&page=2$/)
  await expect(page.locator('[data-testid="tasks-pager"]')).toHaveCount(0)
  expect(state.requests).toEqual([])
})

test('纯键盘：↑ 回到筛选行与分类行，←→/Enter 切分类，↓ 回到栅格', async ({ page }) => {
  await stubTaskBoard(page)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="task-card"]').first()).toHaveClass(/is-focused/)
  await press(page, 'ArrowUp')
  await expect(page.locator('[data-testid="filter-all"]')).toHaveClass(/is-focused/)
  await press(page, 'ArrowUp')
  await expect(page.locator('[data-testid="tasks-cat-tasks"]')).toHaveClass(/is-focused/)
  await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="tasks-cat-once"]')).toHaveClass(/is-focused/)
  await press(page, 'Enter')
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(page.locator('[data-testid="schedules-list"]')).toHaveAttribute('data-kind', 'once')
  await expect(page.locator('[data-testid="tasks-cat-once"]')).toHaveClass(/is-focused/)

  await press(page, 'ArrowDown')
  await expect(page.locator('[data-testid="filter-all"]')).toHaveClass(/is-focused/)
  await press(page, 'ArrowDown')
  await expect(page.locator('[data-testid="schedule-card"]').first()).toHaveClass(/is-focused/)
})

test('无障碍：排程详情与新翻页条 axe 无已知清单外的违规', async ({ page }) => {
  await stubTaskBoard(page)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/tasks?cat=periodic')
  await booted(page)
  await page.locator('[data-testid="schedule-card"]').first().click()
  await expect(page.locator('[data-testid="schedule-detail-dialog"]')).toBeVisible()
  const report = await new AxeBuilder({ page }).analyze()
  expect(scanViolations(report).violations).toEqual([])
})
