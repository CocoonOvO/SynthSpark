import type { Locator } from '@playwright/test'
import { expect, test, type Page } from './test'

import { booted, press } from './helpers'
import { stubTaskBoard } from './task-board-fixtures'

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
})

async function tokenRgb(page: Page, token: string): Promise<string> {
  return page.evaluate((name) => {
    const probe = document.createElement('span')
    probe.style.color = `var(${name})`
    document.body.appendChild(probe)
    const value = getComputedStyle(probe).color
    probe.remove()
    return value
  }, token)
}

async function cursorInfo(loc: Locator): Promise<{ before: string; after: string; content: string }> {
  return loc.evaluate((el) => {
    const before = getComputedStyle(el, '::before')
    const after = getComputedStyle(el, '::after')
    return {
      before: before.backgroundColor,
      after: after.backgroundColor,
      content: before.content,
    }
  })
}

async function expectConfirmIdle(
  loc: Locator,
  paper: string,
  blue300: string,
  blue700: string,
): Promise<void> {
  await expect(loc).toHaveCSS('background-color', paper)
  await expect(loc).toHaveCSS('border-top-color', blue300)
  await expect(loc).toHaveCSS('color', blue700)
}

async function expectConfirmFocused(
  loc: Locator,
  blue200: string,
  blue300: string,
  blue700: string,
  blue500: string,
): Promise<void> {
  await expect(loc).toHaveClass(/is-focused/)
  await expect(loc).toHaveCSS('background-color', blue200)
  await expect(loc).toHaveCSS('border-top-color', blue300)
  await expect(loc).toHaveCSS('color', blue700)
  const cursor = await cursorInfo(loc)
  expect(cursor.content).not.toBe('none')
  expect(cursor.before).toBe(blue500)
  expect(cursor.after).toBe(blue500)
}

test('任务板：否定动作蓝描边、已取消/已停用徽标降噪、错误条与确认键淡蓝边框（聚焦沿用 focusable）', async ({
  page,
}) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)
  const blue300 = await tokenRgb(page, '--blue-300')
  const blue400 = await tokenRgb(page, '--blue-400')
  const blue700 = await tokenRgb(page, '--blue-700')
  const blue200 = await tokenRgb(page, '--blue-200')
  const blue500 = await tokenRgb(page, '--blue-500')
  const ink = await tokenRgb(page, '--ink')
  const inkSoft = await tokenRgb(page, '--ink-soft')
  const paper = await tokenRgb(page, '--paper')

  const openTask = page.locator('[data-task-id="t-open"]')
  await expect(openTask.locator('[data-testid="task-cancel"]')).toHaveCSS(
    'border-top-color',
    blue400,
  )
  await expect(openTask.locator('[data-testid="task-cancel"]')).toHaveCSS('color', blue700)
  await expect(openTask.locator('[data-testid="task-cancel"]')).toHaveCSS(
    'background-color',
    paper,
  )
  await expect(openTask.locator('[data-testid="task-delete"]')).toHaveCSS(
    'border-top-color',
    blue400,
  )
  await expect(openTask.locator('[data-testid="task-delete"]')).toHaveCSS('color', blue700)

  const cancelledBadge = page.locator(
    '[data-task-id="t-cancelled"] [data-testid="task-status"]',
  )
  await expect(cancelledBadge).toHaveClass(/status-cancelled/)
  await expect(cancelledBadge).toHaveCSS('border-top-color', blue300)
  await expect(cancelledBadge).toHaveCSS('background-color', paper)
  await expect(cancelledBadge).toHaveCSS('color', inkSoft)

  await page.click('[data-testid="tasks-cat-periodic"]')
  const offBadge = page.locator(
    '[data-schedule-id="s-per-skip"] [data-testid="schedule-state"]',
  )
  await expect(offBadge).toHaveText('已停用')
  await expect(offBadge).toHaveCSS('border-top-color', blue300)
  await expect(offBadge).toHaveCSS('background-color', paper)
  await expect(offBadge).toHaveCSS('color', inkSoft)
  const schedDelete = page.locator(
    '[data-schedule-id="s-per-skip"] [data-testid="schedule-delete"]',
  )
  await expect(schedDelete).toHaveCSS('border-top-color', blue400)
  await expect(schedDelete).toHaveCSS('color', blue700)

  await page.click('[data-testid="tasks-cat-tasks"]')
  await page.click('[data-testid="tasks-new"]')
  await page.click('[data-testid="task-form-submit"]')
  const formErr = page.locator('[data-testid="task-form-error"]')
  await expect(formErr).toBeVisible()
  await expect(formErr).toHaveCSS('border-left-color', ink)
  await expect(formErr).toHaveCSS('border-left-width', '8px')
  await expect(formErr).toHaveCSS('color', blue700)
  await page.click('[data-testid="task-form-cancel"]')

  await openTask.locator('[data-testid="task-cancel"]').click()
  const cancel = page.locator('[data-testid="task-confirm-cancel"]')
  const ok = page.locator('[data-testid="task-confirm-ok"]')
  await expect(cancel).toHaveCSS('border-top-color', blue400)
  await expect(cancel).toHaveCSS('color', blue700)
  await expect(cancel).toHaveClass(/is-focused/)
  await expect(cancel).toHaveCSS('background-color', blue200)
  await expectConfirmIdle(ok, paper, blue300, blue700)

  await press(page, 'ArrowRight')
  await expectConfirmFocused(ok, blue200, blue300, blue700, blue500)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已取消任务')
  expect(state.writes.some((item) => item.path === '/api/admin/tasks/t-open/cancel')).toBe(true)
})

