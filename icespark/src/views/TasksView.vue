<script setup lang="ts">
/**
 * TASKS 场景：任务板（路由 `/tasks`，仅业务库超管可见的第五个页签）
 *
 * 三类管理：任务（普通任务）/ 定时任务（once）/ 周期任务（periodic）。
 * 接口与字段口径来自 `tmp_docs/task-board/CONTRACT.md`；类型来自生成契约 `@/api/schema`。
 *
 * 几条口径（与既有超管页一致）：
 * 1. 未登录由路由守卫送回主页并弹登录框；登录了但不是超管时本页渲染「仅超管可见」，
 *    且不发任何任务接口请求（`auth.isSuperuser` 异步变真时补一次加载）。
 * 2. 列表四态显式：loading / ready / empty / error；失败照贴后端原始错误。
 * 3. 键盘模型：分类、筛选、卡片动作、翻页走自绘光标（方向键 / WASD 移动、Enter 确认），
 *    表单一律原生焦点（页内模态带 `data-focus-trap="cycle"`，Tab 在框内循环）；
 *    基础态不消费 ESC（交还外壳呼出暂停菜单），页内模态开着时消费 ESC 关模态。
 * 4. 所有操作都由唯一的按键监听器（`onPad`）或真实按钮点击进入，鼠标与键盘共用同一套动作。
 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'

import { fetchGroups } from '@/api/groups'
import { fetchPost } from '@/api/posts'
import { fetchTags } from '@/api/tags'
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
  type AssignableUser,
  type ScheduleKind,
  type ScheduleUnit,
  type Task,
  type TaskCreatePayload,
  type TaskSchedule,
  type TaskScheduleCreatePayload,
  type TaskStatus,
} from '@/api/tasks'
import type { Group, Tag } from '@/api/types'
import { focusShellRoot } from '@/input'
import { onPad, type PadAction } from '@/input/pad'
import { playSfx } from '@/input/sfx'
import { pageModalOpen } from '@/input/scopes'
import SceneHead from '@/machine/SceneHead.vue'
import { useStatusBar } from '@/scene/clock'
import { canGoBack, goBack, goTab } from '@/scene/nav'
import { scrollScreenTop } from '@/scene/screen'
import { useAuthStore } from '@/stores/auth'
import {
  buildSchedulePayload,
  buildTaskPayload,
  detailOf,
  emptyRequirement,
  emptyTaskForm,
  formFromSchedule,
  formFromTask,
  formatDateTime,
  normalizeTagList,
  parseCountText,
  scheduleResultLabel,
  scheduleTogglePayload,
  SCHEDULE_UNIT_LABELS,
  TASK_STATUS_LABELS,
  type TaskFormState,
} from '@/views/tasksModel'

const auth = useAuthStore()
const { clock, stop } = useStatusBar()

const PAGE_SIZE = 10

type Category = 'tasks' | 'once' | 'periodic'
type FormTarget = 'task' | ScheduleKind
type ListState = 'loading' | 'ready' | 'empty' | 'error'
type OptionState = 'loading' | 'ready' | 'empty' | 'error'
type TaskFilter = 'all' | TaskStatus
type ScheduleFilter = 'all' | 'enabled' | 'disabled'

const CATEGORIES: { id: Category; label: string; en: string }[] = [
  { id: 'tasks', label: '任务', en: 'TASKS' },
  { id: 'once', label: '定时任务', en: 'ONCE' },
  { id: 'periodic', label: '周期任务', en: 'PERIODIC' },
]

const TASK_FILTERS: { value: TaskFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'open', label: '待接取' },
  { value: 'in_progress', label: '进行中' },
  { value: 'completed', label: '已完成' },
  { value: 'cancelled', label: '已取消' },
]

const SCHEDULE_FILTERS: { value: ScheduleFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'enabled', label: '启用中' },
  { value: 'disabled', label: '已停用' },
]

/* ══════════════════════════════════════════════
   列表状态
   ══════════════════════════════════════════════ */

const category = ref<Category>('tasks')
const taskFilter = ref<TaskFilter>('all')
const scheduleFilter = ref<ScheduleFilter>('all')

const tasks = ref<Task[]>([])
const tasksTotal = ref(0)
const taskPage = ref(1)
const tasksState = ref<ListState>('loading')
const tasksError = ref('')

const schedules = ref<TaskSchedule[]>([])
const schedulesTotal = ref(0)
const schedulePage = ref(1)
const schedulesState = ref<ListState>('loading')
const schedulesError = ref('')

const actionError = ref('')
const actionNote = ref('')

let listSeq = 0

const scheduleKind = computed<ScheduleKind>(() =>
  category.value === 'periodic' ? 'periodic' : 'once',
)

const tasksPageCount = computed(() => Math.max(1, Math.ceil(tasksTotal.value / PAGE_SIZE)))
const schedulesPageCount = computed(() => Math.max(1, Math.ceil(schedulesTotal.value / PAGE_SIZE)))

const filterOptions = computed<{ value: string; label: string }[]>(() =>
  category.value === 'tasks' ? TASK_FILTERS : SCHEDULE_FILTERS,
)

const currentFilter = computed(() => (category.value === 'tasks' ? taskFilter.value : scheduleFilter.value))

const summaryText = computed(() => {
  if (category.value === 'tasks') return `任务 ${tasksTotal.value}`
  if (category.value === 'once') return `定时任务 ${schedulesTotal.value}`
  return `周期任务 ${schedulesTotal.value}`
})

/* ══════════════════════════════════════════════
   选项（可接取用户 / 分组 / 标签）：四态显式
   ══════════════════════════════════════════════ */

const assignableState = ref<OptionState>('loading')
const assignableUsers = ref<AssignableUser[]>([])
const assignableError = ref('')

const groupsState = ref<OptionState>('loading')
const groups = ref<Group[]>([])
const groupsError = ref('')

const tagsState = ref<OptionState>('loading')
const tags = ref<Tag[]>([])
const tagsError = ref('')

const tagOptions = computed(() => normalizeTagList(tags.value.map((tag) => tag.name)))

async function loadAssignableUsers(): Promise<void> {
  assignableState.value = 'loading'
  assignableError.value = ''
  try {
    const res = await fetchAssignableUsers()
    assignableUsers.value = res.items ?? []
    assignableState.value = assignableUsers.value.length ? 'ready' : 'empty'
  } catch (error) {
    assignableUsers.value = []
    assignableError.value = detailOf(error)
    assignableState.value = 'error'
  }
}

async function loadGroupsOptions(): Promise<void> {
  groupsState.value = 'loading'
  groupsError.value = ''
  try {
    const list = await fetchGroups()
    groups.value = list ?? []
    groupsState.value = groups.value.length ? 'ready' : 'empty'
  } catch (error) {
    groups.value = []
    groupsError.value = detailOf(error)
    groupsState.value = 'error'
  }
}

async function loadTagsOptions(): Promise<void> {
  tagsState.value = 'loading'
  tagsError.value = ''
  try {
    const list = await fetchTags()
    tags.value = list ?? []
    tagsState.value = tags.value.length ? 'ready' : 'empty'
  } catch (error) {
    tags.value = []
    tagsError.value = detailOf(error)
    tagsState.value = 'error'
  }
}

/* ══════════════════════════════════════════════
   读取列表
   ══════════════════════════════════════════════ */

function reconcileFocus(): void {
  if (focusedKey.value === null) return
  if (actionExists(focusedKey.value)) return
  if (focusedKey.value.startsWith('pager:')) {
    const other = focusedKey.value === 'pager:next' ? 'pager:prev' : 'pager:next'
    if (actionExists(other)) {
      focusedKey.value = other
      return
    }
  }
  focusedKey.value = actionExists('new') ? 'new' : null
}

async function loadTasks(page: number): Promise<void> {
  const seq = ++listSeq
  tasksState.value = 'loading'
  tasksError.value = ''
  try {
    const res = await fetchTasks({
      scope: 'all',
      status: taskFilter.value === 'all' ? undefined : taskFilter.value,
      limit: PAGE_SIZE,
      offset: (page - 1) * PAGE_SIZE,
    })
    if (seq !== listSeq) return
    tasks.value = res.items ?? []
    tasksTotal.value = res.total ?? 0
    taskPage.value = page
    if (tasks.value.length === 0 && tasksTotal.value > 0 && page > 1) {
      void loadTasks(Math.max(1, Math.ceil(tasksTotal.value / PAGE_SIZE)))
      return
    }
    tasksState.value = tasks.value.length ? 'ready' : 'empty'
    reconcileFocus()
  } catch (error) {
    if (seq !== listSeq) return
    tasks.value = []
    tasksTotal.value = 0
    tasksError.value = detailOf(error)
    tasksState.value = 'error'
    reconcileFocus()
  }
}

async function loadSchedules(page: number): Promise<void> {
  const kind: ScheduleKind = category.value === 'periodic' ? 'periodic' : 'once'
  const seq = ++listSeq
  schedulesState.value = 'loading'
  schedulesError.value = ''
  try {
    const res = await fetchTaskSchedules({
      kind,
      enabled: scheduleFilter.value === 'all' ? undefined : scheduleFilter.value === 'enabled',
      limit: PAGE_SIZE,
      offset: (page - 1) * PAGE_SIZE,
    })
    if (seq !== listSeq) return
    if (category.value === 'tasks') return
    schedules.value = res.items ?? []
    schedulesTotal.value = res.total ?? 0
    schedulePage.value = page
    if (schedules.value.length === 0 && schedulesTotal.value > 0 && page > 1) {
      void loadSchedules(Math.max(1, Math.ceil(schedulesTotal.value / PAGE_SIZE)))
      return
    }
    schedulesState.value = schedules.value.length ? 'ready' : 'empty'
    reconcileFocus()
  } catch (error) {
    if (seq !== listSeq) return
    if (category.value === 'tasks') return
    schedules.value = []
    schedulesTotal.value = 0
    schedulesError.value = detailOf(error)
    schedulesState.value = 'error'
    reconcileFocus()
  }
}

