import AxeBuilder from '@axe-core/playwright'
import { expect, test } from './test'

import { scanViolations } from './a11y-known'
import { booted, press } from './helpers'
import { isoFromNow, localInputAfter, makeSchedule, stubTaskBoard } from './task-board-fixtures'

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
})

function futureInput(minutes = 240): string {
  return localInputAfter(minutes)
}

function onceSchedules(): Record<string, unknown>[] {
  const now = new Date()
  return [
    makeSchedule({
      id: 's-on',
      kind: 'once',
      title: '启用中的定时',
      description: '尚未触发',
      run_at: isoFromNow(120, now),
      enabled: true,
      next_run_at: isoFromNow(120, now),
      last_run_at: null,
      last_task_id: null,
      last_result: null,
      created_at: '2026-12-23T04:00:00.000Z',
    }),
    makeSchedule({
      id: 's-pub',
      kind: 'once',
      title: '已发布的定时',
      description: '已经触发过',
      run_at: isoFromNow(-48 * 60, now),
      enabled: false,
      next_run_at: null,
      last_run_at: isoFromNow(-30 * 60, now),
      last_task_id: 't-done',
      last_result: 'created',
      created_at: '2026-12-23T03:00:00.000Z',
    }),
    makeSchedule({
      id: 's-off',
      kind: 'once',
      title: '已停用的定时',
      description: '从未触发且停用',
      run_at: isoFromNow(180, now),
      enabled: false,
      next_run_at: null,
      last_run_at: null,
      last_task_id: null,
      last_result: null,
      created_at: '2026-12-23T02:00:00.000Z',
    }),
  ]
}

function publishedOnceSchedules(): Record<string, unknown>[] {
  const titles = ['opt-once-01', 'opt-once-06', 'opt-once-11', 'opt-once-16', 'opt-once-21']
  const now = new Date()
  return titles.map((title, index) =>
    makeSchedule({
      id: `s-${title}`,
      kind: 'once',
      title,
      description: `${title} 已发布历史`,
      run_at: isoFromNow(-48 * 60 - index * 60, now),
      enabled: false,
      next_run_at: null,
      last_run_at: isoFromNow(-30 * 60 - index * 60, now),
      last_task_id: 't-done',
      last_result: 'created',
      created_at: new Date(Date.UTC(2026, 11, 23, 10, 0, 0) - index * 60_000).toISOString(),
    }),
  )
}

function manyTags(names: string[]): Record<string, unknown>[] {
  return names.map((name, index) => ({
    id: `t-${index + 1}`,
    name,
    description: null,
    color: null,
    post_count: 0,
    created_at: '2026-12-20T00:00:00Z',
  }))
}

test('新增分组：任务发布/编辑、定时新建/编辑、周期新建/编辑六类表单都可就地创建并自动选中', async ({
  page,
}) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  // 1) 发布任务
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '分组任务')
  await page.fill('[data-testid="task-form-description"]', '发布时新建分组')
  await page.click('[data-testid="task-group-new"]')
  await expect(page.locator('[data-testid="task-group-name"]')).toBeFocused()
  await page.fill('[data-testid="task-group-name"]', '表单分组1')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="group-create-row"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-group-new"]')).toBeFocused()
  const g1 = state.groups.find((group) => (group as { name?: string }).name === '表单分组1') as {
    id: string
  }
  expect(g1?.id).toBeTruthy()
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(g1.id)
  await expect(page.locator('[data-testid="task-form-group"] option')).toContainText([
    '表单分组1',
  ])
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const taskPost = state.writes.filter(
    (item) => item.method === 'POST' && item.path === '/api/admin/tasks',
  )
  expect(taskPost.slice(-1)[0]?.body).toMatchObject({
    title: '分组任务',
    target_group_id: g1.id,
  })
  await expect(page.locator('[data-testid="task-card"]').first()).toContainText('分组：表单分组1')

  // 2) 编辑任务
  await page.locator('[data-testid="task-card"]').first().locator('[data-testid="task-edit"]').click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑任务')
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '表单分组2')
  await page.click('[data-testid="task-group-create"]')
  await expect(page.locator('[data-testid="group-create-row"]')).toHaveCount(0)
  const g2 = state.groups.find((group) => (group as { name?: string }).name === '表单分组2') as {
    id: string
  }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(g2.id)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const taskPut = state.writes
    .filter((item) => item.method === 'PUT' && item.path.startsWith('/api/admin/tasks/'))
    .slice(-1)[0]
  expect(taskPut?.body).toMatchObject({ target_group_id: g2.id })

  // 3) 新建定时任务
  await page.click('[data-testid="tasks-cat-once"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '分组定时')
  await page.fill('[data-testid="task-form-description"]', '新建定时新建分组')
  await page.fill('[data-testid="schedule-run-at"]', futureInput())
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '表单分组3')
  await press(page, 'Enter')
  const g3 = state.groups.find((group) => (group as { name?: string }).name === '表单分组3') as {
    id: string
  }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(g3.id)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const oncePost = state.writes
    .filter(
      (item) => item.method === 'POST' && item.path === '/api/admin/task-schedules',
    )
    .slice(-1)[0]
  expect(oncePost?.body).toMatchObject({
    kind: 'once',
    title: '分组定时',
    target_group_id: g3.id,
  })

  // 4) 编辑定时任务
  await page
    .locator('[data-testid="schedule-card"]')
    .first()
    .locator('[data-testid="schedule-edit"]')
    .click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑定时任务')
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '表单分组4')
  await page.click('[data-testid="task-group-create"]')
  const g4 = state.groups.find((group) => (group as { name?: string }).name === '表单分组4') as {
    id: string
  }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(g4.id)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const oncePut = state.writes
    .filter((item) => item.method === 'PUT' && item.path.startsWith('/api/admin/task-schedules/'))
    .slice(-1)[0]
  expect(oncePut?.body).toMatchObject({ kind: 'once', target_group_id: g4.id })

  // 5) 新建周期任务
  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '分组周期')
  await page.fill('[data-testid="task-form-description"]', '新建周期新建分组')
  await page.fill('[data-testid="schedule-run-at"]', futureInput())
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '表单分组5')
  await press(page, 'Enter')
  const g5 = state.groups.find((group) => (group as { name?: string }).name === '表单分组5') as {
    id: string
  }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(g5.id)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const periodicPost = state.writes
    .filter(
      (item) => item.method === 'POST' && item.path === '/api/admin/task-schedules',
    )
    .slice(-1)[0]
  expect(periodicPost?.body).toMatchObject({
    kind: 'periodic',
    title: '分组周期',
    target_group_id: g5.id,
  })

  // 6) 编辑周期任务
  await page
    .locator('[data-testid="schedule-card"]')
    .first()
    .locator('[data-testid="schedule-edit"]')
    .click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑周期任务')
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '表单分组6')
  await page.click('[data-testid="task-group-create"]')
  const g6 = state.groups.find((group) => (group as { name?: string }).name === '表单分组6') as {
    id: string
  }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(g6.id)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const periodicPut = state.writes
    .filter((item) => item.method === 'PUT' && item.path.startsWith('/api/admin/task-schedules/'))
    .slice(-1)[0]
  expect(periodicPut?.body).toMatchObject({ kind: 'periodic', target_group_id: g6.id })

  const groupPosts = state.optionRequests.filter(
    (item) => item.method === 'POST' && item.path === '/api/groups/',
  )
  expect(groupPosts).toHaveLength(6)
})

