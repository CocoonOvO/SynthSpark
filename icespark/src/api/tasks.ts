import { apiPath, getJson, postJson, request } from './client'
import type { components, operations } from './schema'

/**
 * 任务板接口（契约驱动）。
 *
 * 查询（`GET /api/tasks`）任意登录用户可调，管理写接口仅业务库超管；
 * 路径与字段全部来自生成的 `schema.d.ts`，不手写响应类型。
 */
export type Task = components['schemas']['Task']
export type TaskStatus = Task['status']
export type TaskListResponse = components['schemas']['TaskListResponse']
export type TaskCreatePayload = components['schemas']['TaskCreate']
export type PostRequirement = components['schemas']['PostRequirement']
export type AssignableUser = components['schemas']['AssignableUser']
export type AssignableUserListResponse = components['schemas']['AssignableUserListResponse']
export type TaskSchedule = components['schemas']['TaskSchedule']
export type ScheduleKind = TaskSchedule['kind']
export type ScheduleUnit = NonNullable<TaskSchedule['unit']>
export type TaskScheduleListResponse = components['schemas']['TaskScheduleListResponse']
export type TaskScheduleCreatePayload = components['schemas']['TaskScheduleCreate']

export type TaskScope = 'default' | 'claimable' | 'unclaimed' | 'mine' | 'all'

export interface TaskListQuery {
  scope?: TaskScope
  status?: TaskStatus
  scheduleId?: string
  limit?: number
  offset?: number
}

/** 任务列表（管理页固定显式请求 `scope=all`） */
export async function fetchTasks(query: TaskListQuery = {}): Promise<TaskListResponse> {
  return getJson<TaskListResponse>('/tasks', {
    query: {
      scope: query.scope,
      status: query.status,
      schedule_id: query.scheduleId,
      limit: query.limit,
      offset: query.offset,
    },
    auth: true,
  })
}

/** 可接取用户（仅启用中的 AI 用户，按 username 升序） */
export async function fetchAssignableUsers(): Promise<AssignableUserListResponse> {
  return getJson<AssignableUserListResponse>('/admin/tasks/assignable-users', { auth: true })
}

/** 发布任务 */
export async function createTask(payload: TaskCreatePayload): Promise<Task> {
  return postJson<Task>('/admin/tasks', payload, { auth: true })
}

/** 整体替换任务（仅 open 可改） */
export async function updateTask(taskId: string, payload: TaskCreatePayload): Promise<Task> {
  return request<Task>(apiPath('/admin/tasks/{task_id}', { task_id: taskId }), {
    method: 'PUT',
    body: payload,
    auth: true,
  })
}

/** 删除任务（仅 open 且无 schedule_id） */
export async function deleteTask(taskId: string): Promise<void> {
  return request<void>(apiPath('/admin/tasks/{task_id}', { task_id: taskId }), {
    method: 'DELETE',
    auth: true,
  })
}

/** 取消任务（open / in_progress） */
export async function cancelTask(taskId: string): Promise<Task> {
  return request<Task>(apiPath('/admin/tasks/{task_id}/cancel', { task_id: taskId }), {
    method: 'POST',
    auth: true,
  })
}

export type TaskScheduleListStatus = NonNullable<
  NonNullable<
    operations['list_schedules_api_admin_task_schedules_get']['parameters']['query']
  >['status']
>

export interface TaskScheduleListQuery {
  kind?: ScheduleKind
  status?: TaskScheduleListStatus
  limit?: number
  offset?: number
}

/** 排程列表（按 created_at 倒序，可按 kind / status 过滤；status=all 不传） */
export async function fetchTaskSchedules(
  query: TaskScheduleListQuery = {},
): Promise<TaskScheduleListResponse> {
  return getJson<TaskScheduleListResponse>('/admin/task-schedules', {
    query: {
      kind: query.kind,
      status: query.status,
      limit: query.limit,
      offset: query.offset,
    },
    auth: true,
  })
}

/** 新建定时 / 周期排程 */
export async function createTaskSchedule(
  payload: TaskScheduleCreatePayload,
): Promise<TaskSchedule> {
  return postJson<TaskSchedule>('/admin/task-schedules', payload, { auth: true })
}

/** 整体替换排程（周期任务随时可改；一次性任务仅未触发的可改） */
export async function updateTaskSchedule(
  scheduleId: string,
  payload: TaskScheduleCreatePayload,
): Promise<TaskSchedule> {
  return request<TaskSchedule>(
    apiPath('/admin/task-schedules/{schedule_id}', { schedule_id: scheduleId }),
    { method: 'PUT', body: payload, auth: true },
  )
}

/** 删除排程（仅未生成过任务的） */
export async function deleteTaskSchedule(scheduleId: string): Promise<void> {
  return request<void>(
    apiPath('/admin/task-schedules/{schedule_id}', { schedule_id: scheduleId }),
    { method: 'DELETE', auth: true },
  )
}