function retryCurrent(): void {
  if (category.value === 'tasks') void loadTasks(taskPage.value)
  else void loadSchedules(schedulePage.value)
}

async function turnPage(dir: 1 | -1): Promise<void> {
  if (category.value === 'tasks') {
    const target = taskPage.value + dir
    if (target < 1 || target > tasksPageCount.value) return
    playSfx('transition')
    scrollScreenTop()
    await loadTasks(target)
  } else {
    const target = schedulePage.value + dir
    if (target < 1 || target > schedulesPageCount.value) return
    playSfx('transition')
    scrollScreenTop()
    await loadSchedules(target)
  }
}

function selectCategory(next: Category): void {
  if (category.value === next) {
    if (next === 'tasks' && tasksState.value === 'error') void loadTasks(taskPage.value)
    else if (next !== 'tasks' && schedulesState.value === 'error') void loadSchedules(schedulePage.value)
    return
  }
  category.value = next
  actionError.value = ''
  actionNote.value = ''
  scrollScreenTop()
  if (next === 'tasks') {
    taskFilter.value = 'all'
    taskPage.value = 1
    void loadTasks(1)
  } else {
    scheduleFilter.value = 'all'
    schedulePage.value = 1
    void loadSchedules(1)
  }
}

function setFilter(value: string): void {
  if (category.value === 'tasks') {
    const next = value as TaskFilter
    if (taskFilter.value === next) {
      if (tasksState.value === 'error') void loadTasks(taskPage.value)
      return
    }
    taskFilter.value = next
    taskPage.value = 1
    actionError.value = ''
    actionNote.value = ''
    void loadTasks(1)
  } else {
    const next = value as ScheduleFilter
    if (scheduleFilter.value === next) {
      if (schedulesState.value === 'error') void loadSchedules(schedulePage.value)
      return
    }
    scheduleFilter.value = next
    schedulePage.value = 1
    actionError.value = ''
    actionNote.value = ''
    void loadSchedules(1)
  }
}

/* ══════════════════════════════════════════════
   卡片动作定义与文案
   ══════════════════════════════════════════════ */

interface ActionDef {
  kind: 'view' | 'edit' | 'cancel' | 'delete'
  label: string
}

interface ScheduleActionDef {
  kind: 'edit' | 'toggle' | 'delete'
  label: string
}

function taskActions(task: Task): ActionDef[] {
  const list: ActionDef[] = [{ kind: 'view', label: '查看' }]
  if (task.status === 'open') list.push({ kind: 'edit', label: '编辑' })
  if (task.status === 'open' || task.status === 'in_progress') {
    list.push({ kind: 'cancel', label: '取消' })
  }
  if (task.status === 'open' && !task.schedule_id) list.push({ kind: 'delete', label: '删除' })
  return list
}

function scheduleTriggered(schedule: TaskSchedule): boolean {
  return schedule.kind === 'once' && schedule.last_run_at !== null && schedule.last_run_at !== undefined
}

function scheduleActions(schedule: TaskSchedule): ScheduleActionDef[] {
  const list: ScheduleActionDef[] = []
  if (schedule.kind === 'periodic' || !scheduleTriggered(schedule)) {
    list.push({ kind: 'edit', label: '编辑' })
    list.push({ kind: 'toggle', label: schedule.enabled ? '停用' : '启用' })
  }
  if (schedule.last_task_id === null || schedule.last_task_id === undefined) {
    list.push({ kind: 'delete', label: '删除' })
  }
  return list
}

function statusLabel(status: TaskStatus): string {
  return TASK_STATUS_LABELS[status] ?? status
}

function publisherText(task: Task): string {
  return task.publisher_name || task.publisher_username || task.publisher_id || '—'
}

function claimerText(task: Task): string {
  return task.claimer_name || task.claimer_username || task.claimer_id || '未接取'
}

function postCountLabel(count: number | null | undefined): string {
  if (count === null || count === undefined) return '不限制'
  return `${count} 篇`
}

function groupLabel(groupId: string | null | undefined, fallbackName?: string | null): string {
  if (!groupId) return '不指定'
  return fallbackName || groups.value.find((group) => group.id === groupId)?.name || groupId
}

function assigneesLabel(ids: readonly string[] | null | undefined): string {
  const list = ids ?? []
  if (list.length === 0) return '任意 AI 用户'
  return list
    .map((id) => {
      const user = assignableUsers.value.find((item) => item.id === id)
      return user ? user.display_name || user.username : id
    })
    .join('、')
}

function tagsLabel(list: readonly string[] | null | undefined): string {
  const tags = (list ?? []).filter((tag) => typeof tag === 'string' && tag.trim() !== '')
  return tags.length ? tags.join('、') : '无'
}

function requirementText(
  requirement: { title?: string | null; tags?: string[] | null },
  index: number,
): string {
  const title = requirement.title ? `标题「${requirement.title}」` : '标题不限'
  const reqTags = (requirement.tags ?? []).filter((tag) => tag.trim() !== '')
  const tagText = reqTags.length ? `标签 ${reqTags.join('、')}` : '标签不限'
  return `#${index + 1} ${title} · ${tagText}`
}

function periodText(schedule: TaskSchedule): string {
  if (schedule.kind !== 'periodic') return '一次性'
  const unit = schedule.unit ? (SCHEDULE_UNIT_LABELS[schedule.unit] ?? schedule.unit) : '小时'
  return `每 ${schedule.interval ?? 1} ${unit}`
}

/* ══════════════════════════════════════════════
   焦点模型：自绘光标覆盖分类 / 筛选 / 新建 / 卡片动作 / 翻页
   ══════════════════════════════════════════════ */

const focusedKey = ref<string | null>(null)

function taskPagerKeys(): string[] {
  const keys: string[] = []
  if (taskPage.value > 1) keys.push('pager:prev')
  if (taskPage.value < tasksPageCount.value) keys.push('pager:next')
  return keys
}

function schedulePagerKeys(): string[] {
  const keys: string[] = []
  if (schedulePage.value > 1) keys.push('pager:prev')
  if (schedulePage.value < schedulesPageCount.value) keys.push('pager:next')
  return keys
}

const focusRows = computed<string[][]>(() => {
  if (!auth.isSuperuser) return []
  const rows: string[][] = []
  rows.push(CATEGORIES.map((item) => `cat:${item.id}`))
  const toolbar = filterOptions.value.map((item) => `filter:${item.value}`)
  toolbar.push('new')
  rows.push(toolbar)
  if (category.value === 'tasks') {
    if (tasksState.value === 'error') {
      rows.push(['retry'])
    } else if (tasksState.value === 'ready') {
      for (const task of tasks.value) {
        const keys = taskActions(task).map((action) => `task:${action.kind}:${task.id}`)
        if (keys.length > 0) rows.push(keys)
      }
      if (tasksPageCount.value > 1) {
        const pager = taskPagerKeys()
        if (pager.length > 0) rows.push(pager)
      }
    }
  } else if (schedulesState.value === 'error') {
    rows.push(['retry'])
  } else if (schedulesState.value === 'ready') {
    for (const schedule of schedules.value) {
      const keys = scheduleActions(schedule).map((action) => `sched:${action.kind}:${schedule.id}`)
      if (keys.length > 0) rows.push(keys)
    }
    if (schedulesPageCount.value > 1) {
      const pager = schedulePagerKeys()
      if (pager.length > 0) rows.push(pager)
    }
  }
  return rows
})

function actionExists(key: string | null): boolean {
  if (!key) return false
  return focusRows.value.some((row) => row.includes(key))
}

function locateFocused(): { row: number; col: number } | null {
  const key = focusedKey.value
  if (!key) return null
  const rows = focusRows.value
  for (let row = 0; row < rows.length; row += 1) {
    const col = rows[row]!.indexOf(key)
    if (col >= 0) return { row, col }
  }
  return null
}

function dropNativeFocus(): void {
  const el = document.activeElement as HTMLElement | null
  if (!el || el === document.body) return
  focusShellRoot()
}

function nativeOwnsEnter(): boolean {
  const el = document.activeElement as HTMLElement | null
  if (!el || el === document.body) return false
  return el.matches('a[href], button, input, select, textarea, [role="button"], [role="link"]')
}

function hoverAction(key: string): void {
  if (anyModalOpen.value) return
  dropNativeFocus()
  focusedKey.value = key
}

function onControlFocus(key: string): void {
  if (anyModalOpen.value) return
  focusedKey.value = key
}

function onFieldFocus(): void {
  focusedKey.value = null
}

function clickAction(key: string): void {
  if (anyModalOpen.value) return
  focusedKey.value = key
  runAction(key)
}