test('新增分组边界：空名不提交、重名显示后端 detail 原文且不清空，取消回位', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '   ')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="group-create-row"]')).toBeVisible()
  expect(
    state.optionRequests.filter((item) => item.method === 'POST' && item.path === '/api/groups/'),
  ).toHaveLength(0)

  await page.fill('[data-testid="task-group-name"]', '技术')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="group-create-error"]')).toContainText('分组名已存在')
  await expect(page.locator('[data-testid="group-create-row"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-group-name"]')).toHaveValue('技术')
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue('')
  expect(
    state.optionRequests.filter((item) => item.method === 'POST' && item.path === '/api/groups/'),
  ).toHaveLength(1)

  await page.click('[data-testid="task-group-cancel"]')
  await expect(page.locator('[data-testid="group-create-row"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-group-new"]')).toBeFocused()
  await expect(page.locator('[data-testid="group-create-error"]')).toHaveCount(0)
})

test('选项为空态时仍可就地新建分组/标签：恢复为可选并自动选中', async ({ page }) => {
  const state = await stubTaskBoard(page, { groups: [], tags: [] })
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '空态新建')
  await page.fill('[data-testid="task-form-description"]', '无分组无标签时创建')
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '空态分组')
  await press(page, 'Enter')
  const group = state.groups.find((item) => (item as { name?: string }).name === '空态分组') as {
    id: string
  }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(group.id)
  await expect(
    page.locator('[data-testid="task-form-group"] option', { hasText: '空态分组' }),
  ).toHaveCount(1)
  await expect(page.locator('[data-testid="groups-retry"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="tags-empty"]')).toBeVisible()
  await page.fill('[data-testid="task-tag-input"]', '空态标签')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="空态标签"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')
  await expect(page.locator('[data-testid="tags-empty"]')).toHaveCount(0)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const taskPost = state.writes.find(
    (item) => item.method === 'POST' && item.path === '/api/admin/tasks',
  )
  expect(taskPost?.body).toMatchObject({
    title: '空态新建',
    target_group_id: group.id,
    target_tags: ['空态标签'],
  })
})

test('公共标签选择器：建议点击/移除、Enter 与「加」新建、同名零 POST、错误原文保留输入、单篇要求候选同步', async ({
  page,
}) => {
  const failName = '隐藏撞名标签'
  const state = await stubTaskBoard(page, {
    onRequest: ({ method, path, body }) => {
      if (
        method === 'POST' &&
        path === '/api/tags/' &&
        typeof body?.name === 'string' &&
        body.name === failName
      ) {
        return { status: 400, body: { detail: '标签名已存在' } }
      }
      return null
    },
  })
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '标签任务')
  await page.fill('[data-testid="task-form-description"]', '新增标签交互')
  const publicField = page.locator('[data-testid="task-form-tags"]')
  await expect(publicField.locator('.tag-suggest-note')).toHaveText('从已有标签选')
  await expect(page.locator('[data-testid^="task-tag-suggest-"]')).toHaveCount(3)

  await page.click('[data-testid="task-tag-suggest-像素"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-suggest-像素"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')

  await page.click('[data-testid="task-tag-remove-像素"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-tag-suggest-像素"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()

  await page.fill('[data-testid="task-tag-input"]', '新标签甲')
  await expect(page.locator('[data-testid="task-tag-new-hint"]')).toContainText(
    '按 Enter 新建「新标签甲」',
  )
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="新标签甲"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()

  await page.fill('[data-testid="task-tag-input"]', '新标签乙')
  await page.click('[data-testid="task-tag-add"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="新标签乙"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()
  const tagPostsBefore = state.optionRequests.filter(
    (item) => item.method === 'POST' && item.path === '/api/tags/',
  )
  expect(tagPostsBefore).toHaveLength(2)
  expect(
    state.writes
      .filter((item) => item.method === 'POST' && item.path === '/api/tags/')
      .map((item) => item.body?.name),
  ).toEqual(['新标签甲', '新标签乙'])

  await page.fill('[data-testid="task-tag-input"]', '排')
  await expect(publicField.locator('.tag-suggest-note')).toHaveText('匹配到')
  await expect(page.locator('[data-testid="task-tag-suggest-排版"]')).toHaveCount(1)
  await expect(page.locator('[data-testid^="task-tag-suggest-"]')).toHaveCount(1)
  await page.click('[data-testid="task-tag-suggest-排版"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="排版"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')

  await page.fill('[data-testid="task-tag-input"]', '像素')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()
  expect(
    state.optionRequests.filter((item) => item.method === 'POST' && item.path === '/api/tags/'),
  ).toHaveLength(2)

  await page.fill('[data-testid="task-tag-input"]', '   ')
  await press(page, 'Enter')
  expect(
    state.optionRequests.filter((item) => item.method === 'POST' && item.path === '/api/tags/'),
  ).toHaveLength(2)
  await page.fill('[data-testid="task-tag-input"]', '')

  await page.fill('[data-testid="task-tag-input"]', failName)
  await press(page, 'Enter')
  const createError = page.locator('[data-testid="tag-create-error"]')
  await expect(createError).toContainText('标签名已存在')
  await expect(createError).toHaveAttribute('role', 'alert')
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue(failName)
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="隐藏撞名标签"]')).toHaveCount(
    0,
  )
  await page.fill('[data-testid="task-tag-input"]', '恢复标签')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="恢复标签"]')).toHaveCount(1)
  await expect(createError).toHaveCount(0)
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()

  await page.fill('[data-testid="task-count"]', '2')
  await page.click('[data-testid="task-req-add"]')
  const req = page.locator('[data-testid="task-req-item"]').first()
  await expect(req.locator('[data-testid^="task-req-tag-suggest-0-"]')).toHaveCount(5)
  await req.locator('[data-testid="task-req-tag-input-0"]').fill('新标签甲')
  await expect(
    req.locator('[data-testid="task-req-tag-suggest-0-新标签甲"]'),
  ).toHaveCount(1)
  await req.locator('[data-testid="task-req-tag-suggest-0-新标签甲"]').click()
  await expect(
    req.locator('[data-testid="task-req-tag-chip"][data-tag="新标签甲"]'),
  ).toHaveCount(1)
  await req.locator('[data-testid="task-req-tag-input-0"]').fill('恢复')
  await expect(
    req.locator('[data-testid="task-req-tag-suggest-0-恢复标签"]'),
  ).toHaveCount(1)
  await req.locator('[data-testid="task-req-tag-input-0"]').fill('')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const taskPost = state.writes
    .filter((item) => item.method === 'POST' && item.path === '/api/admin/tasks')
    .slice(-1)[0]
  expect(taskPost?.body?.target_tags).toEqual([
    '新标签甲',
    '新标签乙',
    '排版',
    '像素',
    '恢复标签',
  ])
  expect(taskPost?.body?.post_requirements).toEqual([
    { title: null, tags: ['新标签甲'] },
  ])
})