test('外链管理：内联删除蓝描边、删除确认键淡蓝边框与聚焦、失败错误条降噪', async ({
  page,
}) => {
  await stubTaskBoard(page)
  await page.goto('/admin/links')
  await booted(page)
  const blue300 = await tokenRgb(page, '--blue-300')
  const blue400 = await tokenRgb(page, '--blue-400')
  const blue700 = await tokenRgb(page, '--blue-700')
  const blue200 = await tokenRgb(page, '--blue-200')
  const blue500 = await tokenRgb(page, '--blue-500')
  const ink = await tokenRgb(page, '--ink')
  const paper = await tokenRgb(page, '--paper')

  await expect(page.locator('[data-testid="admin-link-card"]')).toHaveCount(2)
  const del = page.locator('[data-testid="link-del"]').first()
  await expect(del).toHaveCSS('border-top-color', blue400)
  await expect(del).toHaveCSS('color', blue700)

  await del.click()
  const cancel = page.locator('[data-testid="link-del-cancel"]')
  const ok = page.locator('[data-testid="link-del-confirm"]')
  await expect(cancel).toHaveCSS('border-top-color', blue400)
  await expect(cancel).toHaveCSS('color', blue700)
  await expect(cancel).toHaveClass(/is-focused/)
  await expect(cancel).toHaveCSS('background-color', blue200)
  await expectConfirmIdle(ok, paper, blue300, blue700)

  await press(page, 'ArrowRight')
  await expectConfirmFocused(ok, blue200, blue300, blue700, blue500)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="link-del-dialog"]')).toHaveCount(0)
  const err = page.locator('[data-testid="link-action-error"]')
  await expect(err).toBeVisible()
  await expect(err).toHaveCSS('border-left-color', ink)
  await expect(err).toHaveCSS('border-left-width', '8px')
  await expect(err).toHaveCSS('color', blue700)
})

test('站点设置：关于/页脚删除按钮蓝描边、dirty 仍保留 spark、保存失败错误条降噪', async ({
  page,
}) => {
  await stubTaskBoard(page)
  const config = {
    site: {
      name: '视觉站点',
      title: '视觉标题',
      description: '视觉描述',
      defaultTheme: 'icespark',
      logo: '',
    },
    navbar: { logo: '视觉导航', navItems: [{ label: '主页', path: '/' }] },
    footer: { items: [{ text: '页脚一' }, { text: '页脚二' }] },
    home: {
      title: '首页标题',
      desc: '首页描述',
      stats: { creators: '作者', articles: '文章', reads: '浏览' },
      articles: { title: '最新文章', viewAll: '查看全部' },
      groups: { title: '分组' },
      tags: { title: '标签' },
      allCard: { title: '全部文章', hint: '筛选' },
    },
    about: {
      badge: 'ABOUT',
      title: '关于',
      desc: '关于描述',
      facts: [{ key: '站点', value: '视觉' }],
      body: '## 关于正文',
    },
  }
  await page.route('**/api/admin/site-config', async (route) => {
    if (route.request().method() === 'PUT') {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ detail: '保存夹具失败' }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(config),
    })
  })
  await page.goto('/admin/site')
  await booted(page)
  await expect(page.locator('[data-testid="admin-site-ready"]')).toBeVisible()
  const blue400 = await tokenRgb(page, '--blue-400')
  const blue700 = await tokenRgb(page, '--blue-700')
  const ink = await tokenRgb(page, '--ink')
  const spark = await tokenRgb(page, '--spark')
  const paper = await tokenRgb(page, '--paper')

  await page.locator('[data-testid="admin-site-segment"][data-segment="about"]').click()
  const aboutDel = page.locator('[data-testid="about-del"]').first()
  await expect(aboutDel).toBeVisible()
  await expect(aboutDel).toHaveCSS('border-top-color', blue400)
  await expect(aboutDel).toHaveCSS('color', blue700)
  await expect(aboutDel).toHaveCSS('background-color', paper)

  await page.locator('[data-testid="about-add"]').click()
  await expect(
    page.locator(
      '[data-testid="admin-site-segment"][data-segment="about"] .seg-count.is-dirty',
    ),
  ).toHaveCSS('color', spark)

  await page.locator('[data-testid="admin-site-segment"][data-segment="footer"]').click()
  const footerDel = page.locator('[data-testid="footer-item-del"]').first()
  await expect(footerDel).toBeVisible()
  await expect(footerDel).toHaveCSS('border-top-color', blue400)
  await expect(footerDel).toHaveCSS('color', blue700)
  await expect(footerDel).toHaveCSS('background-color', paper)

  await page.click('[data-testid="admin-site-save"]')
  const err = page.locator('[data-testid="admin-site-save-error"]')
  await expect(err).toBeVisible()
  await expect(err).toHaveCSS('border-left-color', ink)
  await expect(err).toHaveCSS('border-left-width', '8px')
  await expect(err).toHaveCSS('color', blue700)
})