function moveFocus(direction: 'up' | 'down' | 'left' | 'right'): boolean {
  dropNativeFocus()
  const rows = focusRows.value
  if (rows.length === 0) return false
  const pos = locateFocused()
  if (!pos) {
    const firstRow = rows[0]!
    const preferred = firstRow.findIndex((key) => key === `cat:${category.value}`)
    focusedKey.value = firstRow[preferred >= 0 ? preferred : 0] ?? null
    if (focusedKey.value) playSfx('move')
    return focusedKey.value !== null
  }
  let next: { row: number; col: number } | null = null
  if (direction === 'left' && pos.col > 0) next = { row: pos.row, col: pos.col - 1 }
  if (direction === 'right' && pos.col < rows[pos.row]!.length - 1) {
    next = { row: pos.row, col: pos.col + 1 }
  }
  if (direction === 'up' && pos.row > 0) {
    const prevRow = rows[pos.row - 1]!
    next = { row: pos.row - 1, col: Math.min(pos.col, prevRow.length - 1) }
  }
  if (direction === 'down' && pos.row < rows.length - 1) {
    const nextRow = rows[pos.row + 1]!
    next = { row: pos.row + 1, col: Math.min(pos.col, nextRow.length - 1) }
  }
  if (!next) return false
  const target = rows[next.row]?.[next.col] ?? null
  if (!target) return false
  focusedKey.value = target
  playSfx('move')
  return true
}

function restoreFocus(key: string | null): void {
  const target = key && actionExists(key) ? key : actionExists('new') ? 'new' : null
  focusedKey.value = target
  focusShellRoot()
}

function restoreAfterRemoval(removedKey: string | null, prevKeys: string[]): void {
  focusShellRoot()
  if (removedKey && actionExists(removedKey)) {
    focusedKey.value = removedKey
    return
  }
  const newKeys = focusRows.value.flat()
  if (newKeys.length === 0) {
    focusedKey.value = null
    return
  }
  const index = removedKey ? prevKeys.indexOf(removedKey) : -1
  const nextIndex = index >= 0 ? Math.min(index, newKeys.length - 1) : newKeys.length - 1
  focusedKey.value = newKeys[nextIndex] ?? null
}

function back(): void {
  playSfx('confirm')
  if (canGoBack.value) {
    goBack()
    return
  }
  void goTab('home')
}

/* ══════════════════════════════════════════════
   弹窗：发布/编辑表单、完成情况详情、取消/删除确认
   ══════════════════════════════════════════════ */

const formOpen = ref(false)
const formTarget = ref<FormTarget>('task')
const editingId = ref<string | null>(null)
const form = reactive<TaskFormState>(emptyTaskForm())
const formError = ref('')
const saving = ref(false)
const titleInput = ref<HTMLInputElement | null>(null)
const formEl = ref<HTMLFormElement | null>(null)

const detailTask = ref<Task | null>(null)
const detailCloseEl = ref<HTMLButtonElement | null>(null)
let detailSeq = 0

interface DetailPostEntry {
  id: string
  state: 'loading' | 'ready' | 'error'
  title: string
  error: string
}
const detailPosts = ref<DetailPostEntry[]>([])

type ConfirmKind = 'cancel-task' | 'delete-task' | 'delete-schedule'
interface ConfirmState {
  kind: ConfirmKind
  targetId: string
  title: string
  body: string
  confirmLabel: string
  returnKey: string
}
const confirmState = ref<ConfirmState | null>(null)
const confirmBusy = ref(false)
const confirmFocus = ref(0)
const confirmCancelEl = ref<HTMLButtonElement | null>(null)
const confirmOkEl = ref<HTMLButtonElement | null>(null)

const togglingId = ref<string | null>(null)

const modalReturnKey = ref<string | null>(null)

const anyModalOpen = computed(
  () => formOpen.value || detailTask.value !== null || confirmState.value !== null,
)

watch(anyModalOpen, (open) => {
  pageModalOpen.value = open
})

const formTitle = computed(() => {
  if (formTarget.value === 'task') return editingId.value ? '编辑任务' : '发布任务'
  const name = formTarget.value === 'once' ? '定时任务' : '周期任务'
  return editingId.value ? `编辑${name}` : `新建${name}`
})

const newLabel = computed(() => {
  if (category.value === 'tasks') return '发布任务'
  if (category.value === 'once') return '新建定时任务'
  return '新建周期任务'
})

const submitLabel = computed(() => {
  if (saving.value) return '保存中…'
  if (editingId.value) return '保存修改'
  return formTarget.value === 'task' ? '发布任务' : '创建排程'
})

const finiteCount = computed(() =>
  form.countMode === 'finite' ? parseCountText(form.countText) : null,
)

const canAddRequirement = computed(() => {
  if (form.requirements.length >= 50) return false
  if (form.countMode === 'unlimited') return true
  const count = finiteCount.value
  return count === null || form.requirements.length < count
})

const requirementLimitLabel = computed(() =>
  form.countMode === 'unlimited' ? '50' : String(finiteCount.value ?? 50),
)

function openFormModal(): void {
  formError.value = ''
  focusedKey.value = null
  formOpen.value = true
  playSfx('confirm')
  void nextTick(() => titleInput.value?.focus())
}

function openCreate(): void {
  formTarget.value = category.value === 'tasks' ? 'task' : category.value
  editingId.value = null
  Object.assign(form, emptyTaskForm())
  modalReturnKey.value = focusedKey.value ?? 'new'
  openFormModal()
}

function openEditTask(task: Task): void {
  formTarget.value = 'task'
  editingId.value = task.id
  Object.assign(form, formFromTask(task))
  modalReturnKey.value = `task:edit:${task.id}`
  openFormModal()
}

function openEditSchedule(schedule: TaskSchedule): void {
  formTarget.value = schedule.kind
  editingId.value = schedule.id
  Object.assign(form, formFromSchedule(schedule))
  modalReturnKey.value = `sched:edit:${schedule.id}`
  openFormModal()
}

function closeForm(): void {
  if (!formOpen.value || saving.value) return
  formOpen.value = false
  formError.value = ''
  restoreFocus(modalReturnKey.value)
}

function finishFormClose(returnKey: string): void {
  formOpen.value = false
  formError.value = ''
  modalReturnKey.value = returnKey
  restoreFocus(returnKey)
}

function openDetail(task: Task, returnKey: string): void {
  const seq = ++detailSeq
  detailTask.value = task
  detailPosts.value = (task.submitted_post_ids ?? []).map((id) => ({
    id,
    state: 'loading',
    title: '',
    error: '',
  }))
  modalReturnKey.value = returnKey
  focusedKey.value = null
  playSfx('confirm')
  void nextTick(() => detailCloseEl.value?.focus())
  for (const entry of detailPosts.value) {
    void (async () => {
      try {
        const post = await fetchPost(entry.id)
        if (seq !== detailSeq) return
        entry.state = 'ready'
        entry.title = post.title
      } catch (error) {
        if (seq !== detailSeq) return
        entry.state = 'error'
        entry.error = detailOf(error)
      }
    })()
  }
}

function closeDetail(): void {
  if (!detailTask.value) return
  const key = modalReturnKey.value
  detailSeq += 1
  detailTask.value = null
  detailPosts.value = []
  restoreFocus(key)
}

function openConfirm(state: ConfirmState): void {
  confirmState.value = state
  confirmBusy.value = false
  confirmFocus.value = 0
  focusedKey.value = null
  actionError.value = ''
  actionNote.value = ''
  playSfx('confirm')
  void nextTick(() => confirmCancelEl.value?.focus())
}

function closeConfirm(): void {
  if (!confirmState.value || confirmBusy.value) return
  const key = confirmState.value.returnKey
  confirmState.value = null
  confirmFocus.value = 0
  restoreFocus(key)
}

function askCancelTask(task: Task): void {
  openConfirm({
    kind: 'cancel-task',
    targetId: task.id,
    title: `取消任务「${task.title}」？`,
    body: task.status === 'in_progress'
      ? '接取者正在进行这条任务；取消后状态变为「已取消」，不可恢复。'
      : '任务当前为待接取；取消后状态变为「已取消」，不可恢复。',
    confirmLabel: '确认取消',
    returnKey: `task:cancel:${task.id}`,
  })
}

function askDeleteTask(task: Task): void {
  openConfirm({
    kind: 'delete-task',
    targetId: task.id,
    title: `删除任务「${task.title}」？`,
    body: '删除后不可恢复；仅「待接取」且不是由定时/周期任务生成的任务可删除。',
    confirmLabel: '确认删除',
    returnKey: `task:delete:${task.id}`,
  })
}

function askDeleteSchedule(schedule: TaskSchedule): void {
  openConfirm({
    kind: 'delete-schedule',
    targetId: schedule.id,
    title: `删除${schedule.kind === 'once' ? '定时任务' : '周期任务'}「${schedule.title}」？`,
    body: '仅未生成过任务的排程可删除；删除后不可恢复（已生成过任务的请改用停用）。',
    confirmLabel: '确认删除',
    returnKey: `sched:delete:${schedule.id}`,
  })
}

/* ══════════════════════════════════════════════
   写操作与列表就地更新
   ══════════════════════════════════════════════ */

function replaceTask(saved: Task): void {
  const index = tasks.value.findIndex((item) => item.id === saved.id)
  if (index < 0) return
  const next = tasks.value.slice()
  next[index] = saved
  tasks.value = next
  tasksState.value = next.length ? 'ready' : 'empty'
}

