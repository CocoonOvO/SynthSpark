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
  const mustBeFuture = kind === 'once' ? !editing || form.enabled : !editing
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
