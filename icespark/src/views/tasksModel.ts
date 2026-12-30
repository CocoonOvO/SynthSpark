import { ApiError } from '@/api/client'
import type {
  PostRequirement,
  ScheduleKind,
  ScheduleUnit,
  Task,
  TaskCreatePayload,
  TaskSchedule,
  TaskScheduleCreatePayload,
  TaskStatus,
} from '@/api/tasks'

/**
 * 任务板表单模型与纯函数（表单草稿 ↔ 契约 payload / 校验 / 时间换算）。
 *
 * 页面只负责渲染与焦点；字段规则、默认值、payload 拼装都集中在这里，
 * 便于单测钉住与后端契约（CONTRACT §2/§3）一致的口径。
 */
export type PostCountMode = 'finite' | 'unlimited'

export interface RequirementDraft {
  title: string
  tags: string[]
}

export interface TaskFormState {
  title: string
  description: string
  allowedUserIds: string[]
  targetGroupId: string
  targetTags: string[]
  countMode: PostCountMode
  countText: string
  requirements: RequirementDraft[]
  runAt: string
  intervalText: string
  unit: ScheduleUnit
  unique: boolean
  enabled: boolean
}

export interface TemplateSource {
  title: string
  description: string
  allowed_user_ids?: string[] | null
  target_group_id?: string | null
  target_tags?: string[] | null
  target_post_count?: number | null
  post_requirements?: PostRequirement[] | null
}

export type BuildResult<T> = { ok: true; payload: T } | { ok: false; error: string }

export const TASK_STATUS_LABELS: Record<TaskStatus, string> = {
  open: '待接取',
  in_progress: '进行中',
  completed: '已完成',
  cancelled: '已取消',
}

export const SCHEDULE_UNIT_LABELS: Record<ScheduleUnit, string> = {
  hour: '小时',
  day: '天',
  week: '周',
}

export const TASK_CARD_HEIGHT = 150
export const TASK_GRID_GAP = 10

export const TASK_LIST_CATS = ['tasks', 'once', 'periodic'] as const
export type TaskListCat = (typeof TASK_LIST_CATS)[number]

export const TASK_LIST_STATUSES = ['all', 'open', 'in_progress', 'completed', 'cancelled'] as const
export type TaskListTaskStatus = (typeof TASK_LIST_STATUSES)[number]

export const ONCE_LIST_STATUSES = ['all', 'enabled', 'published', 'disabled'] as const
export type TaskListOnceStatus = (typeof ONCE_LIST_STATUSES)[number]

export const PERIODIC_LIST_STATUSES = ['all', 'enabled', 'disabled'] as const
export type TaskListPeriodicStatus = (typeof PERIODIC_LIST_STATUSES)[number]

export type TaskListScheduleStatus = TaskListOnceStatus | TaskListPeriodicStatus
export type TaskListStatus = TaskListTaskStatus | TaskListScheduleStatus

/** 排程派生状态（后端不返回状态字段，由 kind/enabled/last_run_at 派生） */
export type ScheduleDisplayState = 'enabled' | 'published' | 'disabled'

export const SCHEDULE_STATE_LABELS: Record<ScheduleDisplayState, string> = {
  enabled: '启用中',
  published: '已发布',
  disabled: '已停用',
}

export function scheduleState(
  schedule: Pick<TaskSchedule, 'kind' | 'enabled' | 'last_run_at'>,
): ScheduleDisplayState {
  if (schedule.enabled) return 'enabled'
  if (
    schedule.kind === 'once' &&
    schedule.last_run_at !== null &&
    schedule.last_run_at !== undefined
  ) {
    return 'published'
  }
  return 'disabled'
}

export type ScheduleActionKind = 'view' | 'edit' | 'toggle' | 'delete'

/**
 * 排程可用动作（卡片内联与详情底部共用一份表）。
 *
 * - 周期任务：查看 / 编辑 / 启停 / 删除（仅从未生成过任务）。
 * - once 未触发过（last_run_at 为空）：查看 / 编辑 / 启停 / 删除（仅从未生成过任务）。
 * - once 已触发过（last_run_at 非空，无论当前 enabled）：查看 / 编辑——已发布再次发布后
 *   必须保持启用（契约 §1.4 / §4 裁定 b），不提供「停用」与「删除」。
 */
