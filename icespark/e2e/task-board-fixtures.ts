import type { Page } from '@playwright/test'

import { FIXTURE_GROUP, json, stubFixtureApi } from './fixtures'

export interface WriteRecord {
  method: string
  path: string
  body: Record<string, unknown> | null
}

export interface RequestRecord {
  method: string
  path: string
  search: string
}

export interface FailureResponse {
  status: number
  body: unknown
}

export interface TaskBoardState {
  tasks: Record<string, unknown>[]
  schedules: Record<string, unknown>[]
  users: Record<string, unknown>[]
  groups: unknown[]
  tags: unknown[]
  writes: WriteRecord[]
  requests: RequestRecord[]
  optionRequests: RequestRecord[]
  nextId: number
}

export interface TaskBoardOptions {
  role?: 'superuser' | 'user' | 'anonymous'
  /** 是否把用户信息写进 localStorage 缓存；false 时只放令牌，靠 `/api/auth/me` 异步补齐身份 */
  seedUserCache?: boolean
  tasks?: Record<string, unknown>[]
  schedules?: Record<string, unknown>[]
  users?: Record<string, unknown>[]
  groups?: unknown[]
  tags?: unknown[]
  onRequest?: (context: {
    method: string
    path: string
    url: URL
    body: Record<string, unknown> | null
    state: TaskBoardState
  }) => FailureResponse | null | undefined
}

const TASK_BOARD_API =
  /\/api\/(?:admin\/(?:tasks|task-schedules)|tasks)(?:\/|\?|$)/

export function isoFromNow(minutes: number, from = new Date()): string {
  return new Date(from.getTime() + minutes * 60_000).toISOString()
}

export function localInputAfter(minutes: number, from = new Date()): string {
  const date = new Date(from.getTime() + minutes * 60_000)
  date.setSeconds(0, 0)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function makeTask(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 't-x',
    title: '任务',
    description: '任务描述',
    publisher_id: 'u-admin',
    publisher_username: 'e2e_boss',
    publisher_name: '测试超管',
    target_group_id: null,
    target_group_name: null,
    target_tags: [],
    target_post_count: 1,
    post_requirements: [],
    allowed_user_ids: [],
    status: 'open',
    progress: '',
    claimer_id: null,
    claimer_username: null,
    claimer_name: null,
    submitted_post_ids: [],
    schedule_id: null,
    created_at: '2026-12-22T10:00:00.000Z',
    updated_at: '2026-12-22T10:00:00.000Z',
    claimed_at: null,
    completed_at: null,
    cancelled_at: null,
    ...over,
  }
}

export function makeSchedule(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 's-x',
    kind: 'once',
    title: '排程',
    description: '排程描述',
    target_group_id: null,
    target_tags: [],
    target_post_count: 1,
    post_requirements: [],
    allowed_user_ids: [],
    run_at: isoFromNow(60),
    interval: null,
    unit: null,
    unique: false,
    enabled: true,
    next_run_at: null,
    last_run_at: null,
    last_task_id: null,
    last_result: null,
    created_by: 'u-admin',
    created_by_username: 'e2e_boss',
    created_at: '2026-12-22T05:00:00.000Z',
    updated_at: '2026-12-22T05:00:00.000Z',
    ...over,
  }
}

export const DEFAULT_USERS: Record<string, unknown>[] = [
  { id: 'u-ai', username: 'ai_writer', display_name: 'AI 写手' },
  { id: 'u-ai2', username: 'ai_daily', display_name: '日报机器人' },
]

export const DEFAULT_GROUPS: unknown[] = [
  { ...FIXTURE_GROUP, id: 'g-1', name: '技术', sort_order: 1 },
  { ...FIXTURE_GROUP, id: 'g-2', name: '生活', description: '生活分组', sort_order: 2 },
]