function removeTaskRow(id: string): void {
  tasks.value = tasks.value.filter((item) => item.id !== id)
  tasksTotal.value = Math.max(0, tasksTotal.value - 1)
  tasksState.value = tasks.value.length ? 'ready' : 'empty'
  if (tasks.value.length === 0 && taskPage.value > 1) {
    void loadTasks(taskPage.value - 1)
  }
}

function applyCancelledTask(saved: Task): void {
  const index = tasks.value.findIndex((item) => item.id === saved.id)
  if (index < 0) return
  const matches = taskFilter.value === 'all' || taskFilter.value === saved.status
  if (matches) {
    const next = tasks.value.slice()
    next[index] = saved
    tasks.value = next
    tasksState.value = next.length ? 'ready' : 'empty'
  } else {
    removeTaskRow(saved.id)
  }
}

function replaceSchedule(saved: TaskSchedule): void {
  const index = schedules.value.findIndex((item) => item.id === saved.id)
  if (index < 0) return
  const next = schedules.value.slice()
  next[index] = saved
  schedules.value = next
  schedulesState.value = next.length ? 'ready' : 'empty'
}

function removeScheduleRow(id: string): void {
  schedules.value = schedules.value.filter((item) => item.id !== id)
  schedulesTotal.value = Math.max(0, schedulesTotal.value - 1)
  schedulesState.value = schedules.value.length ? 'ready' : 'empty'
  if (schedules.value.length === 0 && schedulePage.value > 1) {
    void loadSchedules(schedulePage.value - 1)
  }
}

function applySavedSchedule(saved: TaskSchedule): void {
  const index = schedules.value.findIndex((item) => item.id === saved.id)
  if (index < 0) return
  const matches =
    scheduleFilter.value === 'all' ||
    (scheduleFilter.value === 'enabled' && saved.enabled) ||
    (scheduleFilter.value === 'disabled' && !saved.enabled)
  if (matches) {
    replaceSchedule(saved)
  } else {
    removeScheduleRow(saved.id)
  }
}

async function toggleSchedule(schedule: TaskSchedule): Promise<void> {
  if (togglingId.value === schedule.id) return
  togglingId.value = schedule.id
  actionError.value = ''
  actionNote.value = ''
  const prevKeys = focusRows.value.flat()
  const returnKey = focusedKey.value ?? `sched:toggle:${schedule.id}`
  try {
    const saved = await updateTaskSchedule(schedule.id, scheduleTogglePayload(schedule, !schedule.enabled))
    applySavedSchedule(saved)
    actionNote.value = `已${saved.enabled ? '启用' : '停用'}「${saved.title}」`
    if (focusedKey.value && !actionExists(focusedKey.value)) {
      restoreAfterRemoval(returnKey, prevKeys)
    }
  } catch (error) {
    actionError.value = detailOf(error)
  } finally {
    togglingId.value = null
  }
}

async function confirmAction(): Promise<void> {
  const state = confirmState.value
  if (!state || confirmBusy.value) return
  confirmBusy.value = true
  actionError.value = ''
  actionNote.value = ''
  const prevKeys = focusRows.value.flat()
  try {
    if (state.kind === 'delete-task') {
      const target = tasks.value.find((item) => item.id === state.targetId)
      await deleteTask(state.targetId)
      removeTaskRow(state.targetId)
      actionNote.value = target ? `已删除任务「${target.title}」` : '已删除任务'
    } else if (state.kind === 'cancel-task') {
      const saved = await cancelTask(state.targetId)
      applyCancelledTask(saved)
      actionNote.value = `已取消任务「${saved.title}」`
    } else {
      const target = schedules.value.find((item) => item.id === state.targetId)
      await deleteTaskSchedule(state.targetId)
      removeScheduleRow(state.targetId)
      actionNote.value = target ? `已删除排程「${target.title}」` : '已删除排程'
    }
    confirmState.value = null
    confirmFocus.value = 0
    confirmBusy.value = false
    restoreAfterRemoval(state.returnKey, prevKeys)
  } catch (error) {
    actionError.value = detailOf(error)
    confirmState.value = null
    confirmFocus.value = 0
    confirmBusy.value = false
    restoreAfterRemoval(state.returnKey, prevKeys)
  }
}

async function submitForm(): Promise<void> {
  if (saving.value) return
  formError.value = ''
  actionError.value = ''
  actionNote.value = ''

  const target = formTarget.value
  let taskPayload: TaskCreatePayload | null = null
  let schedulePayload: TaskScheduleCreatePayload | null = null

  if (target === 'task') {
    const built = buildTaskPayload(form)
    if (!built.ok) {
      formError.value = built.error
      return
    }
    taskPayload = built.payload
  } else {
    const built = buildSchedulePayload(target, form, {
      now: new Date(),
      editing: editingId.value !== null,
    })
    if (!built.ok) {
      formError.value = built.error
      return
    }
    schedulePayload = built.payload
  }

  saving.value = true
  try {
    if (target === 'task' && taskPayload) {
      const id = editingId.value
      if (id) {
        const saved = await updateTask(id, taskPayload)
        replaceTask(saved)
        actionNote.value = `已保存任务「${saved.title}」`
        finishFormClose(`task:edit:${id}`)
      } else {
        const saved = await createTask(taskPayload)
        actionNote.value = `已发布任务「${saved.title}」`
        finishFormClose('new')
        taskFilter.value = 'all'
        taskPage.value = 1
        await loadTasks(1)
      }
    } else if (schedulePayload) {
      const kind: ScheduleKind = target === 'periodic' ? 'periodic' : 'once'
      const label = kind === 'once' ? '定时任务' : '周期任务'
      const id = editingId.value
      if (id) {
        const saved = await updateTaskSchedule(id, schedulePayload)
        applySavedSchedule(saved)
        actionNote.value = `已保存${label}「${saved.title}」`
        finishFormClose(`sched:edit:${id}`)
      } else {
        const saved = await createTaskSchedule(schedulePayload)
        actionNote.value = `已创建${label}「${saved.title}」`
        finishFormClose('new')
        scheduleFilter.value = 'all'
        schedulePage.value = 1
        await loadSchedules(1)
      }
    }
  } catch (error) {
    const message = detailOf(error)
    if (formOpen.value) formError.value = message
    else actionError.value = message
  } finally {
    saving.value = false
  }
}

function onUnlimitedChange(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  form.countMode = checked ? 'unlimited' : 'finite'
}

function onCountInput(event: Event): void {
  form.countText = (event.target as HTMLInputElement).value
}

function onIntervalInput(event: Event): void {
  form.intervalText = (event.target as HTMLInputElement).value
}

function onUnitChange(event: Event): void {
  form.unit = (event.target as HTMLSelectElement).value as ScheduleUnit
}

async function addRequirement(): Promise<void> {
  if (!canAddRequirement.value) return
  form.requirements.push(emptyRequirement())
  playSfx('confirm')
  await nextTick()
  const inputs = formEl.value?.querySelectorAll<HTMLInputElement>('[data-testid="task-req-title"]')
  inputs?.[inputs.length - 1]?.focus()
}

async function removeRequirement(index: number): Promise<void> {
  if (index < 0 || index >= form.requirements.length) return
  form.requirements.splice(index, 1)
  await nextTick()
  const add = formEl.value?.querySelector<HTMLButtonElement>('[data-testid="task-req-add"]')
  if (add && !add.disabled) {
    add.focus()
    return
  }
  const titles = formEl.value?.querySelectorAll<HTMLInputElement>('[data-testid="task-req-title"]')
  const last = titles?.[titles.length - 1]
  if (last) {
    last.focus()
    return
  }
  titleInput.value?.focus()
}

/* ══════════════════════════════════════════════
   动作派发与按键
   ══════════════════════════════════════════════ */

function runAction(key: string): void {
  if (key.startsWith('cat:')) {
    selectCategory(key.slice(4) as Category)
    return
  }
  if (key.startsWith('filter:')) {
    setFilter(key.slice(7))
    return
  }
  if (key === 'new') {
    openCreate()
    return
  }
  if (key === 'retry') {
    retryCurrent()
    return
  }
  if (key === 'pager:prev') {
    void turnPage(-1)
    return
  }
  if (key === 'pager:next') {
    void turnPage(1)
    return
  }
  const parts = key.split(':')
  if (parts.length !== 3) return
  const [scope, action, id] = parts as [string, string, string]
  if (scope === 'task') {
    const task = tasks.value.find((item) => item.id === id)
    if (!task) return
    if (action === 'view') openDetail(task, key)
    else if (action === 'edit') openEditTask(task)
    else if (action === 'cancel') askCancelTask(task)
    else if (action === 'delete') askDeleteTask(task)
    return
  }
  if (scope === 'sched') {
    const schedule = schedules.value.find((item) => item.id === id)
    if (!schedule) return
    if (action === 'edit') openEditSchedule(schedule)
    else if (action === 'toggle') void toggleSchedule(schedule)
    else if (action === 'delete') askDeleteSchedule(schedule)
  }
}

function focusConfirmButton(index: number): void {
  confirmFocus.value = index
  dropNativeFocus()
  if (index === 0) confirmCancelEl.value?.focus()
  else confirmOkEl.value?.focus()
}

function onConfirmHover(index: number): void {
  confirmFocus.value = index
}

function formModalPad(a: PadAction): boolean {
  if (a === 'cancel') {
    if (!saving.value) closeForm()
    return true
  }
  return false
}

function detailModalPad(a: PadAction): boolean {
  if (a === 'cancel') {
    closeDetail()
    return true
  }
  return false
}