export function scheduleActionKinds(
  schedule: Pick<TaskSchedule, 'kind' | 'last_run_at' | 'last_task_id'>,
): ScheduleActionKind[] {
  const kinds: ScheduleActionKind[] = ['view', 'edit']
  const onceTriggered =
    schedule.kind === 'once' && schedule.last_run_at !== null && schedule.last_run_at !== undefined
  if (onceTriggered) return kinds
  kinds.push('toggle')
  if (schedule.last_task_id === null || schedule.last_task_id === undefined) kinds.push('delete')
  return kinds
}

export interface TaskListUrlState {
  cat: TaskListCat
  status: TaskListStatus
  page: number
  needsNormalize: boolean
}

/** 当前分类下合法的 status 取值；不适用/非法一律归一成 all */
export function taskListStatusFor(cat: TaskListCat, value: unknown): TaskListStatus {
  if (cat === 'tasks') {
    return typeof value === 'string' && (TASK_LIST_STATUSES as readonly string[]).includes(value)
      ? (value as TaskListTaskStatus)
      : 'all'
  }
  if (cat === 'once') {
    return typeof value === 'string' && (ONCE_LIST_STATUSES as readonly string[]).includes(value)
      ? (value as TaskListOnceStatus)
      : 'all'
  }
  return typeof value === 'string' && (PERIODIC_LIST_STATUSES as readonly string[]).includes(value)
    ? (value as TaskListPeriodicStatus)
    : 'all'
}

/**
 * 解析 `/tasks` 的查询串（URL 是唯一真相）。
 *
 * 默认值省略：cat=tasks / status=all / page=1 不写进 URL；显式写出或非法值由
 * `needsNormalize` 标出，由页面 replace 成规范 URL（不叠历史）。
 */
export function parseTaskListQuery(query: Record<string, unknown>): TaskListUrlState {
  const rawCat = query.cat
  const rawStatus = query.status
  const rawPage = query.page

  const cat: TaskListCat =
    typeof rawCat === 'string' && (TASK_LIST_CATS as readonly string[]).includes(rawCat)
      ? (rawCat as TaskListCat)
      : 'tasks'
  const status = taskListStatusFor(cat, rawStatus)

  let page = 1
  if (typeof rawPage === 'string') {
    const n = Number(rawPage)
    if (Number.isSafeInteger(n) && n > 1) page = n
  }

  const catCanonical = cat === 'tasks' ? '' : cat
  const statusCanonical = status === 'all' ? '' : status
  const pageCanonical = page === 1 ? '' : String(page)

  const needCat = rawCat !== undefined && (catCanonical === '' || rawCat !== catCanonical)
  const needStatus =
    rawStatus !== undefined && (statusCanonical === '' || rawStatus !== statusCanonical)
  const needPage = rawPage !== undefined && (pageCanonical === '' || rawPage !== pageCanonical)

  return { cat, status, page, needsNormalize: needCat || needStatus || needPage }
}

/** 规范查询参数：默认值省略，status 不适用于该分类时丢弃 */
export function taskListQueryParams(
  cat: TaskListCat,
  status: TaskListStatus,
  page: number,
): Record<string, string> {
  const out: Record<string, string> = {}
  if (cat !== 'tasks') out.cat = cat
  const safeStatus = taskListStatusFor(cat, status)
  if (safeStatus !== 'all') out.status = safeStatus
  if (Number.isSafeInteger(page) && page > 1) out.page = String(page)
  return out
}

export function taskListPageCount(total: number, pageSize: number): number {
  if (!Number.isFinite(total) || total <= 0) return 1
  if (!Number.isFinite(pageSize) || pageSize <= 0) return 1
  return Math.max(1, Math.ceil(total / pageSize))
}

/**
 * 按可用高度自适应每页条数：`columns × 能放下的整行数`。
 * 行高固定（卡片定高），所以 `rows * 行高 + (rows - 1) * 间距 <= 可用高度`。
 */