export const DEFAULT_TAGS: unknown[] = [
  { id: 't-1', name: '像素', description: '像素相关', color: null, post_count: 5, created_at: '2026-09-01T10:00:00' },
  { id: 't-2', name: '排版', description: null, color: null, post_count: 3, created_at: '2026-09-01T10:00:00' },
  { id: 't-3', name: '日记', description: null, color: null, post_count: 2, created_at: '2026-09-01T10:00:00' },
]

export function defaultTasks(): Record<string, unknown>[] {
  return [
    makeTask({
      id: 't-open',
      title: '写一篇像素文章',
      description: '介绍 icespark 的像素皮肤与键盘交互。',
      target_group_id: 'g-1',
      target_group_name: '技术',
      target_tags: ['像素'],
      target_post_count: 2,
      post_requirements: [{ title: '标题 A', tags: ['排版'] }],
      allowed_user_ids: ['u-ai'],
      created_at: '2026-12-22T10:00:00.000Z',
      updated_at: '2026-12-22T10:00:00.000Z',
    }),
    makeTask({
      id: 't-sched',
      title: '排程生成的任务',
      description: '由定时任务到点生成。',
      schedule_id: 's-once-1',
      created_at: '2026-12-22T09:00:00.000Z',
      updated_at: '2026-12-22T09:00:00.000Z',
    }),
    makeTask({
      id: 't-doing',
      title: '进行中的任务',
      description: '接取者正在完成。',
      status: 'in_progress',
      claimer_id: 'u-ai',
      claimer_username: 'ai_writer',
      claimer_name: 'AI 写手',
      claimed_at: '2026-12-22T08:30:00.000Z',
      progress: '正在整理提纲，已完成第一节',
      created_at: '2026-12-22T08:00:00.000Z',
      updated_at: '2026-12-22T08:40:00.000Z',
    }),
    makeTask({
      id: 't-done',
      title: '已完成的任务',
      description: '完成并提交了两篇文章。',
      status: 'completed',
      claimer_id: 'u-ai',
      claimer_username: 'ai_writer',
      claimer_name: 'AI 写手',
      claimed_at: '2026-12-22T07:10:00.000Z',
      completed_at: '2026-12-22T07:50:00.000Z',
      progress: '已完成全部章节',
      submitted_post_ids: ['p-1', 'p-2'],
      created_at: '2026-12-22T07:00:00.000Z',
      updated_at: '2026-12-22T07:50:00.000Z',
    }),
    makeTask({
      id: 't-cancelled',
      title: '已取消的任务',
      description: '管理员取消了它。',
      status: 'cancelled',
      cancelled_at: '2026-12-22T06:30:00.000Z',
      created_at: '2026-12-22T06:00:00.000Z',
      updated_at: '2026-12-22T06:30:00.000Z',
    }),
  ]
}

export function defaultSchedules(): Record<string, unknown>[] {
  const now = new Date()
  const onceRun = isoFromNow(120, now)
  const perRun = isoFromNow(180, now)
  const perSkipRun = isoFromNow(240, now)
  return [
    makeSchedule({
      id: 's-once-1',
      kind: 'once',
      title: '明早提醒',
      description: '一次性提醒排程',
      run_at: onceRun,
      enabled: true,
      next_run_at: onceRun,
      created_at: '2026-12-22T05:00:00.000Z',
    }),
    makeSchedule({
      id: 's-per',
      kind: 'periodic',
      title: '每日日报',
      description: '每天写一篇日报',
      run_at: perRun,
      interval: 1,
      unit: 'day',
      unique: true,
      enabled: true,
      next_run_at: perRun,
      last_run_at: isoFromNow(-24 * 60, now),
      last_task_id: 't-sched',
      last_result: 'created',
      target_group_id: 'g-1',
      target_tags: ['像素'],
      target_post_count: 2,
      post_requirements: [{ title: '日报', tags: ['排版'] }],
      allowed_user_ids: ['u-ai'],
      created_at: '2026-12-20T04:00:00.000Z',
    }),
    makeSchedule({
      id: 's-once-done',
      kind: 'once',
      title: '已触发的定时',
      description: '到点触发并停用',
      run_at: isoFromNow(-48 * 60, now),
      enabled: false,
      next_run_at: null,
      last_run_at: isoFromNow(-30 * 60, now),
      last_task_id: 't-sched',
      last_result: 'created',
      created_at: '2026-12-20T03:00:00.000Z',
    }),
    makeSchedule({
      id: 's-per-skip',
      kind: 'periodic',
      title: '周报（唯一）',
      description: '每周唯一任务',
      run_at: perSkipRun,
      interval: 1,
      unit: 'week',
      unique: true,
      enabled: false,
      next_run_at: null,
      last_run_at: isoFromNow(-60 * 60, now),
      last_task_id: null,
      last_result: 'skipped_unique',
      created_at: '2026-12-19T04:00:00.000Z',
    }),
  ]
}