test('写作页：删除确认键淡蓝边框与聚焦、取消键普通蓝描边', async ({ page }) => {
  await stubTaskBoard(page)
  await page.goto('/write/fixture-post')
  await booted(page)
  await expect(page.locator('[data-testid="write-title"]')).not.toHaveValue('')
  const blue300 = await tokenRgb(page, '--blue-300')
  const blue400 = await tokenRgb(page, '--blue-400')
  const blue700 = await tokenRgb(page, '--blue-700')
  const blue200 = await tokenRgb(page, '--blue-200')
  const blue500 = await tokenRgb(page, '--blue-500')
  const paper = await tokenRgb(page, '--paper')

  await page.click('[data-testid="write-open-meta"]')
  await page.click('[data-testid="write-act-2"]')
  await expect(page.locator('[data-testid="write-confirm"]')).toBeVisible()
  const cancel = page.locator('[data-testid="write-confirm-cancel"]')
  const ok = page.locator('[data-testid="write-confirm-ok"]')
  await expect(cancel).toHaveCSS('border-top-color', blue400)
  await expect(cancel).toHaveCSS('color', blue700)
  await expect(cancel).toHaveClass(/is-focused/)
  await expect(cancel).toHaveCSS('background-color', blue200)
  await expectConfirmIdle(ok, paper, blue300, blue700)

  await press(page, 'ArrowRight')
  await expectConfirmFocused(ok, blue200, blue300, blue700, blue500)
  await page.click('[data-testid="write-confirm-cancel"]')
  await expect(page.locator('[data-testid="write-confirm"]')).toHaveCount(0)
})

test('写作页：读取分组失败 note.is-bad 与保存失败 save-note.is-bad 均为 blue-700', async ({
  page,
}) => {
  await stubTaskBoard(page)
  await page.route(/\/api\/groups\/$/, async (route) => {
    await route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ detail: '分组读取夹具失败' }),
    })
  })
  await page.route(/\/api\/posts\/$/, async (route) => {
    if (route.request().method() === 'POST') {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ detail: '保存夹具失败' }),
      })
      return
    }
    await route.fallback()
  })
  await page.goto('/write')
  await booted(page)
  const blue700 = await tokenRgb(page, '--blue-700')

  await page.click('[data-testid="write-open-docs"]')
  const note = page.locator('.note.is-bad').filter({ hasText: '分组没读到' })
  await expect(note).toBeVisible()
  await expect(note).toHaveCSS('color', blue700)
  await expect(note).not.toHaveCSS('color', await tokenRgb(page, '--spark'))

  await page.click('[data-testid="write-open-docs"]')
  await page.fill('[data-testid="write-title"]', '错误样式稿')
  await page.fill('[data-testid="write-content"]', '正文')
  await page.click('[data-testid="write-save"]')
  const status = page.locator('[data-testid="write-status"]')
  await expect(status).toHaveClass(/is-bad/)
  await expect(status).toHaveCSS('color', blue700)
  await expect(status).not.toHaveCSS('color', await tokenRgb(page, '--spark'))
})

test('关于页：fact 图标仍保留 spark 强调色', async ({ page }) => {
  await stubTaskBoard(page)
  await page.route('**/api/site-config', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        about: { facts: [{ icon: '◆', key: '站点', value: '视觉测试' }] },
      }),
    }),
  )
  await page.route('**/site.config.json', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }),
  )
  await page.goto('/about')
  await booted(page)
  const spark = await tokenRgb(page, '--spark')
  const icon = page.locator('[data-testid="about-facts"] .fact-icon').first()
  await expect(icon).toBeVisible()
  await expect(icon).toHaveCSS('color', spark)
})
