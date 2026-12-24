import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import {
  cancelTask,
  createTask,
  createTaskSchedule,
  deleteTask,
  deleteTaskSchedule,
  fetchAssignableUsers,
  fetchTaskSchedules,
  fetchTasks,
  updateTask,
  updateTaskSchedule,
} from '@/api/tasks'

interface FakeResponse {
  status: number
  ok: boolean
  text: () => Promise<string>
  headers: { get: (name: string) => string | null }
}

function fakeResponse(status: number, body?: unknown): FakeResponse {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
    headers: {
      get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null),
    },
  }
}

function stubFetch(...responses: FakeResponse[]) {
  const fetchMock = vi.fn()
  for (const response of responses) fetchMock.mockResolvedValueOnce(response)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function callOf(fetchMock: ReturnType<typeof vi.fn>, index = 0) {
  const [url, init] = fetchMock.mock.calls[index] as [string, RequestInit]
  return { url: new URL(url, 'http://example.test'), init }
}

beforeEach(() => {
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => (key === 'synthspark-token' ? 'token-1' : null),
    setItem: () => undefined,
    removeItem: () => undefined,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('任务板查询接口', () => {
  it('fetchTasks 走 /api/tasks，带 scope/status/schedule_id/limit/offset 与鉴权头', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { items: [], total: 0 }))
    await fetchTasks({ scope: 'all', status: 'open', scheduleId: 's-1', limit: 10, offset: 20 })

    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/tasks')
    expect(url.searchParams.get('scope')).toBe('all')
    expect(url.searchParams.get('status')).toBe('open')
    expect(url.searchParams.get('schedule_id')).toBe('s-1')
    expect(url.searchParams.get('limit')).toBe('10')
    expect(url.searchParams.get('offset')).toBe('20')
    expect(init.method).toBe('GET')
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer token-1')
  })

  it('fetchTasks 未给的筛选参数不带进查询串', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { items: [], total: 0 }))
    await fetchTasks()
    const { url } = callOf(fetchMock)
    expect([...url.searchParams.keys()]).toEqual([])
  })

  it('fetchAssignableUsers 走 /api/admin/tasks/assignable-users', async () => {
    const payload = { items: [{ id: 'u-1', username: 'ai', display_name: 'AI' }], total: 1 }
    const fetchMock = stubFetch(fakeResponse(200, payload))
    await expect(fetchAssignableUsers()).resolves.toEqual(payload)
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/tasks/assignable-users')
    expect(init.method).toBe('GET')
  })

  it('fetchTaskSchedules 走 /api/admin/task-schedules，传 kind/status/limit/offset', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { items: [], total: 0 }))
    await fetchTaskSchedules({ kind: 'once', status: 'published', limit: 10, offset: 0 })
    const { url } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/task-schedules')
    expect(url.searchParams.get('kind')).toBe('once')
    expect(url.searchParams.get('status')).toBe('published')
    expect(url.searchParams.has('enabled')).toBe(false)
    expect(url.searchParams.get('limit')).toBe('10')
    expect(url.searchParams.get('offset')).toBe('0')
  })

  it('fetchTaskSchedules 不给 status 时不带 status / enabled 参数', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { items: [], total: 0 }))
    await fetchTaskSchedules({ kind: 'periodic' })
    const { url } = callOf(fetchMock)
    expect([...url.searchParams.keys()]).toEqual(['kind'])
  })
})

describe('任务写接口', () => {
  const taskPayload = {
    title: '任务',
    description: '描述',
    target_post_count: 1,
  }

  it('createTask POST /api/admin/tasks（JSON）', async () => {
    const fetchMock = stubFetch(fakeResponse(201, { id: 't-1', ...taskPayload }))
    await createTask(taskPayload)
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/tasks')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual(taskPayload)
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json')
  })

  it('updateTask PUT /api/admin/tasks/{task_id}（路径参数编码）', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { id: 't 1' }))
    await updateTask('t 1', taskPayload)
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/tasks/t%201')
    expect(init.method).toBe('PUT')
    expect(JSON.parse(String(init.body))).toEqual(taskPayload)
  })

  it('deleteTask DELETE 返回 204 得 undefined', async () => {
    const fetchMock = stubFetch(fakeResponse(204))
    await expect(deleteTask('t-1')).resolves.toBeUndefined()
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/tasks/t-1')
    expect(init.method).toBe('DELETE')
  })

  it('cancelTask POST /api/admin/tasks/{task_id}/cancel', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { id: 't-1', status: 'cancelled' }))
    await expect(cancelTask('t-1')).resolves.toMatchObject({ status: 'cancelled' })
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/tasks/t-1/cancel')
    expect(init.method).toBe('POST')
    expect(init.body).toBeUndefined()
  })

  it('错误响应抛 ApiError，message 取 detail 原文', async () => {
    stubFetch(fakeResponse(409, { detail: '任务不是待接取状态，不能删除' }))
    const error = await deleteTask('t-1').catch((err: unknown) => err)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 409,
      message: '任务不是待接取状态，不能删除',
    })
  })
})

describe('排程写接口', () => {
  const schedulePayload = {
    kind: 'once' as const,
    title: '定时',
    description: '描述',
    target_post_count: 1,
    run_at: '2026-12-24T01:30:00.000Z',
    interval: null,
    unit: null,
    unique: false,
    enabled: true,
  }

  it('createTaskSchedule POST /api/admin/task-schedules', async () => {
    const fetchMock = stubFetch(fakeResponse(201, { id: 's-1', ...schedulePayload }))
    await createTaskSchedule(schedulePayload)
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/task-schedules')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual(schedulePayload)
  })

  it('updateTaskSchedule PUT /api/admin/task-schedules/{schedule_id}', async () => {
    const fetchMock = stubFetch(fakeResponse(200, { id: 's-1' }))
    await updateTaskSchedule('s-1', schedulePayload)
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/task-schedules/s-1')
    expect(init.method).toBe('PUT')
  })

  it('deleteTaskSchedule DELETE 返回 204', async () => {
    const fetchMock = stubFetch(fakeResponse(204))
    await expect(deleteTaskSchedule('s-1')).resolves.toBeUndefined()
    const { url, init } = callOf(fetchMock)
    expect(url.pathname).toBe('/api/admin/task-schedules/s-1')
    expect(init.method).toBe('DELETE')
  })
})