test('新增分组/标签纯键盘：Enter 建分组、回位、Tab 到标签输入、Enter 建标签并提交', async ({
  page,
}) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="task-card"]').first()).toHaveClass(/is-focused/)
  await press(page, 'ArrowUp')
  await expect(page.locator('[data-testid="filter-all"]')).toHaveClass(/is-focused/)
  for (let i = 0; i < 5; i += 1) await press(page, 'ArrowRight')
  await expect(page.locator('[data-testid="tasks-new"]')).toHaveClass(/is-focused/)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-form-title"]')).toBeFocused()
  await page.keyboard.type('键盘表单')
  await press(page, 'Tab')
  await expect(page.locator('[data-testid="task-form-description"]')).toBeFocused()
  await page.keyboard.type('键盘新建分组与标签')

  let reachedGroupNew = false
  for (let i = 0; i < 24; i += 1) {
    await press(page, 'Tab')
    if (
      await page
        .locator('[data-testid="task-group-new"]')
        .evaluate((el) => el === document.activeElement)
    ) {
      reachedGroupNew = true
      break
    }
  }
  expect(reachedGroupNew).toBe(true)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-group-name"]')).toBeFocused()
  await page.keyboard.type('键盘分组')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="group-create-row"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-group-new"]')).toBeFocused()
  const createdGroup = state.groups.find(
    (group) => (group as { name?: string }).name === '键盘分组',
  ) as { id: string }
  await expect(page.locator('[data-testid="task-form-group"]')).toHaveValue(createdGroup.id)

  await press(page, 'Tab')
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()
  await page.keyboard.type('键盘标签')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="键盘标签"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeFocused()
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveValue('')

  let reachedSubmit = false
  for (let i = 0; i < 30; i += 1) {
    await press(page, 'Tab')
    if (
      await page
        .locator('[data-testid="task-form-submit"]')
        .evaluate((el) => el === document.activeElement)
    ) {
      reachedSubmit = true
      break
    }
  }
  expect(reachedSubmit).toBe(true)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="tasks-new"]')).toHaveClass(/is-focused/)
  const taskPost = state.writes
    .filter((item) => item.method === 'POST' && item.path === '/api/admin/tasks')
    .slice(-1)[0]
  expect(taskPost?.body).toMatchObject({
    title: '键盘表单',
    target_group_id: createdGroup.id,
    target_tags: ['键盘标签'],
  })
})

test('公共标签选择器：空输入建议 8、输入过滤最多 5 且忽略大小写、键盘高亮选择、移除与新建', async ({
  page,
}) => {
  const tags = manyTags([
    'Alpha',
    'beta',
    'Gamma',
    'delta',
    'Epsilon',
    'Zeta',
    'Eta',
    'Theta',
    'Iota',
    'Kappa',
  ])
  const state = await stubTaskBoard(page, { tags })
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  const publicField = page.locator('[data-testid="task-form-tags"]')
  const suggestions = page.locator('[data-testid^="task-tag-suggest-"]')
  const input = page.locator('[data-testid="task-tag-input"]')

  await expect(suggestions).toHaveCount(8)
  await expect(publicField.locator('.tag-suggest-note')).toHaveText('从已有标签选')
  await expect(suggestions).toHaveText([
    'Alpha',
    'beta',
    'Gamma',
    'delta',
    'Epsilon',
    'Zeta',
    'Eta',
    'Theta',
  ])
  await expect(input).toHaveAttribute('placeholder', '加标签…')
  const inputWidth = await input.evaluate((el) => el.getBoundingClientRect().width)
  expect(inputWidth).toBeGreaterThanOrEqual(110)
  expect(inputWidth).toBeLessThanOrEqual(140)

  await input.fill('a')
  await expect(publicField.locator('.tag-suggest-note')).toHaveText('匹配到')
  await expect(suggestions).toHaveCount(5)
  await expect(page.locator('[data-testid="task-tag-suggest-Alpha"]')).toHaveCount(1)

  await page.click('[data-testid="task-tag-suggest-Alpha"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="Alpha"]')).toContainText(
    'Alpha',
  )
  await page.click('[data-testid="task-tag-remove-Alpha"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="Alpha"]')).toHaveCount(0)
  await expect(input).toBeFocused()

  await input.fill('IOTA')
  await expect(page.locator('[data-testid="task-tag-suggest-Iota"]')).toHaveCount(1)
  await press(page, 'ArrowDown')
  await expect(page.locator('[data-testid="task-tag-suggest-Iota"]')).toHaveClass(/\bon\b/)
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="Iota"]')).toHaveCount(1)
  await expect(input).toHaveValue('')
  await expect(input).toBeFocused()

  await input.fill('不存在XYZ')
  await expect(suggestions).toHaveCount(0)
  await expect(page.locator('[data-testid="task-tag-new-hint"]')).toContainText(
    '按 Enter 新建「不存在XYZ」',
  )
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="不存在XYZ"]')).toHaveCount(1)
  await expect(input).toHaveValue('')
  await expect(input).toBeFocused()
  const created = state.writes.filter(
    (item) => item.method === 'POST' && item.path === '/api/tags/',
  )
  expect(created).toHaveLength(1)
  expect(created[0]?.body?.name).toBe('不存在XYZ')

  await input.fill('Gamma')
  await page.click('[data-testid="task-tag-add"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="Gamma"]')).toHaveCount(1)
  await expect(input).toHaveValue('')
  expect(
    state.writes.filter((item) => item.method === 'POST' && item.path === '/api/tags/'),
  ).toHaveLength(1)
})

test('公共标签创建中：禁用「加」并显示处理中，成功后清空输入并回位焦点', async ({ page }) => {
  await stubTaskBoard(page)
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/tags/', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.fallback()
      return
    }
    await gate
    await route.fallback()
  })
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '创建中状态')
  await page.fill('[data-testid="task-form-description"]', '验证创建中按钮状态')
  const input = page.locator('[data-testid="task-tag-input"]')
  const add = page.locator('[data-testid="task-tag-add"]')
  await input.fill('慢标签')
  await press(page, 'Enter')
  await expect(add).toBeDisabled()
  await expect(add).toHaveText('添加中…')
  await expect(input).toHaveValue('慢标签')
  release()
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="慢标签"]')).toHaveCount(1)
  await expect(add).toBeEnabled()
  await expect(add).toHaveText('加')
  await expect(input).toHaveValue('')
  await expect(input).toBeFocused()
})

test('公共标签加载失败：保留错误原文与重试，选择器仍可用，重试后建议恢复', async ({ page }) => {
  await stubTaskBoard(page)
  let fail = true
  await page.route('**/api/tags/', async (route) => {
    if (route.request().method() === 'GET' && fail) {
      fail = false
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ detail: '标签读取夹具失败' }),
      })
      return
    }
    await route.fallback()
  })
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="tags-error"]')).toContainText('标签读取夹具失败')
  await expect(page.locator('[data-testid="tags-retry"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-tag-input"]')).toBeVisible()
  await expect(page.locator('[data-testid="task-tag-input"]')).toHaveAttribute(
    'placeholder',
    '加标签…',
  )
  await page.click('[data-testid="tags-retry"]')
  await expect(page.locator('[data-testid="tags-error"]')).toHaveCount(0)
  await expect(page.locator('[data-testid^="task-tag-suggest-"]')).toHaveCount(3)
})