export function adaptivePageSize(
  availableHeight: number,
  columns: number,
  cardHeight: number = TASK_CARD_HEIGHT,
  gap: number = TASK_GRID_GAP,
): number {
  const cols = Number.isFinite(columns) ? Math.max(1, Math.floor(columns)) : 1
  if (!Number.isFinite(availableHeight) || availableHeight <= 0) return cols
  if (!Number.isFinite(cardHeight) || cardHeight <= 0) return cols
  const safeGap = Number.isFinite(gap) && gap >= 0 ? gap : 0
  const rows = Math.max(1, Math.floor((availableHeight + safeGap) / (cardHeight + safeGap)))
  return Math.min(100, cols * rows)
}

/** 跳页框提交：非数字或小于 1 视为无效（null）；大于末页收敛到末页 */
export function jumpPageTarget(raw: string, pageCount: number): number | null {
  const n = Math.trunc(Number(raw))
  if (!Number.isFinite(n) || n < 1) return null
  const pages = Math.max(1, Math.floor(Number.isFinite(pageCount) ? pageCount : 1))
  return Math.min(n, pages)
}

const SCHEDULE_RESULT_LABELS: Record<string, string> = {
  created: '已创建任务',
  skipped_unique: '唯一性跳过',
}

const UNIT_HOURS: Record<ScheduleUnit, number> = { hour: 1, day: 24, week: 168 }

const MAX_POST_COUNT = 10000
const MAX_INTERVAL = 10000
const MAX_TITLE = 200
const MAX_DESCRIPTION = 5000
const MAX_REQUIREMENTS = 50
const MAX_REQUIREMENT_TAGS = 20
const MAX_PUBLIC_TAGS = 50
const MAX_TAG_LENGTH = 50
const MAX_USERS = 100

export function emptyRequirement(): RequirementDraft {
  return { title: '', tags: [] }
}

export function emptyTaskForm(): TaskFormState {
  return {
    title: '',
    description: '',
    allowedUserIds: [],
    targetGroupId: '',
    targetTags: [],
    countMode: 'finite',
    countText: '1',
    requirements: [],
    runAt: '',
    intervalText: '1',
    unit: 'hour',
    unique: false,
    enabled: true,
  }
}

/** 去首尾空格、丢空串、去重（保持首次出现顺序） */
export function normalizeTagList(values: readonly string[]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of values) {
    const tag = raw.trim()
    if (!tag || seen.has(tag)) continue
    seen.add(tag)
    out.push(tag)
  }
  return out
}

/** 标签选择器建议：输入为空取未选前 emptyLimit 个；有输入按名称包含（忽略大小写）过滤并最多 5 个 */
export function tagSuggestions(
  options: readonly string[],
  selected: readonly string[],
  input: string,
  emptyLimit = 8,
): string[] {
  const chosen = new Set(selected)
  const pool = options.filter((name) => !chosen.has(name))
  const q = input.trim().toLowerCase()
  if (!q) return pool.slice(0, Math.max(0, emptyLimit))
  return pool.filter((name) => name.toLowerCase().includes(q)).slice(0, 5)
}

function pad2(value: number): string {
  return String(value).padStart(2, '0')
}

/** ISO 8601 → `datetime-local` 的本地字符串（分钟精度） */
export function isoToLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}`
}

/** `datetime-local` 的本地时间字符串 → ISO 8601（按本地时区换算为 UTC） */
export function localInputToIso(value: string): string | null {
  const raw = value.trim()
  if (!raw) return null
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return null
  return date.toISOString()
}

/** 展示用时间：本地 `YYYY-MM-DD HH:mm`；空值或非法值给 `—` */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}`
}

export function scheduleResultLabel(result: string | null | undefined): string {
  if (!result) return '—'
  const label = SCHEDULE_RESULT_LABELS[result]
  return label ? `${result}（${label}）` : result
}

export function parseCountText(raw: string): number | null {
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return null
  const n = Number(trimmed)
  if (!Number.isSafeInteger(n) || n < 0 || n > MAX_POST_COUNT) return null
  return n
}

export function parseIntervalText(raw: string): number | null {
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return null
  const n = Number(trimmed)
  if (!Number.isSafeInteger(n) || n < 1 || n > MAX_INTERVAL) return null
  return n
}