function confirmModalPad(a: PadAction): boolean {
  if (!confirmState.value) return false
  if (a === 'cancel' || a === 'back') {
    if (!confirmBusy.value) closeConfirm()
    return true
  }
  if (a === 'confirm') {
    if (nativeOwnsEnter()) return false
    if (confirmBusy.value) return true
    if (confirmFocus.value === 0) closeConfirm()
    else void confirmAction()
    return true
  }
  if (a === 'left' || a === 'right') {
    focusConfirmButton(confirmFocus.value === 0 ? 1 : 0)
    playSfx('move')
    return true
  }
  if (a === 'up' || a === 'down') return true
  return false
}

const off = onPad((a) => {
  if (formOpen.value) return formModalPad(a)
  if (detailTask.value) return detailModalPad(a)
  if (confirmState.value) return confirmModalPad(a)

  if (a === 'back') {
    back()
    return true
  }
  if (a === 'cancel') return false

  if (a === 'confirm') {
    if (nativeOwnsEnter()) return false
    const key = focusedKey.value
    if (!key || !actionExists(key)) return false
    runAction(key)
    return true
  }

  if (a === 'up' || a === 'down' || a === 'left' || a === 'right') {
    return moveFocus(a)
  }

  return false
})
onUnmounted(() => {
  off()
  stop()
  pageModalOpen.value = false
})

/* ══════════════════════════════════════════════
   启动加载（仅超管；身份异步到齐后补一次）
   ══════════════════════════════════════════════ */

let started = false

function start(): void {
  if (started) return
  started = true
  void loadTasks(1)
  void loadAssignableUsers()
  void loadGroupsOptions()
  void loadTagsOptions()
}

onMounted(() => {
  scrollScreenTop()
  if (auth.isSuperuser) start()
})

watch(
  () => auth.isSuperuser,
  (isSuper) => {
    if (isSuper) start()
  },
)

/* ══════════════════════════════════════════════
   模板用派生
   ══════════════════════════════════════════════ */

const detailStatusText = computed(() =>
  detailTask.value ? statusLabel(detailTask.value.status) : '',
)
</script>