test('单篇要求标签选择器：空输入建议 5、筛选/新建/错误原文与公共候选实时同步', async ({
  page,
}) => {
  const failName = '要求撞名'
  const state = await stubTaskBoard(page, {
    tags: manyTags(['标签1', '标签2', '标签3', '标签4', '标签5', '标签6', '标签7', '标签8']),
    onRequest: ({ method, path, body }) =>
      method === 'POST' &&
      path === '/api/tags/' &&
      body?.name === failName
        ? { status: 400, body: { detail: '标签名已存在' } }
        : null,
  })
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '要求标签任务')
  await page.fill('[data-testid="task-form-description"]', '单篇要求标签交互')
  await page.fill('[data-testid="task-count"]', '2')
  await page.click('[data-testid="task-req-add"]')
  const req = page.locator('[data-testid="task-req-item"]').first()
  const reqSuggestions = req.locator('[data-testid^="task-req-tag-suggest-0-"]')
  await expect(reqSuggestions).toHaveCount(5)
  await expect(req.locator('.tag-suggest-note')).toHaveText('从已有标签选')

  await req.locator('[data-testid="task-req-tag-input-0"]').fill('标签')
  await expect(req.locator('.tag-suggest-note')).toHaveText('匹配到')
  await expect(reqSuggestions).toHaveCount(5)
  await req.locator('[data-testid="task-req-tag-suggest-0-标签1"]').click()
  await expect(req.locator('[data-testid="task-req-tag-chip"][data-tag="标签1"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-chip"]')).toHaveCount(0)
  await req.locator('[data-testid="task-req-tag-remove-0-标签1"]').click()
  await expect(req.locator('[data-testid="task-req-tag-chip"]')).toHaveCount(0)
  await expect(req.locator('[data-testid="task-req-tag-input-0"]')).toBeFocused()

  await req.locator('[data-testid="task-req-tag-input-0"]').fill('要求新标签')
  await press(page, 'Enter')
  await expect(
    req.locator('[data-testid="task-req-tag-chip"][data-tag="要求新标签"]'),
  ).toHaveCount(1)
  await expect(req.locator('[data-testid="task-req-tag-input-0"]')).toHaveValue('')
  await expect(req.locator('[data-testid="task-req-tag-input-0"]')).toBeFocused()
  expect(
    state.writes
      .filter((item) => item.method === 'POST' && item.path === '/api/tags/')
      .map((item) => item.body?.name),
  ).toEqual(['要求新标签'])

  await page.fill('[data-testid="task-tag-input"]', '要求')
  await expect(page.locator('[data-testid="task-tag-suggest-要求新标签"]')).toHaveCount(1)
  await page.click('[data-testid="task-tag-suggest-要求新标签"]')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="要求新标签"]')).toHaveCount(1)

  await page.click('[data-testid="task-req-add"]')
  const req2 = page.locator('[data-testid="task-req-item"]').nth(1)
  await req2.locator('[data-testid="task-req-tag-input-1"]').fill('要求')
  await expect(
    req2.locator('[data-testid="task-req-tag-suggest-1-要求新标签"]'),
  ).toHaveCount(1)
  await req2.locator('[data-testid="task-req-tag-input-1"]').fill(failName)
  await press(page, 'Enter')
  const reqError = req2.locator('[data-testid="task-req-tag-error-1"]')
  await expect(reqError).toContainText('标签名已存在')
  await expect(reqError).toHaveAttribute('role', 'alert')
  await expect(req2.locator('[data-testid="task-req-tag-input-1"]')).toHaveValue(failName)
  await expect(
    req2.locator('[data-testid="task-req-tag-chip"][data-tag="要求撞名"]'),
  ).toHaveCount(0)
  await req2.locator('[data-testid="task-req-tag-input-1"]').fill('')
  await expect(reqError).toHaveCount(0)

  await req2.locator('[data-testid="task-req-remove"]').click()
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const taskPost = state.writes
    .filter((item) => item.method === 'POST' && item.path === '/api/admin/tasks')
    .slice(-1)[0]
  expect(taskPost?.body).toMatchObject({
    target_tags: ['要求新标签'],
    post_requirements: [{ title: null, tags: ['要求新标签'] }],
  })
})

test('分组新建芯片样式：chip is-add、紧凑创建行与 select 齐高、按钮为 chip、ESC 两段式', async ({
  page,
}) => {
  await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')

  const groupNew = page.locator('[data-testid="task-group-new"]')
  await expect(groupNew).toHaveClass(/chip/)
  await expect(groupNew).toHaveClass(/is-add/)
  await expect(groupNew).not.toHaveClass(/\bbtn\b/)
  await expect(groupNew).toHaveCSS('border-top-color', 'rgb(111, 188, 224)')
  await expect(groupNew).toHaveCSS('color', 'rgb(27, 90, 125)')
  await expect(groupNew).toHaveCSS('background-color', 'rgb(255, 255, 255)')

  await groupNew.click()
  const row = page.locator('[data-testid="group-create-row"]')
  await expect(row).toBeVisible()
  const input = page.locator('[data-testid="task-group-name"]')
  await expect(input).toBeFocused()
  const heights = await page.evaluate(() => {
    const inputEl = document.querySelector('[data-testid="task-group-name"]') as HTMLElement
    const selectEl = document.querySelector('[data-testid="task-form-group"]') as HTMLElement
    return { input: inputEl.getBoundingClientRect().height, select: selectEl.getBoundingClientRect().height }
  })
  expect(Math.abs(heights.input - heights.select)).toBeLessThanOrEqual(1)
  for (const testid of ['task-group-create', 'task-group-cancel']) {
    const button = page.locator(`[data-testid="${testid}"]`)
    await expect(button).toHaveClass(/chip/)
    await expect(button).not.toHaveClass(/\bbtn\b/)
    await expect(button).not.toHaveClass(/primary|ghost/)
  }

  await press(page, 'Escape')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await expect(input).not.toBeFocused()
  await press(page, 'Escape')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="pause"]')).toHaveCount(0)
})

test('编辑排程时新增标签：保留原有勾选并追加到单篇要求候选与提交 payload', async ({ page }) => {
  const schedule = makeSchedule({
    id: 's-tag-edit',
    kind: 'periodic',
    title: '带标签排程',
    description: '编辑标签',
    run_at: isoFromNow(180),
    interval: 1,
    unit: 'day',
    unique: false,
    enabled: true,
    target_tags: ['像素'],
    post_requirements: [{ title: '', tags: ['像素'] }],
  })
  const state = await stubTaskBoard(page, { schedules: [schedule] })
  await page.goto('/tasks?cat=periodic')
  await booted(page)
  await page.locator('[data-testid="schedule-edit"]').click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑周期任务')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  await page.fill('[data-testid="task-tag-input"]', '编辑新标签')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="编辑新标签"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  const req = page.locator('[data-testid="task-req-item"]').first()
  await expect(req.locator('[data-testid="task-req-tag-chip"][data-tag="像素"]')).toHaveCount(1)
  await req.locator('[data-testid="task-req-tag-input-0"]').fill('编辑')
  await expect(
    req.locator('[data-testid="task-req-tag-suggest-0-编辑新标签"]'),
  ).toHaveCount(1)
  await req.locator('[data-testid="task-req-tag-suggest-0-编辑新标签"]').click()
  await expect(
    req.locator('[data-testid="task-req-tag-chip"][data-tag="编辑新标签"]'),
  ).toHaveCount(1)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const put = state.writes
    .filter((item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-tag-edit')
    .slice(-1)[0]
  expect(put?.body).toMatchObject({
    kind: 'periodic',
    target_tags: ['像素', '编辑新标签'],
    post_requirements: [{ title: null, tags: ['像素', '编辑新标签'] }],
  })
})

test('新增分组/标签同步资源缓存：写作页重新读取分组与标签并看到新项', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/write')
  await booted(page)
  await page.click('[data-testid="write-open-meta"]')
  await expect
    .poll(
      () =>
        state.optionRequests.filter(
          (item) => item.method === 'GET' && item.path === '/api/groups/',
        ).length,
    )
    .toBeGreaterThan(0)
  await expect
    .poll(
      () =>
        state.optionRequests.filter(
          (item) => item.method === 'GET' && item.path === '/api/tags/',
        ).length,
    )
    .toBeGreaterThan(0)
  const groupGetsBefore = state.optionRequests.filter(
    (item) => item.method === 'GET' && item.path === '/api/groups/',
  ).length
  const tagGetsBefore = state.optionRequests.filter(
    (item) => item.method === 'GET' && item.path === '/api/tags/',
  ).length

  await page.goto('/tasks')
  await booted(page)
  await page.click('[data-testid="tasks-new"]')
  await page.click('[data-testid="task-group-new"]')
  await page.fill('[data-testid="task-group-name"]', '缓存分组')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="group-create-row"]')).toHaveCount(0)
  await expect(
    page.locator('[data-testid="task-form-group"] option', { hasText: '缓存分组' }),
  ).toHaveCount(1)
  await page.fill('[data-testid="task-tag-input"]', '缓存标签')
  await press(page, 'Enter')
  await expect(page.locator('[data-testid="task-tag-chip"][data-tag="缓存标签"]')).toHaveCount(1)
  await page.click('[data-testid="task-form-cancel"]')

  await page.goto('/write')
  await booted(page)
  await expect
    .poll(
      () =>
        state.optionRequests.filter(
          (item) => item.method === 'GET' && item.path === '/api/groups/',
        ).length,
    )
    .toBeGreaterThan(groupGetsBefore)
  await page.click('[data-testid="write-open-meta"]')
  await expect
    .poll(
      () =>
        state.optionRequests.filter(
          (item) => item.method === 'GET' && item.path === '/api/tags/',
        ).length,
    )
    .toBeGreaterThan(tagGetsBefore)
  await expect(page.locator('[data-testid="write-group-select"]')).toContainText('缓存分组')
  await expect(page.locator('[data-testid="write-tag-suggest-缓存标签"]')).toBeVisible()
})