export function templateFormFrom(source: TemplateSource): TaskFormState {
  const base = emptyTaskForm()
  const count = source.target_post_count === undefined ? 1 : source.target_post_count
  const finite = count !== null
  return {
    ...base,
    title: source.title,
    description: source.description,
    allowedUserIds: [...(source.allowed_user_ids ?? [])],
    targetGroupId: source.target_group_id ?? '',
    targetTags: [...(source.target_tags ?? [])],
    countMode: finite ? 'finite' : 'unlimited',
    countText: finite ? String(count) : '1',
    requirements: (source.post_requirements ?? []).map((req) => ({
      title: req.title ?? '',
      tags: [...(req.tags ?? [])],
    })),
  }
}

export function formFromTask(task: Task): TaskFormState {
  return templateFormFrom(task)
}

export function formFromSchedule(schedule: TaskSchedule): TaskFormState {
  const base = templateFormFrom(schedule)
  return {
    ...base,
    runAt: isoToLocalInput(schedule.run_at),
    intervalText: schedule.interval != null ? String(schedule.interval) : '1',
    unit: schedule.unit ?? 'hour',
    unique: schedule.unique ?? false,
    enabled: schedule.enabled ?? true,
  }
}

function buildTemplatePayload(form: TaskFormState): BuildResult<TaskCreatePayload> {
  const title = form.title.trim()
  if (!title) return { ok: false, error: '标题必填（1–200 字）' }
  if (title.length > MAX_TITLE) return { ok: false, error: '标题不能超过 200 字' }

  const description = form.description.trim()
  if (!description) return { ok: false, error: '描述必填（1–5000 字）' }
  if (description.length > MAX_DESCRIPTION) return { ok: false, error: '描述不能超过 5000 字' }

  const allowedUserIds = Array.from(new Set(form.allowedUserIds))
  if (allowedUserIds.length > MAX_USERS) {
    return { ok: false, error: '可接取用户最多选择 100 个' }
  }

  let targetPostCount: number | null
  if (form.countMode === 'unlimited') {
    targetPostCount = null
  } else {
    const count = parseCountText(form.countText)
    if (count === null) return { ok: false, error: '指定文章数量必须是 0–10000 的整数' }
    targetPostCount = count
  }

  const targetTags = normalizeTagList(form.targetTags)
  if (targetTags.length > MAX_PUBLIC_TAGS) {
    return { ok: false, error: '公共标签最多选择 50 个' }
  }
  if (targetTags.some((tag) => tag.length > MAX_TAG_LENGTH)) {
    return { ok: false, error: '公共标签单个不能超过 50 字' }
  }

  if (form.requirements.length > MAX_REQUIREMENTS) {
    return { ok: false, error: '单篇要求最多 50 条' }
  }
  if (targetPostCount === 0 && form.requirements.length > 0) {
    return { ok: false, error: '指定文章数量为 0 时，单篇要求必须为空' }
  }
  if (targetPostCount !== null && form.requirements.length > targetPostCount) {
    return {
      ok: false,
      error: `单篇要求 ${form.requirements.length} 条，不能超过指定文章数量 ${targetPostCount}`,
    }
  }

  const requirements: PostRequirement[] = []
  for (let index = 0; index < form.requirements.length; index += 1) {
    const draft = form.requirements[index]!
    const reqTitle = draft.title.trim()
    const reqTags = normalizeTagList(draft.tags)
    if (reqTitle.length > MAX_TITLE) {
      return { ok: false, error: `第 ${index + 1} 条单篇要求：标题不能超过 200 字` }
    }
    if (reqTags.length > MAX_REQUIREMENT_TAGS) {
      return { ok: false, error: `第 ${index + 1} 条单篇要求：标签最多 20 个` }
    }
    if (reqTags.some((tag) => tag.length > MAX_TAG_LENGTH)) {
      return { ok: false, error: `第 ${index + 1} 条单篇要求：标签不能超过 50 字` }
    }
    if (!reqTitle && reqTags.length === 0) {
      return { ok: false, error: `第 ${index + 1} 条单篇要求：至少填写标题或选择一个标签` }
    }
    requirements.push({ title: reqTitle || null, tags: reqTags })
  }

  return {
    ok: true,
    payload: {
      title,
      description,
      target_group_id: form.targetGroupId || null,
      target_tags: targetTags,
      target_post_count: targetPostCount,
      post_requirements: requirements,
      allowed_user_ids: allowedUserIds,
    },
  }
}

export function buildTaskPayload(form: TaskFormState): BuildResult<TaskCreatePayload> {
  return buildTemplatePayload(form)
}