<template>
  <div class="tasks-view" data-testid="tasks-page">
    <SceneHead title="任务板 · TASKS" :clock="clock">
      <span v-if="auth.isSuperuser" class="px">{{ summaryText }}</span>
    </SceneHead>

    <h1 class="page-title px px-36 px-display">任务板</h1>

    <div v-if="!auth.isSuperuser" class="state px" data-testid="tasks-denied">
      <p class="state-title">仅超管可见</p>
      <p class="state-hint hint">
        任务板用于发布、编辑与查看 AI 协作任务（任务 / 定时任务 / 周期任务），只有业务库超管账号能用。
      </p>
    </div>

    <template v-else>
      <div class="cat-row" role="group" aria-label="任务板分类">
        <button
          v-for="item in CATEGORIES"
          :key="item.id"
          type="button"
          class="cat-btn focusable"
          :class="{ on: category === item.id, 'is-focused': focusedKey === `cat:${item.id}` }"
          :data-testid="`tasks-cat-${item.id}`"
          :aria-pressed="category === item.id"
          @mouseenter="hoverAction(`cat:${item.id}`)"
          @focus="onControlFocus(`cat:${item.id}`)"
          @click="clickAction(`cat:${item.id}`)"
        >
          <span class="cat-en px">{{ item.en }}</span>
          <span class="cat-cn">{{ item.label }}</span>
        </button>
      </div>

      <div class="toolbar">
        <div class="filter-row" role="group" aria-label="筛选">
          <button
            v-for="item in filterOptions"
            :key="item.value"
            type="button"
            class="fchip focusable mini"
            :class="{
              on: currentFilter === item.value,
              'is-focused': focusedKey === `filter:${item.value}`,
            }"
            :data-testid="`filter-${item.value}`"
            :aria-pressed="currentFilter === item.value"
            @mouseenter="hoverAction(`filter:${item.value}`)"
            @focus="onControlFocus(`filter:${item.value}`)"
            @click="clickAction(`filter:${item.value}`)"
          >
            {{ item.label }}
          </button>
        </div>
        <button
          type="button"
          class="btn focusable primary"
          data-testid="tasks-new"
          :class="{ 'is-focused': focusedKey === 'new' }"
          @mouseenter="hoverAction('new')"
          @focus="onControlFocus('new')"
          @click="clickAction('new')"
        >
          ＋ {{ newLabel }}
        </button>
      </div>

      <p v-if="actionError" class="err" role="alert" data-testid="tasks-action-error">
        ✕ {{ actionError }}
      </p>
      <p v-else-if="actionNote" class="note" role="status" data-testid="tasks-action-note">
        ✓ {{ actionNote }}
      </p>

      <!-- 任务分类 -->
      <section v-if="category === 'tasks'" class="list-sec" data-testid="tasks-list">
        <div v-if="tasksState === 'loading'" class="state px" data-testid="tasks-loading">
          <span class="blink">▌</span> 读取任务 …
        </div>

        <div v-else-if="tasksState === 'error'" class="state px" data-testid="tasks-error">
          <p class="state-title">任务读取失败。</p>
          <p class="state-hint hint" data-testid="tasks-error-detail">{{ tasksError }}</p>
          <button
            type="button"
            class="btn focusable"
            data-testid="tasks-retry"
            :class="{ 'is-focused': focusedKey === 'retry' }"
            @mouseenter="hoverAction('retry')"
            @focus="onControlFocus('retry')"
            @click="clickAction('retry')"
          >
            重新读取
          </button>
        </div>

        <div v-else-if="tasksState === 'empty'" class="state px" data-testid="tasks-empty">
          <p class="state-title">还没有符合条件的任务。</p>
          <p class="state-hint hint">
            换一个筛选，或点「发布任务」创建普通任务；定时与周期排程到点也会在这里生成任务。
          </p>
        </div>

        <div v-else class="card-list" data-testid="tasks-cards">
          <article
            v-for="task in tasks"
            :key="task.id"
            class="card"
            data-testid="task-card"
            :data-task-id="task.id"
          >
            <div class="card-head">
              <h2 class="card-title">{{ task.title }}</h2>
              <span
                class="badge px"
                :class="`status-${task.status}`"
                data-testid="task-status"
                :data-status="task.status"
              >
                {{ statusLabel(task.status) }}
              </span>
            </div>

            <div class="card-meta px hint">
              <span>发布者：{{ publisherText(task) }}</span>
              <span>接取者：{{ claimerText(task) }}</span>
              <span>创建：{{ formatDateTime(task.created_at) }}</span>
              <span v-if="task.schedule_id">排程生成：{{ task.schedule_id }}</span>
            </div>

            <p class="card-desc read">{{ task.description }}</p>

            <div class="card-meta px hint">
              <span>指定文章：{{ postCountLabel(task.target_post_count) }}</span>
              <span>分组：{{ groupLabel(task.target_group_id, task.target_group_name) }}</span>
              <span>公共标签：{{ tagsLabel(task.target_tags) }}</span>
              <span>单篇要求：{{ (task.post_requirements ?? []).length }} 条</span>
              <span>可接取：{{ assigneesLabel(task.allowed_user_ids) }}</span>
            </div>

            <p v-if="task.progress" class="card-progress read">
              进度：{{ task.progress }}
            </p>
            <p v-if="(task.submitted_post_ids ?? []).length" class="card-progress read">
              已提交文章：{{ (task.submitted_post_ids ?? []).length }} 篇
            </p>

            <div class="card-actions">
              <button
                v-for="action in taskActions(task)"
                :key="action.kind"
                type="button"
                class="btn mini focusable"
                :class="{
                  danger: action.kind === 'delete' || action.kind === 'cancel',
                  'is-focused': focusedKey === `task:${action.kind}:${task.id}`,
                }"
                :data-testid="`task-${action.kind}`"
                :data-task-action="action.kind"
                @mouseenter="hoverAction(`task:${action.kind}:${task.id}`)"
                @focus="onControlFocus(`task:${action.kind}:${task.id}`)"
                @click="clickAction(`task:${action.kind}:${task.id}`)"
              >
                {{ action.label }}
              </button>
            </div>
          </article>
        </div>

        <nav
          v-if="tasksState === 'ready' && tasksPageCount > 1"
          class="pager px"
          aria-label="任务分页"
          data-testid="tasks-pager"
        >
          <button
            v-if="taskPage > 1"
            type="button"
            class="btn mini focusable"
            data-testid="tasks-page-prev"
            :class="{ 'is-focused': focusedKey === 'pager:prev' }"
            @mouseenter="hoverAction('pager:prev')"
            @focus="onControlFocus('pager:prev')"
            @click="clickAction('pager:prev')"
          >
            ◀ 上一页
          </button>
          <span class="pager-info" data-testid="tasks-page-info">
            PAGE {{ taskPage }} / {{ tasksPageCount }}
          </span>
          <button
            v-if="taskPage < tasksPageCount"
            type="button"
            class="btn mini focusable"
            data-testid="tasks-page-next"
            :class="{ 'is-focused': focusedKey === 'pager:next' }"
            @mouseenter="hoverAction('pager:next')"
            @focus="onControlFocus('pager:next')"
            @click="clickAction('pager:next')"
          >
            下一页 ▶
          </button>
        </nav>
      </section>

      <!-- 定时任务 / 周期任务 -->
      <section
        v-else
        class="list-sec"
        data-testid="schedules-list"
        :data-kind="scheduleKind"
      >
        <div v-if="schedulesState === 'loading'" class="state px" data-testid="schedules-loading">
          <span class="blink">▌</span> 读取{{ category === 'once' ? '定时任务' : '周期任务' }} …
        </div>

        <div v-else-if="schedulesState === 'error'" class="state px" data-testid="schedules-error">
          <p class="state-title">排程读取失败。</p>
          <p class="state-hint hint" data-testid="schedules-error-detail">{{ schedulesError }}</p>
          <button
            type="button"
            class="btn focusable"
            data-testid="schedules-retry"
            :class="{ 'is-focused': focusedKey === 'retry' }"
            @mouseenter="hoverAction('retry')"
            @focus="onControlFocus('retry')"
            @click="clickAction('retry')"
          >
            重新读取
          </button>
        </div>

        <div v-else-if="schedulesState === 'empty'" class="state px" data-testid="schedules-empty">
          <p class="state-title">
            还没有{{ category === 'once' ? '定时任务' : '周期任务' }}。
          </p>
          <p class="state-hint hint">
            点「{{ newLabel }}」创建一条排程；到点会按模板生成普通任务。
          </p>
        </div>

        <div v-else class="card-list" data-testid="schedules-cards">
          <article
            v-for="schedule in schedules"
            :key="schedule.id"
            class="card"
            data-testid="schedule-card"
            :data-schedule-id="schedule.id"
            :data-schedule-kind="schedule.kind"
          >
            <div class="card-head">
              <h2 class="card-title">{{ schedule.title }}</h2>
              <span class="badge px" data-testid="schedule-kind">
                {{ schedule.kind === 'once' ? '定时' : '周期' }}
              </span>
              <span
                class="badge px"
                :class="schedule.enabled ? 'status-open' : 'status-cancelled'"
                data-testid="schedule-state"
              >
                {{ schedule.enabled ? '启用中' : '已停用' }}
              </span>
              <span
                v-if="schedule.kind === 'once'"
                class="badge px"
                :class="scheduleTriggered(schedule) ? 'status-completed' : 'status-open'"
                data-testid="schedule-triggered"
              >
                {{ scheduleTriggered(schedule) ? '已触发' : '未触发' }}
              </span>
            </div>

            <div class="card-meta px hint">
              <span>创建者：{{ schedule.created_by_username || schedule.created_by }}</span>
              <span>创建：{{ formatDateTime(schedule.created_at) }}</span>
              <span>周期：{{ periodText(schedule) }}</span>
              <span v-if="schedule.kind === 'periodic'" data-testid="schedule-unique-state">
                唯一性：{{ schedule.unique ? '开' : '关' }}
              </span>
            </div>

            <p class="card-desc read">{{ schedule.description }}</p>

            <div class="card-meta px hint">
              <span>
                {{ schedule.kind === 'once' ? '触发时间' : '首次触发' }}：{{
                  formatDateTime(schedule.run_at)
                }}
              </span>
              <span>
                下次触发：<b class="px" data-testid="schedule-next-run">{{
                  formatDateTime(schedule.next_run_at)
                }}</b>
              </span>
              <span>
                上次触发：<b class="px" data-testid="schedule-last-run">{{
                  formatDateTime(schedule.last_run_at)
                }}</b>
              </span>
              <span>
                上次结果：<b class="px" data-testid="schedule-last-result">{{
                  scheduleResultLabel(schedule.last_result)
                }}</b>
              </span>
              <span v-if="schedule.last_task_id">上次任务：{{ schedule.last_task_id }}</span>
            </div>

            <div class="card-meta px hint">
              <span>指定文章：{{ postCountLabel(schedule.target_post_count) }}</span>
              <span>分组：{{ groupLabel(schedule.target_group_id) }}</span>
              <span>公共标签：{{ tagsLabel(schedule.target_tags) }}</span>
              <span>单篇要求：{{ (schedule.post_requirements ?? []).length }} 条</span>
              <span>可接取：{{ assigneesLabel(schedule.allowed_user_ids) }}</span>
            </div>

            <div class="card-actions">
              <button
                v-for="action in scheduleActions(schedule)"
                :key="action.kind"
                type="button"
                class="btn mini focusable"
                :class="{
                  danger: action.kind === 'delete',
                  'is-focused': focusedKey === `sched:${action.kind}:${schedule.id}`,
                }"
                :data-testid="`schedule-${action.kind}`"
                :data-schedule-action="action.kind"
                :disabled="action.kind === 'toggle' && togglingId === schedule.id"
                @mouseenter="hoverAction(`sched:${action.kind}:${schedule.id}`)"
                @focus="onControlFocus(`sched:${action.kind}:${schedule.id}`)"
                @click="clickAction(`sched:${action.kind}:${schedule.id}`)"
              >
                {{ action.kind === 'toggle' && togglingId === schedule.id ? '处理中…' : action.label }}
              </button>
            </div>
          </article>
        </div>

        <nav
          v-if="schedulesState === 'ready' && schedulesPageCount > 1"
          class="pager px"
          aria-label="排程分页"
          data-testid="schedules-pager"
        >
          <button
            v-if="schedulePage > 1"
            type="button"
            class="btn mini focusable"
            data-testid="schedules-page-prev"
            :class="{ 'is-focused': focusedKey === 'pager:prev' }"
            @mouseenter="hoverAction('pager:prev')"
            @focus="onControlFocus('pager:prev')"
            @click="clickAction('pager:prev')"
          >
            ◀ 上一页
          </button>
          <span class="pager-info" data-testid="schedules-page-info">
            PAGE {{ schedulePage }} / {{ schedulesPageCount }}
          </span>
          <button
            v-if="schedulePage < schedulesPageCount"
            type="button"
            class="btn mini focusable"
            data-testid="schedules-page-next"
            :class="{ 'is-focused': focusedKey === 'pager:next' }"
            @mouseenter="hoverAction('pager:next')"
            @focus="onControlFocus('pager:next')"
            @click="clickAction('pager:next')"
          >
            下一页 ▶
          </button>
        </nav>
      </section>
    </template>

    <!-- 发布 / 编辑表单（页内模态，原生表单焦点 + Tab 在框内循环） -->
    <div v-if="formOpen" class="modal-mask" data-testid="task-form-mask" @click.self="closeForm">
      <div
        class="modal-panel form-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="task-form-heading"
        data-focus-trap="cycle"
        data-testid="task-form-dialog"
      >
        <div class="modal-head">
          <h2 id="task-form-heading" class="panel-title">{{ formTitle }}</h2>
          <span class="px hint">{{ formTarget.toUpperCase() }}</span>
        </div>

        <form ref="formEl" class="form" data-testid="task-form" novalidate @submit.prevent="submitForm">
          <label class="field">
            <span class="field-cap">标题</span>
            <input
              ref="titleInput"
              v-model="form.title"
              class="input"
              data-testid="task-form-title"
              type="text"
              name="title"
              maxlength="200"
              required
              spellcheck="false"
              placeholder="任务标题（1–200 字）"
              @focus="onFieldFocus"
            />
          </label>

          <label class="field">
            <span class="field-cap">描述</span>
            <textarea
              v-model="form.description"
              class="input textarea"
              data-testid="task-form-description"
              name="description"
              rows="3"
              maxlength="5000"
              required
              placeholder="任务描述与完成要求（1–5000 字）"
              @focus="onFieldFocus"
            ></textarea>
          </label>

          <fieldset class="fieldset" data-testid="task-form-assignees">
            <legend class="field-cap">可接取用户（全不选 = 任意 AI 用户）</legend>
            <p v-if="assignableState === 'loading'" class="hint" data-testid="assignees-loading">
              读取可接取用户 …
            </p>
            <div v-else-if="assignableState === 'error'" class="inline-error">
              <p class="err" role="alert" data-testid="assignees-error">✕ {{ assignableError }}</p>
              <button
                type="button"
                class="btn mini focusable"
                data-testid="assignees-retry"
                @click="loadAssignableUsers"
              >
                重试
              </button>
            </div>
            <p v-else-if="assignableState === 'empty'" class="hint">
              当前没有启用中的 AI 用户可选（全不选 = 任意 AI 用户）。
            </p>
            <div v-else class="check-grid">
              <label v-for="user in assignableUsers" :key="user.id" class="check-item">
                <input
                  v-model="form.allowedUserIds"
                  type="checkbox"
                  data-testid="task-assignee"
                  :data-userid="user.id"
                  :value="user.id"
                  @focus="onFieldFocus"
                />
                <span>{{ user.display_name || user.username }}</span>
                <span class="hint px">@{{ user.username }}</span>
              </label>
            </div>
          </fieldset>

          <div class="field">
            <label class="field-cap" for="task-form-group-input">指定分组</label>
            <select
              id="task-form-group-input"
              v-model="form.targetGroupId"
              class="input"
              data-testid="task-form-group"
              name="target_group_id"
              @focus="onFieldFocus"
            >
              <option value="">不指定分组</option>
              <option v-for="group in groups" :key="group.id" :value="group.id">
                {{ group.name }}
              </option>
            </select>
          </div>
          <p v-if="groupsState === 'loading'" class="hint">分组读取中 …</p>
          <div v-else-if="groupsState === 'error'" class="inline-error">
            <p class="err" role="alert" data-testid="groups-error">✕ {{ groupsError }}</p>
            <button
              type="button"
              class="btn mini focusable"
              data-testid="groups-retry"
              @click="loadGroupsOptions"
            >
              重试
            </button>
          </div>

          <fieldset class="fieldset" data-testid="task-form-tags">
            <legend class="field-cap">公共标签（可选）</legend>
            <p v-if="tagsState === 'loading'" class="hint" data-testid="tags-loading">
              读取标签 …
            </p>
            <div v-else-if="tagsState === 'error'" class="inline-error">
              <p class="err" role="alert" data-testid="tags-error">✕ {{ tagsError }}</p>
              <button
                type="button"
                class="btn mini focusable"
                data-testid="tags-retry"
                @click="loadTagsOptions"
              >
                重试
              </button>
            </div>
            <p v-else-if="tagsState === 'empty'" class="hint">还没有可选标签。</p>
            <div v-else class="check-grid">
              <label v-for="tag in tagOptions" :key="tag" class="check-item">
                <input
                  v-model="form.targetTags"
                  type="checkbox"
                  data-testid="task-tag"
                  :data-tag="tag"
                  :value="tag"
                  @focus="onFieldFocus"
                />
                <span>{{ tag }}</span>
              </label>
            </div>
          </fieldset>

          <div class="field">
            <label class="field-cap" for="task-count-input">指定文章数量</label>
            <div class="count-row">
              <input
                id="task-count-input"
                class="input count-input"
                data-testid="task-count"
                type="number"
                name="target_post_count"
                min="0"
                max="10000"
                step="1"
                :value="form.countText"
                :disabled="form.countMode === 'unlimited'"
                aria-label="指定文章数量（0–10000）"
                @input="onCountInput"
                @focus="onFieldFocus"
              />
              <label class="check-item">
                <input
                  type="checkbox"
                  data-testid="task-count-unlimited"
                  :checked="form.countMode === 'unlimited'"
                  @change="onUnlimitedChange"
                  @focus="onFieldFocus"
                />
                <span>不限制（至少 1 篇，并满足全部单篇要求）</span>
              </label>
            </div>
          </div>

          <div class="fieldset" role="group" aria-label="单篇要求">
            <p class="field-cap">
              单篇要求（可选；最多 {{ requirementLimitLabel }} 条，有限数量时不超过指定文章数量）
            </p>
            <p v-if="!form.requirements.length" class="hint">暂无单篇要求。</p>
            <div
              v-for="(req, index) in form.requirements"
              :key="index"
              class="req-item"
              role="group"
              :aria-label="`单篇要求 ${index + 1}`"
              data-testid="task-req-item"
            >
              <div class="req-head">
                <span class="px hint">#{{ index + 1 }}</span>
                <button
                  type="button"
                  class="btn mini focusable danger"
                  data-testid="task-req-remove"
                  @click="removeRequirement(index)"
                >
                  移除
                </button>
              </div>
              <label class="field">
                <span class="field-cap">标题</span>
                <input
                  v-model="req.title"
                  class="input"
                  data-testid="task-req-title"
                  type="text"
                  maxlength="200"
                  spellcheck="false"
                  :aria-label="`第 ${index + 1} 条单篇要求标题`"
                  placeholder="可空：与提交文章标题完全一致"
                  @focus="onFieldFocus"
                />
              </label>
              <div v-if="tagOptions.length" class="tag-box">
                <label v-for="tag in tagOptions" :key="tag" class="check-item">
                  <input
                    v-model="req.tags"
                    type="checkbox"
                    data-testid="task-req-tag"
                    :data-tag="tag"
                    :value="tag"
                    @focus="onFieldFocus"
                  />
                  <span>{{ tag }}</span>
                </label>
              </div>
              <p v-else class="hint">暂无可选标签。</p>
            </div>
            <button
              type="button"
              class="btn mini focusable"
              data-testid="task-req-add"
              :disabled="!canAddRequirement"
              @click="addRequirement"
            >
              ＋ 添加单篇要求
            </button>
          </div>

          <template v-if="formTarget !== 'task'">
            <label class="field">
              <span class="field-cap">{{ formTarget === 'once' ? '触发时间' : '首次触发时间' }}</span>
              <input
                v-model="form.runAt"
                class="input"
                data-testid="schedule-run-at"
                type="datetime-local"
                name="run_at"
                step="60"
                @focus="onFieldFocus"
              />
            </label>

            <template v-if="formTarget === 'periodic'">
              <div class="field">
                <span class="field-cap">周期</span>
                <div class="count-row">
                  <span>每</span>
                  <input
                    class="input count-input"
                    data-testid="schedule-interval"
                    type="number"
                    name="interval"
                    min="1"
                    max="10000"
                    step="1"
                    :value="form.intervalText"
                    aria-label="周期间隔次数（1–10000）"
                    @input="onIntervalInput"
                    @focus="onFieldFocus"
                  />
                  <select
                    class="input unit-select"
                    data-testid="schedule-unit"
                    name="unit"
                    :value="form.unit"
                    aria-label="周期单位"
                    @change="onUnitChange"
                    @focus="onFieldFocus"
                  >
                    <option value="hour">小时</option>
                    <option value="day">天</option>
                    <option value="week">周</option>
                  </select>
                  <span>触发</span>
                </div>
              </div>
              <label class="check-item">
                <input
                  v-model="form.unique"
                  type="checkbox"
                  data-testid="schedule-unique"
                  name="unique"
                  @focus="onFieldFocus"
                />
                <span>唯一性：已有未完成（待接取 / 进行中）的同一排程任务时，到点仅跳过并推进下次时间</span>
              </label>
            </template>

            <label class="check-item">
              <input
                v-model="form.enabled"
                type="checkbox"
                data-testid="schedule-enabled"
                name="enabled"
                @focus="onFieldFocus"
              />
              <span>启用</span>
            </label>
          </template>

          <p v-if="formError" class="err" role="alert" data-testid="task-form-error">
            ✕ {{ formError }}
          </p>

          <div class="actions">
            <button
              type="submit"
              class="btn focusable primary"
              data-testid="task-form-submit"
              :disabled="saving"
            >
              {{ submitLabel }}
            </button>
            <button
              type="button"
              class="btn ghost focusable"
              data-testid="task-form-cancel"
              :disabled="saving"
              @click="closeForm"
            >
              取消
            </button>
          </div>
        </form>

        <div class="keys hint">TAB 切换字段 · ENTER 提交 · ESC 关闭</div>
      </div>
    </div>

    <!-- 完成情况详情（只读） -->
    <div
      v-if="detailTask"
      class="modal-mask"
      data-testid="task-detail-mask"
      @click.self="closeDetail"
    >
      <div
        class="modal-panel detail-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="task-detail-heading"
        data-testid="task-detail-dialog"
      >
        <div class="modal-head">
          <h2 id="task-detail-heading" class="panel-title">完成情况</h2>
          <span class="badge px" :class="`status-${detailTask.status}`" data-testid="task-detail-status">
            {{ detailStatusText }}
          </span>
          <button
            ref="detailCloseEl"
            type="button"
            class="btn mini focusable"
            data-testid="task-detail-close"
            @click="closeDetail"
          >
            关闭
          </button>
        </div>

        <div class="detail-body">
          <h3 class="detail-subtitle">{{ detailTask.title }}</h3>
          <dl class="detail-grid">
            <dt>发布者</dt>
            <dd>{{ publisherText(detailTask) }}</dd>
            <dt>接取者</dt>
            <dd data-testid="task-detail-claimer">{{ claimerText(detailTask) }}</dd>
            <dt>进度文本</dt>
            <dd class="progress-text" data-testid="task-detail-progress">
              {{ detailTask.progress || '（暂无进度）' }}
            </dd>
            <dt>指定文章</dt>
            <dd>{{ postCountLabel(detailTask.target_post_count) }}</dd>
            <dt>指定分组</dt>
            <dd>{{ groupLabel(detailTask.target_group_id, detailTask.target_group_name) }}</dd>
            <dt>公共标签</dt>
            <dd>{{ tagsLabel(detailTask.target_tags) }}</dd>
            <dt>可接取用户</dt>
            <dd>{{ assigneesLabel(detailTask.allowed_user_ids) }}</dd>
            <dt>排程来源</dt>
            <dd>{{ detailTask.schedule_id || '手动发布' }}</dd>
            <dt>创建时间</dt>
            <dd>{{ formatDateTime(detailTask.created_at) }}</dd>
            <dt>更新时间</dt>
            <dd>{{ formatDateTime(detailTask.updated_at) }}</dd>
            <template v-if="detailTask.claimed_at">
              <dt>接取时间</dt>
              <dd>{{ formatDateTime(detailTask.claimed_at) }}</dd>
            </template>
            <template v-if="detailTask.completed_at">
              <dt>完成时间</dt>
              <dd>{{ formatDateTime(detailTask.completed_at) }}</dd>
            </template>
            <template v-if="detailTask.cancelled_at">
              <dt>取消时间</dt>
              <dd>{{ formatDateTime(detailTask.cancelled_at) }}</dd>
            </template>
          </dl>

          <div class="detail-section">
            <h3 class="detail-subtitle">单篇要求</h3>
            <p v-if="!(detailTask.post_requirements ?? []).length" class="hint">无。</p>
            <ul v-else class="detail-list">
              <li
                v-for="(req, index) in detailTask.post_requirements ?? []"
                :key="index"
                data-testid="task-detail-requirement"
              >
                {{ requirementText(req, index) }}
              </li>
            </ul>
          </div>

          <div class="detail-section" data-testid="task-detail-submitted">
            <h3 class="detail-subtitle">提交文章</h3>
            <p v-if="!(detailTask.submitted_post_ids ?? []).length" class="hint" data-testid="task-detail-no-submitted">
              尚未提交文章。
            </p>
            <ul v-else class="detail-list">
              <li
                v-for="entry in detailPosts"
                :key="entry.id"
                class="submitted-item"
                data-testid="task-submitted-post"
              >
                <code class="px">{{ entry.id }}</code>
                <span class="submitted-title" data-testid="task-submitted-title">
                  <template v-if="entry.state === 'loading'">读取标题 …</template>
                  <template v-else-if="entry.state === 'ready'">《{{ entry.title }}》</template>
                  <template v-else>✕ 标题读取失败：{{ entry.error }}</template>
                </span>
              </li>
            </ul>
          </div>
        </div>

        <div class="keys hint">ESC 或点「关闭」退出 · 方向键 / PgUp / PgDn 滚动详情</div>
      </div>
    </div>

    <!-- 取消 / 删除二次确认（页内模态） -->
    <div
      v-if="confirmState"
      class="modal-mask"
      data-testid="task-confirm-mask"
      @click.self="closeConfirm"
    >
      <div
        class="modal-panel confirm-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="task-confirm-heading"
        data-focus-trap="cycle"
        data-testid="task-confirm-dialog"
      >
        <div class="modal-head">
          <h2 id="task-confirm-heading" class="panel-title" data-testid="task-confirm-title">
            {{ confirmState.title }}
          </h2>
        </div>
        <p class="confirm-body read" data-testid="task-confirm-body">{{ confirmState.body }}</p>
        <div class="actions">
          <button
            ref="confirmCancelEl"
            type="button"
            class="btn focusable"
            data-testid="task-confirm-cancel"
            :class="{ 'is-focused': confirmFocus === 0 }"
            :disabled="confirmBusy"
            @mouseenter="onConfirmHover(0)"
            @focus="confirmFocus = 0"
            @click="closeConfirm"
          >
            取消
          </button>
          <button
            ref="confirmOkEl"
            type="button"
            class="btn focusable danger"
            data-testid="task-confirm-ok"
            :class="{ 'is-focused': confirmFocus === 1 }"
            :disabled="confirmBusy"
            @mouseenter="onConfirmHover(1)"
            @focus="confirmFocus = 1"
            @click="confirmAction"
          >
            {{ confirmBusy ? '处理中…' : confirmState.confirmLabel }}
          </button>
        </div>
        <div class="keys hint">←→ 选择 · ENTER 确认 · ESC 取消</div>
      </div>
    </div>

    <div class="foot sticky-foot px hint">
      ↑↓←→ / WASD 移动 · ENTER 确认 · TAB 切页签 · Q 返回 · P / ESC 菜单
    </div>
  </div>