test('定时任务三态：单徽标、筛选标签、请求 status、URL 归一、动作与详情一致', async ({ page }) => {
  const now = new Date()
  const periodic = [
    makeSchedule({
      id: 's-per-on',
      kind: 'periodic',
      title: '周期启用',
      run_at: isoFromNow(120, now),
      interval: 1,
      unit: 'day',
      unique: false,
      enabled: true,
      next_run_at: isoFromNow(120, now),
      last_run_at: null,
      last_task_id: null,
      last_result: null,
      created_at: '2026-12-23T03:00:00.000Z',
    }),
    makeSchedule({
      id: 's-per-off',
      kind: 'periodic',
      title: '周期停用',
      run_at: isoFromNow(180, now),
      interval: 1,
      unit: 'day',
      unique: false,
      enabled: false,
      next_run_at: null,
      last_run_at: null,
      last_task_id: null,
      last_result: null,
      created_at: '2026-12-23T02:00:00.000Z',
    }),
  ]
  const state = await stubTaskBoard(page, { schedules: [...onceSchedules(), ...periodic] })
  await page.goto('/tasks?cat=once')
  await booted(page)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(3)
  const states = page.locator('[data-testid="schedule-state"]')
  await expect(states).toHaveText(['启用中', '已发布', '已停用'])
  await expect(states.nth(0)).toHaveAttribute('data-state', 'enabled')
  await expect(states.nth(1)).toHaveAttribute('data-state', 'published')
  await expect(states.nth(2)).toHaveAttribute('data-state', 'disabled')
  await expect(page.locator('[data-testid="schedule-triggered"]')).toHaveCount(0)

  const cards = page.locator('[data-testid="schedule-card"]')
  const enabledCard = cards.nth(0)
  const publishedCard = cards.nth(1)
  const disabledCard = cards.nth(2)
  await expect(enabledCard.locator('[data-testid="schedule-view"]')).toHaveCount(1)
  await expect(enabledCard.locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  await expect(enabledCard.locator('[data-testid="schedule-toggle"]')).toHaveText('停用')
  await expect(enabledCard.locator('[data-testid="schedule-delete"]')).toHaveCount(1)
  await expect(publishedCard.locator('[data-testid="schedule-view"]')).toHaveCount(1)
  await expect(publishedCard.locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  await expect(publishedCard.locator('[data-testid="schedule-toggle"]')).toHaveCount(0)
  await expect(publishedCard.locator('[data-testid="schedule-delete"]')).toHaveCount(0)
  await expect(disabledCard.locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  await expect(disabledCard.locator('[data-testid="schedule-toggle"]')).toHaveText('启用')
  await expect(disabledCard.locator('[data-testid="schedule-delete"]')).toHaveCount(1)

  const filters = page.locator('.filter-row button')
  await expect(filters).toHaveText(['全部', '启用中', '已发布', '已停用'])
  await expect(page.locator('[data-testid="filter-published"]')).toHaveCount(1)

  await page.click('[data-testid="filter-published"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=published$/)
  await expect(cards).toHaveCount(1)
  await expect(cards.first()).toContainText('已发布的定时')
  await expect(cards.first().locator('[data-testid="schedule-state"]')).toHaveText('已发布')
  await expect(cards.first().locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  const publishedGet = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/admin/task-schedules')
    .slice(-1)[0]
  expect(publishedGet?.search).toContain('kind=once')
  expect(publishedGet?.search).toContain('status=published')
  expect(publishedGet?.search).not.toContain('enabled=')

  await page.click('[data-testid="filter-enabled"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=enabled$/)
  await expect(cards).toHaveCount(1)
  await expect(cards.first()).toContainText('启用中的定时')
  const enabledGet = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/admin/task-schedules')
    .slice(-1)[0]
  expect(enabledGet?.search).toContain('status=enabled')

  await page.click('[data-testid="filter-disabled"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=disabled$/)
  await expect(cards).toHaveCount(1)
  await expect(cards.first()).toContainText('已停用的定时')
  const disabledGet = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/admin/task-schedules')
    .slice(-1)[0]
  expect(disabledGet?.search).toContain('status=disabled')

  await page.click('[data-testid="filter-all"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  await expect(cards).toHaveCount(3)
  const allGet = state.requests
    .filter((item) => item.method === 'GET' && item.path === '/api/admin/task-schedules')
    .slice(-1)[0]
  expect(allGet?.search).toContain('kind=once')
  expect(allGet?.search).not.toContain('status=')
  expect(allGet?.search).not.toContain('enabled=')

  await cards.nth(1).click()
  await expect(page.locator('[data-testid="schedule-detail-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-state"]')).toHaveText('已发布')
  await expect(page.locator('[data-testid="schedule-detail-edit"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-toggle"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="schedule-detail-delete"]')).toHaveCount(0)
  await page.click('[data-testid="task-detail-close"]')

  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page).toHaveURL(/\/tasks\?cat=periodic$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await expect(page.locator('[data-testid="filter-published"]')).toHaveCount(0)
  const periodicFilters = page.locator('.filter-row button')
  await expect(periodicFilters).toHaveText(['全部', '启用中', '已停用'])
  const periodicStates = page.locator('[data-testid="schedule-state"]')
  await expect(periodicStates).toHaveText(['启用中', '已停用'])

  await page.goto('/tasks?cat=periodic&status=published')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks\?cat=periodic$/)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.goto('/tasks?cat=tasks&status=published')
  await booted(page)
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(5)
})

test('已发布 once 编辑：强制启用提示、旧时间/空时间拦截、保存即再次发布并保留历史', async ({
  page,
}) => {
  const now = new Date()
  const oldRunAt = '2026-12-20T01:30:00.000Z'
  const schedules = [
    makeSchedule({
      id: 's-pub-a',
      kind: 'once',
      title: '已发布A',
      description: '历史 A',
      run_at: oldRunAt,
      enabled: false,
      next_run_at: null,
      last_run_at: isoFromNow(-60, now),
      last_task_id: 't-done',
      last_result: 'created',
      created_at: '2026-12-23T05:00:00.000Z',
    }),
    makeSchedule({
      id: 's-pub-b',
      kind: 'once',
      title: '已发布B',
      description: '历史 B',
      run_at: '2026-12-21T01:30:00.000Z',
      enabled: false,
      next_run_at: null,
      last_run_at: isoFromNow(-90, now),
      last_task_id: 't-done',
      last_result: 'skipped_unique',
      created_at: '2026-12-23T04:00:00.000Z',
    }),
  ]
  const state = await stubTaskBoard(page, { schedules })
  await page.goto('/tasks?cat=once&status=published')
  await booted(page)
  const cards = page.locator('[data-testid="schedule-card"]')
  await expect(cards).toHaveCount(2)

  await cards.first().locator('[data-testid="schedule-edit"]').click()
  await expect(page.locator('[data-testid="task-form-dialog"] h2')).toHaveText('编辑定时任务')
  await expect(page.locator('[data-testid="schedule-republish-hint"]')).toHaveText(
    '已发布：保存后按新触发时间再次发布',
  )
  const enabledBox = page.locator('[data-testid="schedule-enabled"]')
  await expect(enabledBox).toBeChecked()
  await expect(enabledBox).toBeDisabled()
  const prefilled = await page.locator('[data-testid="schedule-run-at"]').inputValue()
  expect(Date.parse(prefilled)).toBeLessThan(Date.now())

  const putWritesBefore = state.writes.filter((item) => item.method === 'PUT').length
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '触发时间必须晚于当前时间',
  )
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  expect(state.writes.filter((item) => item.method === 'PUT')).toHaveLength(putWritesBefore)

  await page.fill('[data-testid="schedule-run-at"]', '')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '触发时间必填（精确到分钟）',
  )
  expect(state.writes.filter((item) => item.method === 'PUT')).toHaveLength(putWritesBefore)

  const newRun = futureInput(300)
  await page.fill('[data-testid="schedule-run-at"]', newRun)
  await page.fill('[data-testid="task-form-title"]', '已发布A-改')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const republishWrite = state.writes
    .filter((item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-pub-a')
    .slice(-1)[0]
  expect(republishWrite?.body).toMatchObject({
    kind: 'once',
    enabled: true,
    title: '已发布A-改',
    run_at: new Date(newRun).toISOString(),
    interval: null,
    unit: null,
    unique: false,
  })
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=published$/)
  await expect(cards).toHaveCount(1)
  await expect(cards.first()).toContainText('已发布B')
  await expect(cards.first()).toHaveClass(/is-focused/)
  const savedA = state.schedules.find((item) => item.id === 's-pub-a') as Record<string, unknown>
  expect(savedA).toMatchObject({
    title: '已发布A-改',
    enabled: true,
    last_task_id: 't-done',
    last_result: 'created',
    next_run_at: new Date(newRun).toISOString(),
  })
  expect(savedA.last_run_at).toBeTruthy()

  await page.click('[data-testid="filter-all"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  const allCards = page.locator('[data-testid="schedule-card"]')
  await expect(allCards).toHaveCount(2)
  const movedA = allCards.filter({ hasText: '已发布A-改' })
  await expect(movedA.locator('[data-testid="schedule-state"]')).toHaveText('启用中')
  await expect(movedA).toContainText('created')
  await expect(movedA.locator('[data-testid="schedule-view"]')).toHaveCount(1)
  await expect(movedA.locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  await expect(movedA.locator('[data-testid="schedule-toggle"]')).toHaveCount(0)
  await expect(movedA.locator('[data-testid="schedule-delete"]')).toHaveCount(0)
  await movedA.locator('[data-testid="schedule-view"]').click()
  await expect(page.locator('[data-testid="schedule-detail-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-state"]')).toHaveText('启用中')
  await expect(page.locator('[data-testid="schedule-detail-edit"]')).toHaveCount(1)
  await expect(page.locator('[data-testid="schedule-detail-toggle"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="schedule-detail-delete"]')).toHaveCount(0)
  await page.click('[data-testid="task-detail-close"]')

  const pubB = allCards.filter({ hasText: '已发布B' })
  await pubB.locator('[data-testid="schedule-edit"]').click()
  const newRunB = futureInput(360)
  await page.fill('[data-testid="schedule-run-at"]', newRunB)
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(pubB.locator('[data-testid="schedule-state"]')).toHaveText('启用中')
  await expect(pubB.locator('[data-testid="schedule-view"]')).toHaveCount(1)
  await expect(pubB.locator('[data-testid="schedule-edit"]')).toHaveCount(1)
  await expect(pubB.locator('[data-testid="schedule-toggle"]')).toHaveCount(0)
  await expect(pubB.locator('[data-testid="schedule-delete"]')).toHaveCount(0)
  const savedB = state.schedules.find((item) => item.id === 's-pub-b') as Record<string, unknown>
  expect(savedB).toMatchObject({
    enabled: true,
    last_task_id: 't-done',
    last_result: 'skipped_unique',
  })
  await page.click('[data-testid="filter-enabled"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=enabled$/)
  await expect(allCards).toHaveCount(2)
  await expect(page.locator('[data-testid="schedule-toggle"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="schedule-delete"]')).toHaveCount(0)
})

test('已发布筛选再次发布（满页+下一页）：按当前筛选重拉补齐卡片、焦点回位且历史不增', async ({
  page,
}) => {
  const state = await stubTaskBoard(page, { schedules: publishedOnceSchedules() })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/tasks?cat=once&status=published')
  await booted(page)
  const cards = page.locator('[data-testid="schedule-card"]')
  await expect(cards).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 2')
  await expect(page.locator('[data-testid="tasks-range"]')).toContainText('共 1-4 / 5')
  const historyBefore = await page.evaluate(() => window.history.length)
  const getCount = () =>
    state.requests.filter(
      (item) => item.method === 'GET' && item.path === '/api/admin/task-schedules',
    )
  const getsBefore = getCount().length

  await cards.first().locator('[data-testid="schedule-edit"]').click()
  await page.fill('[data-testid="schedule-run-at"]', futureInput(300))
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=published$/)
  await expect(cards).toHaveCount(4)
  await expect(cards.locator('h2')).toHaveText([
    'opt-once-06',
    'opt-once-11',
    'opt-once-16',
    'opt-once-21',
  ])
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 1')
  await expect(page.locator('[data-testid="tasks-range"]')).toContainText('共 1-4 / 4')
  await expect(cards.first()).toHaveClass(/is-focused/)
  expect(await page.evaluate(() => window.history.length)).toBe(historyBefore)
  const getsAfter = getCount()
  expect(getsAfter).toHaveLength(getsBefore + 1)
  const lastGet = getsAfter.slice(-1)[0]
  expect(lastGet?.search).toContain('kind=once')
  expect(lastGet?.search).toContain('status=published')
  expect(lastGet?.search).toContain('limit=4')
  expect(lastGet?.search).toContain('offset=0')
  expect(
    state.writes.filter(
      (item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-opt-once-01',
    ),
  ).toHaveLength(1)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已保存定时任务')
})

test('已发布筛选再次发布（末页单项越界）：replace 收敛第 1 页并只重拉一次', async ({ page }) => {
  const state = await stubTaskBoard(page, { schedules: publishedOnceSchedules() })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/tasks?cat=once&status=published&page=2')
  await booted(page)
  const cards = page.locator('[data-testid="schedule-card"]')
  await expect(cards).toHaveCount(1)
  await expect(cards.locator('h2')).toHaveText(['opt-once-21'])
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 2 / 2')
  await expect(page.locator('[data-testid="tasks-range"]')).toContainText('共 5-5 / 5')
  const historyBefore = await page.evaluate(() => window.history.length)
  const getCount = () =>
    state.requests.filter(
      (item) => item.method === 'GET' && item.path === '/api/admin/task-schedules',
    )
  const getsBefore = getCount().length

  await cards.first().locator('[data-testid="schedule-edit"]').click()
  await page.fill('[data-testid="schedule-run-at"]', futureInput(300))
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=published$/)
  await expect(cards).toHaveCount(4)
  await expect(cards.locator('h2')).toHaveText([
    'opt-once-01',
    'opt-once-06',
    'opt-once-11',
    'opt-once-16',
  ])
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 1')
  await expect(page.locator('[data-testid="tasks-range"]')).toContainText('共 1-4 / 4')
  await expect(cards.first()).toHaveClass(/is-focused/)
  expect(await page.evaluate(() => window.history.length)).toBe(historyBefore)
  const getsAfter = getCount()
  expect(getsAfter).toHaveLength(getsBefore + 1)
  const lastGet = getsAfter.slice(-1)[0]
  expect(lastGet?.search).toContain('kind=once')
  expect(lastGet?.search).toContain('status=published')
  expect(lastGet?.search).toContain('limit=4')
  expect(lastGet?.search).toContain('offset=0')
  expect(state.schedules).toHaveLength(5)
  expect(state.schedules.find((item) => item.id === 's-opt-once-21')).toMatchObject({
    enabled: true,
  })
})

test('筛选页启停移出（满页+下一页）：按当前筛选重拉补齐卡片并保持焦点', async ({ page }) => {
  const now = new Date()
  const periodic = Array.from({ length: 5 }, (_, index) =>
    makeSchedule({
      id: `s-per-${index + 1}`,
      kind: 'periodic',
      title: `周期任务 ${index + 1}`,
      description: `周期描述 ${index + 1}`,
      run_at: isoFromNow(180, now),
      interval: 1,
      unit: 'day',
      unique: false,
      enabled: true,
      next_run_at: isoFromNow(180, now),
      last_run_at: null,
      last_task_id: null,
      last_result: null,
      created_at: new Date(Date.UTC(2026, 11, 23, 10, 0, 0) - index * 60_000).toISOString(),
    }),
  )
  const state = await stubTaskBoard(page, { schedules: periodic })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/tasks?cat=periodic&status=enabled')
  await booted(page)
  const cards = page.locator('[data-testid="schedule-card"]')
  await expect(cards).toHaveCount(4)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 2')
  await expect(page.locator('[data-testid="tasks-range"]')).toContainText('共 1-4 / 5')
  const getCount = () =>
    state.requests.filter(
      (item) => item.method === 'GET' && item.path === '/api/admin/task-schedules',
    )
  const getsBefore = getCount().length

  await cards.first().locator('[data-testid="schedule-toggle"]').click()
  await expect(cards).toHaveCount(4)
  await expect(cards.locator('h2')).toHaveText([
    '周期任务 2',
    '周期任务 3',
    '周期任务 4',
    '周期任务 5',
  ])
  await expect(page).toHaveURL(/\/tasks\?cat=periodic&status=enabled$/)
  await expect(page.locator('[data-testid="tasks-page-info"]')).toHaveText('PAGE 1 / 1')
  await expect(page.locator('[data-testid="tasks-range"]')).toContainText('共 1-4 / 4')
  await expect(cards.first()).toHaveClass(/is-focused/)
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已停用')
  const getsAfter = getCount()
  expect(getsAfter).toHaveLength(getsBefore + 1)
  const lastGet = getsAfter.slice(-1)[0]
  expect(lastGet?.search).toContain('kind=periodic')
  expect(lastGet?.search).toContain('status=enabled')
  expect(lastGet?.search).toContain('limit=4')
  expect(lastGet?.search).toContain('offset=0')
})

test('已发布 once 再次发布的后端错误原文留在表单，不改卡片', async ({ page }) => {
  const state = await stubTaskBoard(page, {
    schedules: onceSchedules(),
    onRequest: ({ method, path }) =>
      method === 'PUT' && path === '/api/admin/task-schedules/s-pub'
        ? { status: 409, body: { detail: '已发布的一次性定时任务不能改为周期任务' } }
        : null,
  })
  await page.goto('/tasks?cat=once&status=published')
  await booted(page)
  const card = page.locator('[data-testid="schedule-card"]').first()
  await card.locator('[data-testid="schedule-edit"]').click()
  await page.fill('[data-testid="schedule-run-at"]', futureInput(300))
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '已发布的一次性定时任务不能改为周期任务',
  )
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await expect(card.locator('[data-testid="schedule-state"]')).toHaveText('已发布')
  const saved = state.schedules.find((item) => item.id === 's-pub') as Record<string, unknown>
  expect(saved.enabled).toBe(false)
})

test('停用 once 的启用：过期前端先拦截；后端 400 显示原文；未来时间可启用并回位', async ({
  page,
}) => {
  const now = new Date()
  const schedules = [
    makeSchedule({
      id: 's-off-past',
      kind: 'once',
      title: '过期的停用',
      description: '触发时间已过',
      run_at: isoFromNow(-120, now),
      enabled: false,
      next_run_at: null,
      last_run_at: null,
      last_task_id: null,
      created_at: '2026-12-23T05:00:00.000Z',
    }),
    makeSchedule({
      id: 's-off-future',
      kind: 'once',
      title: '未来的停用',
      description: '触发时间在未来',
      run_at: isoFromNow(180, now),
      enabled: false,
      next_run_at: null,
      last_run_at: null,
      last_task_id: null,
      created_at: '2026-12-23T04:00:00.000Z',
    }),
  ]
  let failOnce = true
  const state = await stubTaskBoard(page, {
    schedules,
    onRequest: ({ method, path }) => {
      if (failOnce && method === 'PUT' && path === '/api/admin/task-schedules/s-off-future') {
        failOnce = false
        return {
          status: 400,
          body: { detail: '一次性定时任务的 run_at 必须晚于当前时间' },
        }
      }
      return null
    },
  })
  await page.goto('/tasks?cat=once&status=disabled')
  await booted(page)
  const cards = page.locator('[data-testid="schedule-card"]')
  await expect(cards).toHaveCount(2)

  await cards.nth(0).locator('[data-testid="schedule-toggle"]').click()
  await expect(page.locator('[data-testid="tasks-action-error"]')).toContainText('触发时间已过')
  await expect(cards.nth(0).locator('[data-testid="schedule-state"]')).toHaveText('已停用')
  expect(state.writes.filter((item) => item.method === 'PUT')).toHaveLength(0)
  await expect(cards.nth(0)).toHaveClass(/is-focused/)

  await cards.nth(1).locator('[data-testid="schedule-toggle"]').click()
  await expect(page.locator('[data-testid="tasks-action-error"]')).toContainText(
    '一次性定时任务的 run_at 必须晚于当前时间',
  )
  await expect(cards.nth(1).locator('[data-testid="schedule-state"]')).toHaveText('已停用')
  expect(state.writes.filter((item) => item.method === 'PUT')).toHaveLength(1)
  await expect(cards.nth(1)).toHaveClass(/is-focused/)

  await cards.nth(1).locator('[data-testid="schedule-toggle"]').click()
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已启用')
  await expect(page).toHaveURL(/\/tasks\?cat=once&status=disabled$/)
  await expect(cards).toHaveCount(1)
  await expect(cards.first()).toContainText('过期的停用')
  await expect(cards.first()).toHaveClass(/is-focused/)
  const saved = state.schedules.find((item) => item.id === 's-off-future') as Record<
    string,
    unknown
  >
  expect(saved).toMatchObject({ enabled: true, next_run_at: saved.run_at })

  await page.click('[data-testid="tasks-cat-once"]')
  await page.click('[data-testid="filter-all"]')
  await expect(page).toHaveURL(/\/tasks\?cat=once$/)
  const enabledCard = page.locator('[data-testid="schedule-card"]').filter({ hasText: '未来的停用' })
  await expect(enabledCard.locator('[data-testid="schedule-state"]')).toHaveText('启用中')
  await enabledCard.locator('[data-testid="schedule-toggle"]').click()
  await expect(page.locator('[data-testid="tasks-action-note"]')).toContainText('已停用')
  await expect(enabledCard.locator('[data-testid="schedule-state"]')).toHaveText('已停用')
  const savedAgain = state.schedules.find((item) => item.id === 's-off-future') as Record<
    string,
    unknown
  >
  expect(savedAgain).toMatchObject({ enabled: false, next_run_at: null })
})

test('时间校验回归：once 停用编辑也须未来时间；periodic 创建未来、编辑保留过去锚点', async ({
  page,
}) => {
  const now = new Date()
  const schedules = [
    makeSchedule({
      id: 's-off-past-edit',
      kind: 'once',
      title: '停用过去定时',
      description: '编辑旧时间',
      run_at: isoFromNow(-180, now),
      enabled: false,
      next_run_at: null,
      last_run_at: null,
      last_task_id: null,
      created_at: '2026-12-23T03:00:00.000Z',
    }),
    makeSchedule({
      id: 's-per-past',
      kind: 'periodic',
      title: '周期过去锚点',
      description: '周期编辑允许过去',
      run_at: isoFromNow(-240, now),
      interval: 2,
      unit: 'day',
      unique: false,
      enabled: true,
      next_run_at: isoFromNow(240, now),
      last_run_at: isoFromNow(-60, now),
      last_task_id: 't-sched',
      last_result: 'created',
      created_at: '2026-12-23T02:00:00.000Z',
    }),
  ]
  const state = await stubTaskBoard(page, { schedules })

  await page.goto('/tasks?cat=once')
  await booted(page)
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)
  await page.locator('[data-testid="schedule-edit"]').click()
  const prefilled = await page.locator('[data-testid="schedule-run-at"]').inputValue()
  expect(Date.parse(prefilled)).toBeLessThan(Date.now())
  await page.fill('[data-testid="task-form-title"]', '停用过去定时-改')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '触发时间必须晚于当前时间',
  )
  expect(state.writes.filter((item) => item.method === 'PUT')).toHaveLength(0)
  await page.fill('[data-testid="schedule-run-at"]', futureInput(300))
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(
    page.locator('[data-testid="schedule-card"]').first().locator('[data-testid="schedule-state"]'),
  ).toHaveText('已停用')

  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(1)
  await page.locator('[data-testid="schedule-edit"]').click()
  const perInput = await page.locator('[data-testid="schedule-run-at"]').inputValue()
  expect(Date.parse(perInput)).toBeLessThan(Date.now())
  await page.fill('[data-testid="task-form-title"]', '周期过去锚点-改')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const perWrite = state.writes
    .filter((item) => item.method === 'PUT' && item.path === '/api/admin/task-schedules/s-per-past')
    .slice(-1)[0]
  expect(perWrite?.body).toMatchObject({
    kind: 'periodic',
    title: '周期过去锚点-改',
    run_at: new Date(perInput).toISOString(),
    interval: 2,
    unit: 'day',
  })
  await expect(
    page.locator('[data-testid="schedule-card"]').first().locator('[data-testid="schedule-state"]'),
  ).toHaveText('启用中')

  await page.click('[data-testid="tasks-new"]')
  await page.fill('[data-testid="task-form-title"]', '周期过去新建')
  await page.fill('[data-testid="task-form-description"]', '新建不允许过去')
  await page.fill('[data-testid="schedule-run-at"]', localInputAfter(-60))
  const postCount = state.writes.filter((item) => item.method === 'POST').length
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '首次触发时间必须晚于当前时间',
  )
  expect(state.writes.filter((item) => item.method === 'POST')).toHaveLength(postCount)
  await page.click('[data-testid="task-form-cancel"]')
})

test('文章数量 0 回归：任务/定时/周期默认 1、0 可提交、0+单篇要求本地拦截', async ({ page }) => {
  const state = await stubTaskBoard(page)
  await page.goto('/tasks')
  await booted(page)

  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-count"]')).toHaveValue('1')
  await page.fill('[data-testid="task-form-title"]', '数量零任务')
  await page.fill('[data-testid="task-form-description"]', '允许零篇')
  await page.fill('[data-testid="task-count"]', '1')
  await page.click('[data-testid="task-req-add"]')
  await page.fill('[data-testid="task-req-title"]', '标题')
  await page.fill('[data-testid="task-count"]', '0')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '指定文章数量为 0 时，单篇要求必须为空',
  )
  expect(state.writes).toHaveLength(0)
  await page.click('[data-testid="task-req-remove"]')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const taskPost = state.writes.find(
    (item) => item.method === 'POST' && item.path === '/api/admin/tasks',
  )
  expect(taskPost?.body).toMatchObject({ target_post_count: 0, post_requirements: [] })

  await page.click('[data-testid="tasks-cat-once"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-count"]')).toHaveValue('1')
  await page.fill('[data-testid="task-form-title"]', '数量零定时')
  await page.fill('[data-testid="task-form-description"]', '定时零篇')
  await page.fill('[data-testid="schedule-run-at"]', futureInput())
  await page.fill('[data-testid="task-count"]', '0')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const oncePost = state.writes.find(
    (item) => item.method === 'POST' && item.path === '/api/admin/task-schedules',
  )
  expect(oncePost?.body).toMatchObject({ kind: 'once', target_post_count: 0, post_requirements: [] })

  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-count"]')).toHaveValue('1')
  await page.fill('[data-testid="task-form-title"]', '数量零周期')
  await page.fill('[data-testid="task-form-description"]', '周期零篇')
  await page.fill('[data-testid="schedule-run-at"]', futureInput())
  await page.click('[data-testid="task-req-add"]')
  await page.fill('[data-testid="task-req-title"]', '要求')
  await page.fill('[data-testid="task-count"]', '0')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-error"]')).toContainText(
    '指定文章数量为 0 时，单篇要求必须为空',
  )
  await page.click('[data-testid="task-req-remove"]')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  const periodicPost = state.writes
    .filter((item) => item.method === 'POST' && item.path === '/api/admin/task-schedules')
    .slice(-1)[0]
  expect(periodicPost?.body).toMatchObject({
    kind: 'periodic',
    target_post_count: 0,
    post_requirements: [],
  })
})

test('无障碍：新控件与已发布 once 详情 axe 无已知清单外的违规', async ({ page }) => {
  await stubTaskBoard(page, { schedules: onceSchedules() })
  await page.goto('/tasks?cat=once')
  await booted(page)

  await page.click('[data-testid="tasks-new"]')
  await page.click('[data-testid="task-group-new"]')
  await expect(page.locator('[data-testid="group-create-row"]')).toBeVisible()
  const formReport = await new AxeBuilder({ page }).analyze()
  expect(scanViolations(formReport).violations).toEqual([])
  await page.click('[data-testid="task-form-cancel"]')

  await page.locator('[data-testid="schedule-card"]').nth(1).click()
  await expect(page.locator('[data-testid="schedule-detail-dialog"]')).toBeVisible()
  await expect(page.locator('[data-testid="schedule-detail-state"]')).toHaveText('已发布')
  const detailReport = await new AxeBuilder({ page }).analyze()
  expect(scanViolations(detailReport).violations).toEqual([])
})