function sortByCreatedDesc(list: Record<string, unknown>[]): Record<string, unknown>[] {
  return list.slice().sort((a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')))
}

function numberArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function applyTaskBody(
  target: Record<string, unknown>,
  body: Record<string, unknown>,
  groups: unknown[],
): Record<string, unknown> {
  const groupId = (body.target_group_id ?? null) as string | null
  const group = (groups as Array<{ id?: string; name?: string }>).find((item) => item.id === groupId)
  return {
    ...target,
    title: String(body.title ?? ''),
    description: String(body.description ?? ''),
    target_group_id: groupId,
    target_group_name: group ? (group.name ?? null) : null,
    target_tags: numberArray(body.target_tags),
    target_post_count: body.target_post_count === undefined ? 1 : body.target_post_count,
    post_requirements: numberArray(body.post_requirements),
    allowed_user_ids: numberArray(body.allowed_user_ids),
  }
}

function applyScheduleBody(
  target: Record<string, unknown>,
  body: Record<string, unknown>,
): Record<string, unknown> {
  const enabled = body.enabled === undefined ? true : Boolean(body.enabled)
  return {
    ...target,
    kind: body.kind === 'periodic' ? 'periodic' : 'once',
    title: String(body.title ?? ''),
    description: String(body.description ?? ''),
    target_group_id: (body.target_group_id ?? null) as string | null,
    target_tags: numberArray(body.target_tags),
    target_post_count: body.target_post_count === undefined ? 1 : body.target_post_count,
    post_requirements: numberArray(body.post_requirements),
    allowed_user_ids: numberArray(body.allowed_user_ids),
    run_at: String(body.run_at ?? ''),
    interval: body.interval ?? null,
    unit: body.unit ?? null,
    unique: body.unique === undefined ? false : Boolean(body.unique),
    enabled,
  }
}

function nextRunAfterSave(
  saved: Record<string, unknown>,
  previous: Record<string, unknown> | null,
): string | null {
  if (!saved.enabled) return null
  const runAt = String(saved.run_at ?? '')
  if (saved.kind === 'once') return runAt
  const nowIso = new Date().toISOString()
  if (runAt > nowIso) return runAt
  const previousNext = previous ? (previous.next_run_at as string | null | undefined) : null
  if (previousNext && previousNext > nowIso) return previousNext
  return runAt
}

export async function stubTaskBoard(
  page: Page,
  options: TaskBoardOptions = {},
): Promise<TaskBoardState> {
  const role = options.role ?? 'superuser'
  const state: TaskBoardState = {
    tasks: options.tasks ? options.tasks.slice() : defaultTasks(),
    schedules: options.schedules ? options.schedules.slice() : defaultSchedules(),
    users: options.users ? options.users.slice() : DEFAULT_USERS.slice(),
    groups: options.groups ? options.groups.slice() : DEFAULT_GROUPS.slice(),
    tags: options.tags ? options.tags.slice() : DEFAULT_TAGS.slice(),
    writes: [],
    requests: [],
    optionRequests: [],
    nextId: 1,
  }

  const user =
    role === 'superuser'
      ? {
          id: 'u-admin',
          username: 'e2e_boss',
          email: 'boss@example.com',
          display_name: '测试超管',
          avatar_url: null,
          bio: null,
          user_type: 'user',
          is_active: true,
          is_superuser: true,
          created_at: '2026-09-01T00:00:00Z',
        }
      : {
          id: 'u-user',
          username: 'e2e_user',
          email: 'user@example.com',
          display_name: '测试用户',
          avatar_url: null,
          bio: null,
          user_type: 'user',
          is_active: true,
          is_superuser: false,
          created_at: '2026-09-01T00:00:00Z',
        }

  await page.addInitScript(
    (payload) => {
      localStorage.setItem('synthspark-icespark-sound-prompt', '1')
      if (payload.token) localStorage.setItem('synthspark-token', 'e2e-token')
      if (payload.user) {
        localStorage.setItem('synthspark-icespark-user', JSON.stringify(payload.user))
      }
    },
    {
      token: role !== 'anonymous',
      user: role === 'anonymous' || options.seedUserCache === false ? null : user,
    },
  )

  await stubFixtureApi(page, {
    user: role === 'anonymous' ? undefined : user,
    authMe: role === 'anonymous' ? 'unauth' : 'user',
    groups: state.groups,
    tags: state.tags,
  })

  await page.route(TASK_BOARD_API, async (route) => {
    const request = route.request()
    const method = request.method()
    const url = new URL(request.url())
    const path = url.pathname
    state.requests.push({ method, path, search: url.search })

    let body: Record<string, unknown> | null = null
    const raw = request.postData()
    if (raw && method !== 'GET' && method !== 'DELETE') {
      try {
        body = JSON.parse(raw) as Record<string, unknown>
      } catch {
        body = null
      }
    }
    if (method !== 'GET') state.writes.push({ method, path, body })

    const failure = options.onRequest?.({ method, path, url, body, state })
    if (failure) {
      await json(route, failure.status, failure.body)
      return
    }

    if (path === '/api/tasks' && method === 'GET') {
      const status = url.searchParams.get('status')
      const limitRaw = Number(url.searchParams.get('limit') ?? 20)
      const limit = Number.isFinite(limitRaw) && limitRaw > 0 ? Math.trunc(limitRaw) : 20
      const offsetRaw = Number(url.searchParams.get('offset') ?? 0)
      const offset = Number.isFinite(offsetRaw) && offsetRaw > 0 ? Math.trunc(offsetRaw) : 0
      let list = state.tasks.slice()
      if (status) list = list.filter((task) => task.status === status)
      list = sortByCreatedDesc(list)
      await json(route, 200, { items: list.slice(offset, offset + limit), total: list.length })
      return
    }

    if (path === '/api/admin/tasks/assignable-users' && method === 'GET') {
      await json(route, 200, { items: state.users, total: state.users.length })
      return
    }

    if (path === '/api/admin/tasks' && method === 'POST') {
      const now = new Date().toISOString()
      const id = `t-new-${state.nextId++}`
      const created = applyTaskBody(
        makeTask({
          id,
          status: 'open',
          progress: '',
          publisher_id: String(user.id),
          publisher_username: String(user.username),
          publisher_name: String(user.display_name),
          created_at: now,
          updated_at: now,
        }),
        body ?? {},
        state.groups,
      )
      state.tasks.unshift(created)
      await json(route, 201, created)
      return
    }

    const cancelMatch = /^\/api\/admin\/tasks\/([^/]+)\/cancel$/.exec(path)
    if (cancelMatch && method === 'POST') {
      const id = decodeURIComponent(cancelMatch[1] ?? '')
      const index = state.tasks.findIndex((task) => task.id === id)
      if (index < 0) {
        await json(route, 404, { detail: '任务不存在' })
        return
      }
      const now = new Date().toISOString()
      const updated = {
        ...state.tasks[index],
        status: 'cancelled',
        cancelled_at: now,
        updated_at: now,
      }
      state.tasks[index] = updated
      await json(route, 200, updated)
      return
    }

    const taskMatch = /^\/api\/admin\/tasks\/([^/]+)$/.exec(path)
    if (taskMatch) {
      const id = decodeURIComponent(taskMatch[1] ?? '')
      const index = state.tasks.findIndex((task) => task.id === id)
      if (index < 0) {
        await json(route, 404, { detail: '任务不存在' })
        return
      }
      if (method === 'PUT') {
        const updated = {
          ...applyTaskBody(state.tasks[index]!, body ?? {}, state.groups),
          updated_at: new Date().toISOString(),
        }
        state.tasks[index] = updated
        await json(route, 200, updated)
        return
      }
      if (method === 'DELETE') {
        state.tasks.splice(index, 1)
        await route.fulfill({ status: 204 })
        return
      }
    }

    if (path === '/api/admin/task-schedules' && method === 'GET') {
      const kind = url.searchParams.get('kind')
      const status = url.searchParams.get('status')
      const enabledRaw = url.searchParams.get('enabled')
      const limitRaw = Number(url.searchParams.get('limit') ?? 20)
      const limit = Number.isFinite(limitRaw) && limitRaw > 0 ? Math.trunc(limitRaw) : 20
      const offsetRaw = Number(url.searchParams.get('offset') ?? 0)
      const offset = Number.isFinite(offsetRaw) && offsetRaw > 0 ? Math.trunc(offsetRaw) : 0
      let list = state.schedules.slice()
      if (kind) list = list.filter((schedule) => schedule.kind === kind)
      if (status === 'enabled') list = list.filter((schedule) => schedule.enabled === true)
      else if (status === 'published') {
        list = list.filter(
          (schedule) =>
            schedule.kind === 'once' && !schedule.enabled && schedule.last_run_at != null,
        )
      } else if (status === 'disabled') {
        list = list.filter(
          (schedule) =>
            !schedule.enabled && !(schedule.kind === 'once' && schedule.last_run_at != null),
        )
      }
      if (enabledRaw === 'true' || enabledRaw === 'false') {
        const want = enabledRaw === 'true'
        list = list.filter((schedule) => Boolean(schedule.enabled) === want)
      }
      list = sortByCreatedDesc(list)
      await json(route, 200, { items: list.slice(offset, offset + limit), total: list.length })
      return
    }

    if (path === '/api/admin/task-schedules' && method === 'POST') {
      const now = new Date().toISOString()
      const id = `s-new-${state.nextId++}`
      const created = applyScheduleBody(
        makeSchedule({
          id,
          last_run_at: null,
          last_task_id: null,
          last_result: null,
          created_by: String(user.id),
          created_by_username: String(user.username),
          created_at: now,
          updated_at: now,
        }),
        body ?? {},
      )
      if (created.kind === 'once') {
        const runAtMs = Date.parse(String(created.run_at ?? ''))
        if (!Number.isFinite(runAtMs) || runAtMs <= Date.now()) {
          await json(route, 400, { detail: '一次性定时任务的 run_at 必须晚于当前时间' })
          return
        }
      } else {
        const runAtMs = Date.parse(String(created.run_at ?? ''))
        if (!Number.isFinite(runAtMs) || runAtMs <= Date.now()) {
          await json(route, 400, { detail: 'run_at 必须晚于当前时间' })
          return
        }
      }
      created.next_run_at = nextRunAfterSave(created, null)
      state.schedules.unshift(created)
      await json(route, 201, created)
      return
    }

    const scheduleMatch = /^\/api\/admin\/task-schedules\/([^/]+)$/.exec(path)
    if (scheduleMatch) {
      const id = decodeURIComponent(scheduleMatch[1] ?? '')
      const index = state.schedules.findIndex((schedule) => schedule.id === id)
      if (index < 0) {
        await json(route, 404, { detail: '排程不存在' })
        return
      }
      const previous = state.schedules[index]!
      if (method === 'PUT') {
        const payloadKind = body?.kind === 'periodic' ? 'periodic' : 'once'
        const payloadEnabled = body?.enabled === undefined ? true : Boolean(body.enabled)
        const wasPublishedOnce =
          previous.kind === 'once' &&
          previous.last_run_at !== null &&
          previous.last_run_at !== undefined
        if (wasPublishedOnce) {
          if (payloadKind !== 'once') {
            await json(route, 409, { detail: '已发布的一次性定时任务不能改为周期任务' })
            return
          }
          if (!payloadEnabled) {
            await json(route, 400, {
              detail: '已发布的一次性定时任务保存即再次发布，必须保持启用',
            })
            return
          }
        }
        if (payloadKind === 'once') {
          const runAtMs = Date.parse(String(body?.run_at ?? ''))
          if (!Number.isFinite(runAtMs) || runAtMs <= Date.now()) {
            await json(route, 400, { detail: '一次性定时任务的 run_at 必须晚于当前时间' })
            return
          }
        }
        const updated: Record<string, unknown> = {
          ...applyScheduleBody(previous, body ?? {}),
          updated_at: new Date().toISOString(),
        }
        updated.next_run_at = nextRunAfterSave(updated, previous)
        state.schedules[index] = updated
        await json(route, 200, updated)
        return
      }
      if (method === 'DELETE') {
        if (previous.last_task_id !== null && previous.last_task_id !== undefined) {
          await json(route, 409, { detail: '该排程已生成过任务，请停用而非删除' })
          return
        }
        state.schedules.splice(index, 1)
        await route.fulfill({ status: 204 })
        return
      }
    }

    await json(route, 404, { detail: 'e2e 夹具没有这个任务板接口' })
  })

  await page.route(/\/api\/(?:groups|tags)\/(?:\?|$)/, async (route) => {
    const request = route.request()
    const method = request.method()
    const url = new URL(request.url())
    const path = url.pathname
    if (method === 'GET') {
      state.optionRequests.push({ method, path, search: url.search })
      await route.fallback()
      return
    }
    let body: Record<string, unknown> | null = null
    const raw = request.postData()
    if (raw) {
      try {
        body = JSON.parse(raw) as Record<string, unknown>
      } catch {
        body = null
      }
    }
    state.optionRequests.push({ method, path, search: url.search })
    state.writes.push({ method, path, body })
    const failure = options.onRequest?.({ method, path, url, body, state })
    if (failure) {
      await json(route, failure.status, failure.body)
      return
    }
    const name = typeof body?.name === 'string' ? body.name.trim() : ''
    const now = new Date().toISOString()
    if (path === '/api/groups/' && method === 'POST') {
      if (!name) {
        await json(route, 400, { detail: '分组名不能为空' })
        return
      }
      if (state.groups.some((group) => (group as { name?: string }).name === name)) {
        await json(route, 400, { detail: '分组名已存在' })
        return
      }
      const created = {
        id: `g-new-${state.nextId++}`,
        name,
        description: null,
        icon: null,
        sort_order: state.groups.length + 1,
        post_count: 0,
        created_at: now,
        updated_at: now,
      }
      state.groups.push(created)
      await json(route, 201, created)
      return
    }
    if (path === '/api/tags/' && method === 'POST') {
      if (!name) {
        await json(route, 400, { detail: '标签名不能为空' })
        return
      }
      if (state.tags.some((tag) => (tag as { name?: string }).name === name)) {
        await json(route, 400, { detail: '标签名已存在' })
        return
      }
      const created = {
        id: `t-new-${state.nextId++}`,
        name,
        description: null,
        color: null,
        post_count: 0,
        created_at: now,
      }
      state.tags.push(created)
      await json(route, 201, created)
      return
    }
    await json(route, 404, { detail: 'e2e 夹具没有这个表单选项接口' })
  })

  return state
}