</template>

<style scoped>
.tasks-view {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 26px 16px;
}

.page-title {
  margin: 0;
}

.cat-row {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.cat-btn {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font: inherit;
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  color: var(--blue-700);
  padding: 5px 12px;
  cursor: pointer;
}

.cat-btn.on {
  background: var(--blue-200);
  border-color: var(--blue-600);
}

.cat-en {
  color: var(--ink-faint);
}

.cat-btn.on .cat-en {
  color: var(--blue-600);
}

.cat-cn {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 13px;
  font-weight: 700;
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.filter-row {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.fchip {
  font: inherit;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  background: var(--paper);
  border: 2px solid var(--blue-300);
  color: var(--blue-700);
  padding: 2px 9px;
  cursor: pointer;
}

.fchip:hover {
  border-color: var(--blue-500);
  background: var(--blue-100);
}

.fchip.on {
  background: var(--blue-500);
  border-color: var(--blue-600);
  color: var(--paper);
}

.btn {
  font: inherit;
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  color: var(--blue-700);
  padding: 6px 12px;
  cursor: pointer;
}

.btn.primary {
  background: var(--blue-500);
  border-color: var(--blue-600);
  color: var(--paper);
}

.btn.ghost {
  color: var(--ink-soft);
}

.btn.danger {
  color: var(--blue-700);
  border-color: var(--spark);
}

.btn.mini {
  padding: 3px 8px;
  border-width: var(--border-thin);
}

.btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.err,
.note {
  margin: 0;
  padding: 6px 10px;
  background: var(--blue-100);
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.err {
  border-left: 8px solid var(--spark);
  color: var(--blue-700);
}

.note {
  border-left: 8px solid var(--blue-500);
  color: var(--blue-700);
}

.list-sec {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: var(--border-frame) dashed var(--blue-400);
  min-height: 180px;
  padding: 18px;
  text-align: center;
}

.state-title {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 16px;
  margin: 0;
}

.state-hint {
  margin: 0;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 13px;
  line-height: 1.8;
  max-width: 58ch;
}

.card-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  padding: 12px 14px;
  min-width: 0;
}

.card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.card-title {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 16px;
  line-height: 1.45;
  margin: 0;
  overflow-wrap: anywhere;
}

.badge {
  border: var(--border-thin) solid var(--blue-400);
  background: var(--blue-100);
  color: var(--blue-700);
  padding: 1px 6px;
}

.badge.status-open {
  background: var(--blue-200);
}

.badge.status-in_progress {
  background: var(--blue-300);
}

.badge.status-completed {
  border-color: var(--blue-600);
  background: var(--blue-100);
}

.badge.status-cancelled {
  border-color: var(--spark);
  background: var(--paper);
  color: var(--ink-soft);
}

.card-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  font-size: 12px;
}

.card-meta b {
  font-weight: 400;
  color: var(--blue-700);
}

.card-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.75;
  color: var(--ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.card-progress {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--blue-700);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  border-top: var(--border-thin) solid var(--blue-200);
  padding-top: 8px;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 4px 0;
}

.pager-info {
  color: var(--ink-soft);
}

.foot {
  margin-top: auto;
  border-top: var(--border-thin) solid var(--blue-200);
  padding-top: 8px;
}

/* ── 页内模态 ── */
.modal-mask {
  position: fixed;
  inset: 0;
  z-index: 200;
  background: var(--veil-deep);
  display: grid;
  place-items: center;
  padding: 20px;
}

.modal-panel {
  width: min(760px, 100%);
  max-height: calc(100vh - 48px);
  overflow-y: auto;
  background: var(--paper);
  border: var(--border-frame) solid var(--edge);
  box-shadow:
    inset 1px 1px 0 0 var(--paper),
    inset -2px -2px 0 0 var(--blue-300);
  padding: 14px 16px 16px;
}

.confirm-panel {
  width: min(460px, 100%);
}

.detail-panel {
  width: min(720px, 100%);
}

.modal-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  border-bottom: var(--border-frame) solid var(--blue-300);
  padding-bottom: 8px;
  margin-bottom: 10px;
}

.panel-title {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 17px;
  margin: 0;
  color: var(--blue-700);
}

.modal-head .btn {
  margin-left: auto;
}

.form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-cap {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  color: var(--ink-soft);
}

.fieldset {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: var(--border-thin) solid var(--blue-200);
  padding: 8px 10px;
  margin: 0;
}

.fieldset > .field-cap {
  padding: 0;
}

.input {
  font: inherit;
  color: var(--ink);
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  padding: 6px 8px;
  min-width: 0;
}

.input:focus {
  outline: none;
  border-color: var(--blue-500);
  background: var(--blue-100);
}

.input:disabled {
  opacity: 0.5;
}

.textarea {
  resize: vertical;
  min-height: 76px;
  line-height: 1.7;
}

.count-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.count-input {
  flex: 0 0 110px;
}

.unit-select {
  flex: 0 0 110px;
}

.check-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
}