export interface ScheduleBuildOptions {
  now?: Date
  editing?: boolean
}

export function buildSchedulePayload(
  kind: ScheduleKind,
  form: TaskFormState,
  options: ScheduleBuildOptions = {},
): BuildResult<TaskScheduleCreatePayload> {
  const base = buildTemplatePayload(form)
  if (!base.ok) return base

  const now = options.now ?? new Date()
  const editing = options.editing ?? false
  const runAt = localInputToIso(form.runAt)
  if (!runAt) {
    return {
      ok: false,
      error: `${kind === 'once' ? '触发时间' : '首次触发时间'}必填（精确到分钟）`,
    }
  }
  // 一次性定时任务在创建/编辑/已发布后再发布时都必须严格晚于当前时间；周期任务仅创建要求未来、编辑允许过去锚点
  const mustBeFuture = kind === 'once' ? true : !editing
  if (mustBeFuture && Date.parse(runAt) <= now.getTime()) {
    return {
      ok: false,
      error: `${kind === 'once' ? '触发时间' : '首次触发时间'}必须晚于当前时间`,
    }
  }

  const template = base.payload
  if (kind === 'once') {
    const payload: TaskScheduleCreatePayload = {
      kind,
      title: template.title,
      description: template.description,
      target_group_id: template.target_group_id ?? null,
      target_tags: template.target_tags ?? [],
      target_post_count: template.target_post_count ?? null,
      post_requirements: template.post_requirements ?? [],
      allowed_user_ids: template.allowed_user_ids ?? [],
      run_at: runAt,
      interval: null,
      unit: null,
      unique: false,
      enabled: form.enabled,
    }
    return { ok: true, payload }
  }

  const interval = parseIntervalText(form.intervalText)
  if (interval === null) return { ok: false, error: '周期次数必须是 1–10000 的整数' }
  if (!(form.unit in UNIT_HOURS)) return { ok: false, error: '周期单位只能是小时、天或周' }
  if (interval * UNIT_HOURS[form.unit] < 1) {
    return { ok: false, error: '总周期不得小于 1 小时' }
  }
  const payload: TaskScheduleCreatePayload = {
    kind,
    title: template.title,
    description: template.description,
    target_group_id: template.target_group_id ?? null,
    target_tags: template.target_tags ?? [],
    target_post_count: template.target_post_count ?? null,
    post_requirements: template.post_requirements ?? [],
    allowed_user_ids: template.allowed_user_ids ?? [],
    run_at: runAt,
    interval,
    unit: form.unit,
    unique: form.unique,
    enabled: form.enabled,
  }
  return { ok: true, payload }
}

/** 启停排程：以现有排程的完整字段整体替换，只翻转 enabled */
export function scheduleTogglePayload(
  schedule: TaskSchedule,
  enabled: boolean,
): TaskScheduleCreatePayload {
  const template = {
    title: schedule.title,
    description: schedule.description,
      target_group_id: schedule.target_group_id ?? null,
      target_tags: [...(schedule.target_tags ?? [])],
      target_post_count: schedule.target_post_count === undefined ? 1 : schedule.target_post_count,
    post_requirements: (schedule.post_requirements ?? []).map((req) => ({
      title: req.title ?? null,
      tags: [...(req.tags ?? [])],
    })),
    allowed_user_ids: [...(schedule.allowed_user_ids ?? [])],
  }
  if (schedule.kind === 'periodic') {
    return {
      ...template,
      kind: 'periodic',
      run_at: schedule.run_at,
      interval: schedule.interval ?? 1,
      unit: schedule.unit ?? 'hour',
      unique: schedule.unique ?? false,
      enabled,
    }
  }
  return {
    ...template,
    kind: 'once',
    run_at: schedule.run_at,
    interval: null,
    unit: null,
    unique: false,
    enabled,
  }
}

/** 错误原文：字符串 detail / 422 数组 / 结构化对象 `{message, code}` 都取出可读的那一句 */
export function detailOf(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = (error.body as { detail?: unknown } | null | undefined)?.detail
    if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
      const message = (detail as { message?: unknown }).message
      if (typeof message === 'string' && message) return message
    }
    return error.message
  }
  if (error instanceof Error && error.message) return error.message
  return String(error)
}