.tag-box {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  border: var(--border-thin) solid var(--blue-200);
  padding: 6px 8px;
}

.check-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 13px;
  color: var(--ink);
  line-height: 1.6;
}

.check-item input {
  accent-color: var(--blue-500);
}

.req-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: var(--border-thin) solid var(--blue-300);
  padding: 8px 10px;
  background: var(--blue-100);
}

.req-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.inline-error {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.keys {
  margin-top: 10px;
  text-align: center;
  font-size: 12px;
}

.confirm-body {
  margin: 0 0 12px;
  font-size: 14px;
  line-height: 1.8;
  color: var(--ink);
  overflow-wrap: anywhere;
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.detail-subtitle {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 15px;
  margin: 0;
  color: var(--blue-700);
  overflow-wrap: anywhere;
}

.detail-grid {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 4px 12px;
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
}

.detail-grid dt {
  color: var(--ink-soft);
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
}

.detail-grid dd {
  margin: 0;
  color: var(--ink);
  overflow-wrap: anywhere;
}

.progress-text {
  white-space: pre-wrap;
}

.detail-section {
  display: flex;
  flex-direction: column;
  gap: 4px;
  border-top: var(--border-thin) solid var(--blue-200);
  padding-top: 8px;
}

.detail-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.8;
  color: var(--ink);
}

.submitted-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  overflow-wrap: anywhere;
}

.submitted-title {
  color: var(--blue-700);
}

@media (max-width: 720px) {
  .tasks-view {
    padding: 14px 14px 12px;
  }

  .detail-grid {
    grid-template-columns: 1fr;
  }
}
</style>
