<script setup lang="ts">
/**
 * TASKS 场景：任务板（路由 `/tasks`，仅业务库超管可见的第五个页签）
 *
 * 交互与文章列表（`PostListView.vue`）同款：
 * - URL 是唯一真相：`/tasks?cat=tasks|once|periodic&status=...&page=N`（默认值省略；
 *   非法值归一 replace、用户动作 push、切分类/筛选回第 1 页、越界页码收敛末页）。
 * - 每页条数按视口可用高度自适应（`adaptivePageSize`：列数 × 整行数）；列表页一屏内放下
 *   标题/分类/筛选/工具栏/2 列紧凑卡片栅格/固定翻页条，不产生纵向滚动。
 * - 键盘：分类/筛选/新建与卡片栅格共用方向键（WASD 同义）移动；栅格按视觉相邻走
 *   （`spatialIndex`）；PgUp/PgDn 翻页、J 跳页、Enter 查看/触发；ESC 基础态交还外壳、
 *   模态态关闭模态、跳页框内只关框；输入框全部原生焦点。
 * - 卡片定高（`TASK_CARD_HEIGHT`）紧凑展示，长标题/描述/指标单行截断；任务与排程都可
 *   打开完整详情弹窗（弹窗内可滚动），弹窗内提供对应动作按钮供纯键盘完成全部操作。
 *
 * 其余口径沿用 task-3：未登录走守卫；非超管直访只渲染「仅超管可见」且不发任务接口；
 * 列表与表单选项四态显式、后端错误原文展示；表单校验与 payload 拼装在 `tasksModel.ts`。
 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { createGroup, fetchGroups } from '@/api/groups'
import { fetchPost } from '@/api/posts'
import { createTag, fetchTags } from '@/api/tags'
import { groupsResource, tagsResource } from '@/api/resources'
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
  type TaskScheduleListStatus,
  type TaskStatus,
} from '@/api/tasks'
import type { Group, Tag } from '@/api/types'
import { motionEnabled } from '@/config/prefs'
import { focusShellRoot } from '@/input'
import { spatialIndex, useFocusGroup } from '@/input/focus'
import { onPad, type PadAction } from '@/input/pad'
import { pageModalOpen } from '@/input/scopes'
import { playSfx } from '@/input/sfx'
import SceneHead from '@/machine/SceneHead.vue'
import { useStatusBar } from '@/scene/clock'
import { canGoBack, goBack, goTab } from '@/scene/nav'
import { scrollScreenTop } from '@/scene/screen'
import { focusTabs } from '@/scene/tabs'
import { useAuthStore } from '@/stores/auth'
import {
  adaptivePageSize,
  buildSchedulePayload,
  buildTaskPayload,
  detailOf,
  emptyRequirement,
  emptyTaskForm,
  formFromSchedule,
  formFromTask,
  formatDateTime,
  jumpPageTarget,
  normalizeTagList,
  parseCountText,
  parseTaskListQuery,
  scheduleResultLabel,
  scheduleActionKinds,
  type ScheduleActionKind,
  scheduleState,
  scheduleTogglePayload,
  SCHEDULE_STATE_LABELS,
  SCHEDULE_UNIT_LABELS,
  TASK_STATUS_LABELS,
  taskListPageCount,
  taskListQueryParams,
  taskListStatusFor,
  type TaskFormState,
  type TaskListCat,
  type TaskListStatus,
} from '@/views/tasksModel'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const { clock, stop } = useStatusBar()

type Category = TaskListCat
type FormTarget = 'task' | ScheduleKind
type ListState = 'loading' | 'ready' | 'empty' | 'error'
type OptionState = 'loading' | 'ready' | 'empty' | 'error'
type Zone = 0 | 1 | 2
type TaskFilterValue = TaskListStatus

const CATEGORIES: { id: Category; label: string; en: string }[] = [
  { id: 'tasks', label: '任务', en: 'TASKS' },
  { id: 'once', label: '定时任务', en: 'ONCE' },
  { id: 'periodic', label: '周期任务', en: 'PERIODIC' },
]

const TASK_FILTERS: { value: TaskFilterValue; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'open', label: '待接取' },
  { value: 'in_progress', label: '进行中' },
  { value: 'completed', label: '已完成' },
  { value: 'cancelled', label: '已取消' },
]

const ONCE_FILTERS: { value: TaskFilterValue; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'enabled', label: '启用中' },
  { value: 'published', label: '已发布' },
  { value: 'disabled', label: '已停用' },
]

const PERIODIC_FILTERS: { value: TaskFilterValue; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'enabled', label: '启用中' },
  { value: 'disabled', label: '已停用' },
]

/* ══════════════════════════════════════════════
   URL 唯一真相
   ══════════════════════════════════════════════ */

const listQuery = computed(() => parseTaskListQuery(route.query))
const category = computed<Category>(() => listQuery.value.cat)
const currentFilter = computed<TaskFilterValue>(() => listQuery.value.status)
const pageNumber = computed(() => listQuery.value.page)
const scheduleKind = computed<ScheduleKind>(() =>
  category.value === 'periodic' ? 'periodic' : 'once',
)
const filterOptions = computed(() =>
  category.value === 'tasks'
    ? TASK_FILTERS
    : category.value === 'once'
      ? ONCE_FILTERS
      : PERIODIC_FILTERS,
)

function routeQueryFor(next: {
  cat?: Category
  status?: TaskListStatus
  page?: number
}): Record<string, string> {
  const cat = next.cat ?? category.value
  const fallbackStatus = next.cat && next.cat !== category.value ? 'all' : currentFilter.value
  const status = taskListStatusFor(cat, next.status ?? fallbackStatus)
  const page = next.page ?? pageNumber.value
  const query: Record<string, string> = {}
  for (const [key, value] of Object.entries(route.query)) {
    if (key === 'cat' || key === 'status' || key === 'page') continue
    if (typeof value === 'string') query[key] = value
  }
  return { ...query, ...taskListQueryParams(cat, status, page) }
}

function pushView(next: { cat?: Category; status?: TaskListStatus; page?: number }): void {
  void router.push({ name: 'tasks', query: routeQueryFor(next) })
}

function replaceView(next: { cat?: Category; status?: TaskListStatus; page?: number }): void {
  void router.replace({ name: 'tasks', query: routeQueryFor(next) })
}

/** 无效/显式默认 query 归一（replace，不叠历史）；返回 true 表示等路由更新后再加载 */
function normalizeQuery(): boolean {
  if (!listQuery.value.needsNormalize) return false
  replaceView({})
  return true
}

/* ══════════════════════════════════════════════
   列表状态 + 自适应每页条数
   ══════════════════════════════════════════════ */

const tasks = ref<Task[]>([])
const tasksTotal = ref(0)
const tasksState = ref<ListState>('loading')
const tasksError = ref('')

const schedules = ref<TaskSchedule[]>([])
const schedulesTotal = ref(0)
const schedulesState = ref<ListState>('loading')
const schedulesError = ref('')

const actionError = ref('')
const actionNote = ref('')

const listArea = ref<HTMLElement | null>(null)
const columns = ref(2)
const pageSize = ref(0)
const ready = ref(false)
let resizeObserver: ResizeObserver | null = null
let measureTimer: number | null = null
let viewSeq = 0

const activeTotal = computed(() => (category.value === 'tasks' ? tasksTotal.value : schedulesTotal.value))
const activeState = computed<ListState>(() =>
  category.value === 'tasks' ? tasksState.value : schedulesState.value,
)
const pageCount = computed(() => taskListPageCount(activeTotal.value, pageSize.value))
const displayPage = computed(() => Math.min(Math.max(1, pageNumber.value), pageCount.value))
const gridCount = computed(() => {
  if (activeState.value === 'error') return 1
  if (activeState.value !== 'ready') return 0
  return category.value === 'tasks' ? tasks.value.length : schedules.value.length
})
const rangeText = computed(() => {
  const total = activeTotal.value
  if (!total || pageSize.value <= 0) return '0 / 0'
  const start = (displayPage.value - 1) * pageSize.value + 1
  const end = Math.min(total, start + pageSize.value - 1)
  return `${start}-${end} / ${total}`
})

const toolbarCount = computed(() => filterOptions.value.length + 1)

function measureLayout(): boolean {
  // 视口尺寸切换的瞬间 CSS `vh` / 布局可能还没结算：此时量到的可用高度是旧的，跳过等下一轮
  if (typeof window !== 'undefined' && typeof document !== 'undefined') {
    const app = document.querySelector<HTMLElement>('.app')
    if (app && Math.abs(app.clientHeight - window.innerHeight) > 4) return false
  }
  const narrow =
    typeof window !== 'undefined' && window.matchMedia('(max-width: 760px)').matches === true
  const nextColumns = narrow ? 1 : 2
  if (columns.value !== nextColumns) columns.value = nextColumns
  const height = listArea.value?.clientHeight ?? 0
  const nextSize = adaptivePageSize(height, nextColumns)
  if (pageSize.value === nextSize) return false
  pageSize.value = nextSize
  return true
}

function scheduleMeasure(): void {
  if (!ready.value || !auth.isSuperuser) return
  if (measureTimer) window.clearTimeout(measureTimer)
  measureTimer = window.setTimeout(() => {
    measureTimer = null
    measureLayout()
  }, 80)
}

function onWindowResize(): void {
  scheduleMeasure()
}

/* ══════════════════════════════════════════════
   读取（URL 驱动）
   ══════════════════════════════════════════════ */

async function loadCurrent(seq: number): Promise<void> {
  const snapshot = listQuery.value
  const cat = snapshot.cat
  const limit = Math.max(1, pageSize.value)
  const offset = (snapshot.page - 1) * limit

  if (cat === 'tasks') {
    tasksState.value = 'loading'
    tasksError.value = ''
    try {
      const res = await fetchTasks({
        scope: 'all',
        status: snapshot.status === 'all' ? undefined : (snapshot.status as TaskStatus),
        limit,
        offset,
      })
      if (seq !== viewSeq) return
      const items = res.items ?? []
      const total = res.total ?? 0
      const pages = taskListPageCount(total, limit)
      if (snapshot.page > pages) {
        replaceView({ cat: 'tasks', status: snapshot.status, page: pages })
        return
      }
      tasks.value = items
      tasksTotal.value = total
      tasksState.value = items.length ? 'ready' : 'empty'
      clampGridFocus()
    } catch (error) {
      if (seq !== viewSeq) return
      tasks.value = []
      tasksTotal.value = 0
      tasksError.value = detailOf(error)
      tasksState.value = 'error'
      clampGridFocus()
    }
    return
  }

  schedulesState.value = 'loading'
  schedulesError.value = ''
  try {
    const res = await fetchTaskSchedules({
      kind: cat,
      status:
        snapshot.status === 'all'
          ? undefined
          : (snapshot.status as TaskScheduleListStatus),
      limit,
      offset,
    })
    if (seq !== viewSeq) return
    const items = res.items ?? []
    const total = res.total ?? 0
    const pages = taskListPageCount(total, limit)
    if (snapshot.page > pages) {
      replaceView({ cat, status: snapshot.status, page: pages })
      return
    }
    schedules.value = items
    schedulesTotal.value = total
    schedulesState.value = items.length ? 'ready' : 'empty'
    clampGridFocus()
  } catch (error) {
    if (seq !== viewSeq) return
    schedules.value = []
    schedulesTotal.value = 0
    schedulesError.value = detailOf(error)
    schedulesState.value = 'error'
    clampGridFocus()
  }
}

function syncAndLoad(): void {
  if (!auth.isSuperuser || pageSize.value <= 0) return
  const seq = ++viewSeq
  if (normalizeQuery()) return
  void loadCurrent(seq)
}

function retryCurrent(): void {
  actionError.value = ''
  syncAndLoad()
}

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

let groupsLoadSeq = 0
let tagsLoadSeq = 0

async function loadGroupsOptions(): Promise<void> {
  const seq = ++groupsLoadSeq
  groupsState.value = 'loading'
  groupsError.value = ''
  try {
    const list = await fetchGroups()
    if (seq !== groupsLoadSeq) return
    groups.value = list ?? []
    groupsState.value = groups.value.length ? 'ready' : 'empty'
  } catch (error) {
    if (seq !== groupsLoadSeq) return
    groups.value = []
    groupsError.value = detailOf(error)
    groupsState.value = 'error'
  }
}

async function loadTagsOptions(): Promise<void> {
  const seq = ++tagsLoadSeq
  tagsState.value = 'loading'
  tagsError.value = ''
  try {
    const list = await fetchTags()
    if (seq !== tagsLoadSeq) return
    tags.value = list ?? []
    tagsState.value = tags.value.length ? 'ready' : 'empty'
  } catch (error) {
    if (seq !== tagsLoadSeq) return
    tags.value = []
    tagsError.value = detailOf(error)
    tagsState.value = 'error'
  }
}

let optionsLoaded = false

function ensureOptions(): void {
  if (optionsLoaded) return
  optionsLoaded = true
  void loadAssignableUsers()
  void loadGroupsOptions()
  void loadTagsOptions()
}

/* ══════════════════════════════════════════════
   卡片动作定义与文案
   ══════════════════════════════════════════════ */

interface ActionDef {
  kind: 'view' | 'edit' | 'cancel' | 'delete'
  label: string
}

interface ScheduleActionDef {
  kind: ScheduleActionKind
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

function scheduleActions(schedule: TaskSchedule): ScheduleActionDef[] {
  return scheduleActionKinds(schedule).map((kind) => ({
    kind,
    label:
      kind === 'toggle'
        ? schedule.enabled
          ? '停用'
          : '启用'
        : kind === 'view'
          ? '查看'
          : kind === 'edit'
            ? '编辑'
            : '删除',
  }))
}

function scheduleStateClass(schedule: TaskSchedule): string {
  const state = scheduleState(schedule)
  if (state === 'enabled') return 'status-open'
  if (state === 'published') return 'status-completed'
  return 'status-cancelled'
}

function taskDetailActions(task: Task): { kind: 'edit' | 'cancel' | 'delete'; label: string }[] {
  const list: { kind: 'edit' | 'cancel' | 'delete'; label: string }[] = []
  for (const action of taskActions(task)) {
    if (action.kind !== 'view') list.push({ kind: action.kind, label: action.label })
  }
  return list
}

function scheduleDetailActions(
  schedule: TaskSchedule,
): { kind: 'edit' | 'toggle' | 'delete'; label: string }[] {
  const list: { kind: 'edit' | 'toggle' | 'delete'; label: string }[] = []
  for (const action of scheduleActions(schedule)) {
    if (action.kind !== 'view') list.push({ kind: action.kind, label: action.label })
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
   键盘焦点：分类行 / 筛选+新建行 / 卡片栅格
   ══════════════════════════════════════════════ */

const ZONE_CAT = 0
const ZONE_TOOL = 1
const ZONE_GRID = 2

const zone = ref<Zone>(ZONE_GRID)
const catIdx = ref(0)
const toolIdx = ref(0)
const gridFocus = useFocusGroup({ initial: 0 })

interface ReturnTarget {
  zone: Zone
  index: number
}
const returnFocus = ref<ReturnTarget>({ zone: ZONE_GRID, index: 0 })

function clampGridFocus(preferred?: number): void {
  const n = gridCount.value
  if (n <= 0) return
  const wanted = preferred ?? gridFocus.index.value
  const next = Math.min(Math.max(0, wanted), n - 1)
  if (next !== gridFocus.index.value) gridFocus.set(next, true)
}

function syncIndicesFromQuery(): void {
  const ci = CATEGORIES.findIndex((item) => item.id === category.value)
  if (ci >= 0) catIdx.value = ci
  const ti = filterOptions.value.findIndex((item) => item.value === currentFilter.value)
  if (ti >= 0) toolIdx.value = ti
  if (toolIdx.value >= toolbarCount.value) toolIdx.value = Math.max(0, toolbarCount.value - 1)
  gridFocus.set(0, true)
  clampGridFocus()
}

function currentReturn(): ReturnTarget {
  if (zone.value === ZONE_CAT) return { zone: ZONE_CAT, index: catIdx.value }
  if (zone.value === ZONE_TOOL) return { zone: ZONE_TOOL, index: toolIdx.value }
  return { zone: ZONE_GRID, index: gridFocus.index.value }
}

function restoreReturn(): void {
  const target = returnFocus.value
  if (target.zone === ZONE_CAT) {
    zone.value = ZONE_CAT
    catIdx.value = Math.min(Math.max(0, target.index), CATEGORIES.length - 1)
  } else if (target.zone === ZONE_TOOL) {
    zone.value = ZONE_TOOL
    toolIdx.value = Math.min(Math.max(0, target.index), Math.max(0, toolbarCount.value - 1))
  } else {
    zone.value = ZONE_GRID
    clampGridFocus(target.index)
  }
  focusShellRoot()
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

function hoverCat(i: number): void {
  if (anyModalOpen.value) return
  dropNativeFocus()
  zone.value = ZONE_CAT
  catIdx.value = i
}

function hoverTool(i: number): void {
  if (anyModalOpen.value) return
  dropNativeFocus()
  zone.value = ZONE_TOOL
  toolIdx.value = i
}

function hoverCard(i: number): void {
  if (anyModalOpen.value) return
  dropNativeFocus()
  zone.value = ZONE_GRID
  gridFocus.hover(i)
}

function hoverRetry(): void {
  if (anyModalOpen.value) return
  dropNativeFocus()
  zone.value = ZONE_GRID
  gridFocus.hover(0)
}

function clickCat(i: number): void {
  hoverCat(i)
  const item = CATEGORIES[i]
  if (item) selectCategory(item.id)
}

function clickTool(i: number): void {
  hoverTool(i)
  activateTool(i)
}

function clickRetry(): void {
  hoverRetry()
  retryCurrent()
}

function clickTaskCard(task: Task, i: number): void {
  if (anyModalOpen.value) return
  hoverCard(i)
  openDetailTask(task, i)
}

function clickTaskAction(task: Task, kind: ActionDef['kind'], i: number): void {
  if (anyModalOpen.value) return
  hoverCard(i)
  performTaskAction(task, kind, i)
}

function clickScheduleCard(schedule: TaskSchedule, i: number): void {
  if (anyModalOpen.value) return
  hoverCard(i)
  openDetailSchedule(schedule, i)
}

function clickScheduleAction(schedule: TaskSchedule, kind: ScheduleActionDef['kind'], i: number): void {
  if (anyModalOpen.value) return
  hoverCard(i)
  performScheduleAction(schedule, kind, i)
}

function activateTool(index: number): boolean {
  const option = filterOptions.value[index]
  if (option) {
    selectFilter(option.value)
    return true
  }
  if (index === filterOptions.value.length) {
    openCreate()
    return true
  }
  return false
}

function activateFocused(): boolean {
  if (zone.value === ZONE_CAT) {
    const item = CATEGORIES[catIdx.value]
    if (!item) return false
    selectCategory(item.id)
    return true
  }
  if (zone.value === ZONE_TOOL) {
    if (toolIdx.value < 0 || toolIdx.value >= toolbarCount.value) return false
    return activateTool(toolIdx.value)
  }
  if (activeState.value === 'error') {
    retryCurrent()
    return true
  }
  if (activeState.value !== 'ready') return false
  if (category.value === 'tasks') {
    const task = tasks.value[gridFocus.index.value]
    if (!task) return false
    openDetailTask(task, gridFocus.index.value)
    return true
  }
  const schedule = schedules.value[gridFocus.index.value]
  if (!schedule) return false
  openDetailSchedule(schedule, gridFocus.index.value)
  return true
}

function moveFocus(dir: 'up' | 'down' | 'left' | 'right'): boolean {
  dropNativeFocus()
  if (zone.value === ZONE_CAT) {
    if (dir === 'up') {
      focusTabs()
      return true
    }
    if (dir === 'down') {
      zone.value = ZONE_TOOL
      playSfx('move')
      return true
    }
    const next = catIdx.value + (dir === 'left' ? -1 : 1)
    if (next < 0 || next >= CATEGORIES.length) return false
    catIdx.value = next
    playSfx('move')
    return true
  }
  if (zone.value === ZONE_TOOL) {
    if (dir === 'up') {
      zone.value = ZONE_CAT
      playSfx('move')
      return true
    }
    if (dir === 'down') {
      zone.value = ZONE_GRID
      clampGridFocus(0)
      playSfx('move')
      return true
    }
    const next = toolIdx.value + (dir === 'left' ? -1 : 1)
    if (next < 0 || next >= toolbarCount.value) return false
    toolIdx.value = next
    playSfx('move')
    return true
  }

  const n = gridCount.value
  if (dir === 'up') {
    const next = spatialIndex(gridFocus.index.value, 'up', columns.value, n)
    if (next === null) {
      zone.value = ZONE_TOOL
      playSfx('move')
      return true
    }
    gridFocus.set(next)
    return true
  }
  const next = spatialIndex(gridFocus.index.value, dir, columns.value, n)
  if (next === null) return false
  gridFocus.set(next)
  return true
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
   翻页 / 跳页（对齐文章列表）
   ══════════════════════════════════════════════ */

const turnDir = ref<'' | 'next' | 'prev'>('')
const bumping = ref(false)
let turnTimer: number | null = null
let bumpTimer: number | null = null

function animateTurn(dir: 1 | -1): void {
  if (!motionEnabled.value) return
  turnDir.value = dir > 0 ? 'next' : 'prev'
  if (turnTimer) window.clearTimeout(turnTimer)
  turnTimer = window.setTimeout(() => (turnDir.value = ''), 300)
}

function bump(): void {
  bumping.value = true
  if (bumpTimer) window.clearTimeout(bumpTimer)
  bumpTimer = window.setTimeout(() => (bumping.value = false), 380)
}

function goToPage(target: number, dir: 1 | -1): void {
  if (target < 1 || target > pageCount.value) {
    bump()
    return
  }
  if (target === pageNumber.value && target === displayPage.value) return
  playSfx('transition')
  gridFocus.set(0, true)
  pushView({ page: target })
  animateTurn(dir)
}

function turn(dir: 1 | -1): void {
  const target = displayPage.value + dir
  if (target < 1 || target > pageCount.value) {
    bump()
    return
  }
  goToPage(target, dir)
}

function goPageNumber(n: number): void {
  goToPage(n, n > displayPage.value ? 1 : -1)
}

const jumpOpen = ref(false)
const jumpValue = ref('1')
const jumpEl = ref<HTMLInputElement | null>(null)

function openJump(): void {
  if (jumpOpen.value) {
    jumpEl.value?.focus()
    jumpEl.value?.select()
    return
  }
  jumpOpen.value = true
  jumpValue.value = String(displayPage.value)
  playSfx('confirm')
  void nextTick(() => {
    jumpEl.value?.focus()
    jumpEl.value?.select()
  })
}

function closeJump(): void {
  jumpOpen.value = false
}

function submitJump(): void {
  const target = jumpPageTarget(jumpValue.value, pageCount.value)
  closeJump()
  if (target === null) {
    bump()
    return
  }
  if (target === pageNumber.value) return
  goToPage(target, target >= displayPage.value ? 1 : -1)
}

/* ══════════════════════════════════════════════
   动作：切分类 / 切筛选 / 增删改
   ══════════════════════════════════════════════ */

function selectCategory(next: Category): void {
  if (next === category.value) {
    if (activeState.value === 'error') retryCurrent()
    return
  }
  playSfx('confirm')
  actionError.value = ''
  actionNote.value = ''
  closeJump()
  pushView({ cat: next, status: 'all', page: 1 })
}

function selectFilter(next: TaskFilterValue): void {
  if (next === currentFilter.value) {
    if (activeState.value === 'error') retryCurrent()
    return
  }
  playSfx('confirm')
  actionError.value = ''
  actionNote.value = ''
  closeJump()
  pushView({ status: next, page: 1 })
}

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
}

function applyCancelledTask(saved: Task): void {
  const index = tasks.value.findIndex((item) => item.id === saved.id)
  if (index < 0) return
  const matches = currentFilter.value === 'all' || currentFilter.value === saved.status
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
}

function scheduleMatchesFilter(schedule: TaskSchedule): boolean {
  if (currentFilter.value === 'all') return true
  return scheduleState(schedule) === currentFilter.value
}

function applySavedSchedule(saved: TaskSchedule): void {
  if (scheduleMatchesFilter(saved)) replaceSchedule(saved)
  else removeScheduleRow(saved.id)
}

/** 列表就地变更后的收敛：焦点夹回有效范围；当前页越界时 replace 到末页（返回是否已交给路由重拉） */
function afterListMutation(): boolean {
  clampGridFocus()
  const pages = pageCount.value
  if (pageNumber.value > pages) {
    replaceView({ page: pages })
    return true
  }
  return false
}

async function toggleSchedule(schedule: TaskSchedule, index: number): Promise<void> {
  if (togglingId.value === schedule.id) return
  actionError.value = ''
  actionNote.value = ''
  returnFocus.value = { zone: ZONE_GRID, index }
  const enablingOnce =
    schedule.kind === 'once' && !schedule.enabled && scheduleState(schedule) === 'disabled'
  if (enablingOnce) {
    const when = Date.parse(schedule.run_at)
    if (!Number.isFinite(when) || when <= Date.now()) {
      actionError.value = '触发时间已过：请先编辑该定时任务，把触发时间改到晚于当前时间后再启用'
      restoreReturn()
      return
    }
  }
  togglingId.value = schedule.id
  try {
    const saved = await updateTaskSchedule(
      schedule.id,
      scheduleTogglePayload(schedule, !schedule.enabled),
    )
    const removed = !scheduleMatchesFilter(saved)
    applySavedSchedule(saved)
    actionNote.value = `已${saved.enabled ? '启用' : '停用'}「${saved.title}」`
    restoreReturn()
    const redirected = afterListMutation()
    if (removed && !redirected) syncAndLoad()
  } catch (error) {
    actionError.value = detailOf(error)
    restoreReturn()
  } finally {
    togglingId.value = null
  }
}

/* ══════════════════════════════════════════════
   弹窗：发布/编辑表单、任务/排程详情、取消/删除确认
   ══════════════════════════════════════════════ */

const formOpen = ref(false)
const formTarget = ref<FormTarget>('task')
const editingId = ref<string | null>(null)
const formPublishedOnce = ref(false)
const form = reactive<TaskFormState>(emptyTaskForm())
const formError = ref('')
const saving = ref(false)
const titleInput = ref<HTMLInputElement | null>(null)
const formEl = ref<HTMLFormElement | null>(null)
let formSession = 0

/** 表单内就地新建分组 / 标签的临时状态（不跨模态残留） */
const groupCreateOpen = ref(false)
const groupCreateName = ref('')
const groupCreating = ref(false)
const groupCreateError = ref('')
const groupInputEl = ref<HTMLInputElement | null>(null)
const groupNewBtnEl = ref<HTMLButtonElement | null>(null)

const tagInput = ref('')
const tagCreating = ref(false)
const tagCreateError = ref('')
const tagInputEl = ref<HTMLInputElement | null>(null)

function resetInlineCreates(): void {
  groupCreateOpen.value = false
  groupCreateName.value = ''
  groupCreating.value = false
  groupCreateError.value = ''
  tagInput.value = ''
  tagCreating.value = false
  tagCreateError.value = ''
}

function toggleGroupCreate(): void {
  if (groupCreating.value) return
  groupCreateError.value = ''
  if (groupCreateOpen.value) {
    groupCreateOpen.value = false
    return
  }
  groupCreateOpen.value = true
  groupCreateName.value = ''
  playSfx('confirm')
  void nextTick(() => groupInputEl.value?.focus())
}

function cancelGroupCreate(): void {
  if (groupCreating.value) return
  groupCreateOpen.value = false
  groupCreateName.value = ''
  groupCreateError.value = ''
  void nextTick(() => groupNewBtnEl.value?.focus())
}

async function runCreateGroup(): Promise<void> {
  if (groupCreating.value) return
  const name = groupCreateName.value.trim()
  if (!name) return
  const session = formSession
  groupCreating.value = true
  groupCreateError.value = ''
  try {
    const created = await createGroup(name)
    groupsLoadSeq += 1
    if (!groups.value.some((group) => group.id === created.id)) {
      groups.value = [...groups.value, created]
    }
    groupsState.value = groups.value.length ? 'ready' : 'empty'
    groupsError.value = ''
    groupsResource.invalidate()
    if (formOpen.value && session === formSession) {
      form.targetGroupId = created.id
      groupCreateName.value = ''
      groupCreateOpen.value = false
      playSfx('confirm')
      void nextTick(() => groupNewBtnEl.value?.focus())
    }
  } catch (error) {
    if (formOpen.value && session === formSession) groupCreateError.value = detailOf(error)
  } finally {
    if (session === formSession) groupCreating.value = false
  }
}

function selectTag(name: string): void {
  if (!form.targetTags.includes(name)) form.targetTags = [...form.targetTags, name]
}

async function commitTagCreate(): Promise<void> {
  if (tagCreating.value) return
  const name = tagInput.value.trim()
  if (!name) return
  const session = formSession
  tagCreateError.value = ''
  if (tagOptions.value.includes(name)) {
    selectTag(name)
    tagInput.value = ''
    playSfx('confirm')
    void nextTick(() => tagInputEl.value?.focus())
    return
  }
  tagCreating.value = true
  try {
    const created = await createTag(name)
    tagsLoadSeq += 1
    const createdName = String(created.name ?? name).trim() || name
    if (!tags.value.some((tag) => tag.name === createdName)) {
      tags.value = [...tags.value, created]
    }
    tagsState.value = tags.value.length ? 'ready' : 'empty'
    tagsError.value = ''
    tagsResource.invalidate()
    if (formOpen.value && session === formSession) {
      selectTag(createdName)
      tagInput.value = ''
      playSfx('confirm')
      void nextTick(() => tagInputEl.value?.focus())
    }
  } catch (error) {
    if (formOpen.value && session === formSession) tagCreateError.value = detailOf(error)
  } finally {
    if (session === formSession) tagCreating.value = false
  }
}

type DetailTarget =
  | { kind: 'task'; task: Task; index: number }
  | { kind: 'schedule'; schedule: TaskSchedule; index: number }
const detailTarget = ref<DetailTarget | null>(null)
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
}
const confirmState = ref<ConfirmState | null>(null)
const confirmBusy = ref(false)
const confirmFocus = ref(0)
const confirmCancelEl = ref<HTMLButtonElement | null>(null)
const confirmOkEl = ref<HTMLButtonElement | null>(null)

const togglingId = ref<string | null>(null)

const anyModalOpen = computed(
  () => formOpen.value || detailTarget.value !== null || confirmState.value !== null,
)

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
  formSession += 1
  resetInlineCreates()
  formError.value = ''
  formOpen.value = true
  playSfx('confirm')
  void nextTick(() => titleInput.value?.focus())
}

function openCreate(): void {
  closeJump()
  returnFocus.value = currentReturn()
  formTarget.value = category.value === 'tasks' ? 'task' : category.value
  editingId.value = null
  formPublishedOnce.value = false
  Object.assign(form, emptyTaskForm())
  openFormModal()
}

function openEditTask(task: Task, index: number): void {
  closeJump()
  returnFocus.value = { zone: ZONE_GRID, index }
  formTarget.value = 'task'
  editingId.value = task.id
  formPublishedOnce.value = false
  Object.assign(form, formFromTask(task))
  openFormModal()
}

function openEditSchedule(schedule: TaskSchedule, index: number): void {
  closeJump()
  returnFocus.value = { zone: ZONE_GRID, index }
  formTarget.value = schedule.kind
  editingId.value = schedule.id
  formPublishedOnce.value = schedule.kind === 'once' && scheduleState(schedule) === 'published'
  Object.assign(form, formFromSchedule(schedule))
  if (formPublishedOnce.value) form.enabled = true
  openFormModal()
}

function closeForm(): void {
  if (!formOpen.value || saving.value) return
  formSession += 1
  formOpen.value = false
  formError.value = ''
  resetInlineCreates()
  restoreReturn()
}

function closeFormAfterSave(): void {
  formSession += 1
  formOpen.value = false
  formError.value = ''
  resetInlineCreates()
  restoreReturn()
}

/** 新建成功后回到第一页/全部筛选（URL 跟着写，走 push；已在默认视图则就地重读） */
function reloadAfterCreate(): void {
  closeFormAfterSave()
  if (currentFilter.value !== 'all' || pageNumber.value !== 1) {
    pushView({ cat: category.value, status: 'all', page: 1 })
  } else {
    syncAndLoad()
  }
}

function openDetailTask(task: Task, index: number): void {
  closeJump()
  returnFocus.value = { zone: ZONE_GRID, index }
  const seq = ++detailSeq
  detailTarget.value = { kind: 'task', task, index }
  detailPosts.value = (task.submitted_post_ids ?? []).map((id) => ({
    id,
    state: 'loading',
    title: '',
    error: '',
  }))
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

function openDetailSchedule(schedule: TaskSchedule, index: number): void {
  closeJump()
  returnFocus.value = { zone: ZONE_GRID, index }
  detailSeq += 1
  detailTarget.value = { kind: 'schedule', schedule, index }
  detailPosts.value = []
  playSfx('confirm')
  void nextTick(() => detailCloseEl.value?.focus())
}

function closeDetail(): void {
  if (!detailTarget.value) return
  detailSeq += 1
  detailTarget.value = null
  detailPosts.value = []
  restoreReturn()
}

function performTaskAction(task: Task, kind: ActionDef['kind'], index: number): void {
  if (kind === 'view') openDetailTask(task, index)
  else if (kind === 'edit') openEditTask(task, index)
  else if (kind === 'cancel') askCancelTask(task, index)
  else askDeleteTask(task, index)
}

function performScheduleAction(
  schedule: TaskSchedule,
  kind: ScheduleActionDef['kind'],
  index: number,
): void {
  if (kind === 'view') openDetailSchedule(schedule, index)
  else if (kind === 'edit') openEditSchedule(schedule, index)
  else if (kind === 'toggle') void toggleSchedule(schedule, index)
  else askDeleteSchedule(schedule, index)
}

function runTaskDetailAction(kind: 'edit' | 'cancel' | 'delete'): void {
  const target = detailTarget.value
  if (!target || target.kind !== 'task') return
  detailSeq += 1
  detailTarget.value = null
  detailPosts.value = []
  performTaskAction(target.task, kind, target.index)
}

function runScheduleDetailAction(kind: 'edit' | 'toggle' | 'delete'): void {
  const target = detailTarget.value
  if (!target || target.kind !== 'schedule') return
  detailSeq += 1
  detailTarget.value = null
  detailPosts.value = []
  performScheduleAction(target.schedule, kind, target.index)
}

function openConfirm(state: ConfirmState): void {
  closeJump()
  confirmState.value = state
  confirmBusy.value = false
  confirmFocus.value = 0
  actionError.value = ''
  actionNote.value = ''
  playSfx('confirm')
  void nextTick(() => confirmCancelEl.value?.focus())
}

function closeConfirm(): void {
  if (!confirmState.value || confirmBusy.value) return
  confirmState.value = null
  confirmFocus.value = 0
  restoreReturn()
}

function askCancelTask(task: Task, index: number): void {
  returnFocus.value = { zone: ZONE_GRID, index }
  openConfirm({
    kind: 'cancel-task',
    targetId: task.id,
    title: `取消任务「${task.title}」？`,
    body:
      task.status === 'in_progress'
        ? '接取者正在进行这条任务；取消后状态变为「已取消」，不可恢复。'
        : '任务当前为待接取；取消后状态变为「已取消」，不可恢复。',
    confirmLabel: '确认取消',
  })
}

function askDeleteTask(task: Task, index: number): void {
  returnFocus.value = { zone: ZONE_GRID, index }
  openConfirm({
    kind: 'delete-task',
    targetId: task.id,
    title: `删除任务「${task.title}」？`,
    body: '删除后不可恢复；仅「待接取」且不是由定时/周期任务生成的任务可删除。',
    confirmLabel: '确认删除',
  })
}

function askDeleteSchedule(schedule: TaskSchedule, index: number): void {
  returnFocus.value = { zone: ZONE_GRID, index }
  openConfirm({
    kind: 'delete-schedule',
    targetId: schedule.id,
    title: `删除${schedule.kind === 'once' ? '定时任务' : '周期任务'}「${schedule.title}」？`,
    body: '仅未生成过任务的排程可删除；删除后不可恢复（已生成过任务的请改用停用）。',
    confirmLabel: '确认删除',
  })
}

async function confirmAction(): Promise<void> {
  const state = confirmState.value
  if (!state || confirmBusy.value) return
  confirmBusy.value = true
  actionError.value = ''
  actionNote.value = ''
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
    restoreReturn()
    afterListMutation()
  } catch (error) {
    actionError.value = detailOf(error)
    confirmState.value = null
    confirmFocus.value = 0
    confirmBusy.value = false
    restoreReturn()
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
    if (target === 'once' && formPublishedOnce.value) form.enabled = true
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
        closeFormAfterSave()
        afterListMutation()
      } else {
        const saved = await createTask(taskPayload)
        actionNote.value = `已发布任务「${saved.title}」`
        reloadAfterCreate()
      }
    } else if (schedulePayload) {
      const kind: ScheduleKind = target === 'periodic' ? 'periodic' : 'once'
      const label = kind === 'once' ? '定时任务' : '周期任务'
      const id = editingId.value
      if (id) {
        const saved = await updateTaskSchedule(id, schedulePayload)
        const removed = !scheduleMatchesFilter(saved)
        applySavedSchedule(saved)
        actionNote.value = `已保存${label}「${saved.title}」`
        closeFormAfterSave()
        const redirected = afterListMutation()
        if (removed && !redirected) syncAndLoad()
      } else {
        const saved = await createTaskSchedule(schedulePayload)
        actionNote.value = `已创建${label}「${saved.title}」`
        reloadAfterCreate()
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
   模态按键与全局按键
   ══════════════════════════════════════════════ */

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
  if (detailTarget.value) return detailModalPad(a)
  if (confirmState.value) return confirmModalPad(a)

  if (a === 'pagePrev') {
    turn(-1)
    return true
  }
  if (a === 'pageNext') {
    turn(1)
    return true
  }
  if (a === 'jump') {
    openJump()
    return true
  }
  if (a === 'back') {
    back()
    return true
  }
  if (a === 'cancel') {
    if (jumpOpen.value) {
      closeJump()
      return true
    }
    return false
  }
  if (a === 'confirm') {
    if (nativeOwnsEnter()) return false
    return activateFocused()
  }
  if (a === 'up' || a === 'down' || a === 'left' || a === 'right') {
    return moveFocus(a)
  }
  return false
})

watch(anyModalOpen, (open) => {
  pageModalOpen.value = open
})

watch(
  [category, currentFilter, () => filterOptions.value.length],
  syncIndicesFromQuery,
  { immediate: true },
)

watch(gridCount, () => {
  clampGridFocus()
})

watch(
  [ready, () => auth.isSuperuser, () => route.fullPath, pageSize],
  () => {
    if (!ready.value || !auth.isSuperuser) return
    if (measureLayout()) return
    syncAndLoad()
  },
  { flush: 'post' },
)

watch(
  listArea,
  (el) => {
    resizeObserver?.disconnect()
    resizeObserver = null
    if (!el || typeof ResizeObserver === 'undefined') return
    resizeObserver = new ResizeObserver(() => {
      scheduleMeasure()
    })
    resizeObserver.observe(el)
    if (ready.value && auth.isSuperuser) measureLayout()
  },
  { flush: 'post' },
)

watch(
  () => auth.isSuperuser,
  (isSuper) => {
    if (isSuper) ensureOptions()
  },
)

onMounted(() => {
  scrollScreenTop()
  window.addEventListener('resize', onWindowResize)
  measureLayout()
  ready.value = true
  if (auth.isSuperuser) ensureOptions()
})

onUnmounted(() => {
  off()
  stop()
  window.removeEventListener('resize', onWindowResize)
  resizeObserver?.disconnect()
  resizeObserver = null
  if (turnTimer) window.clearTimeout(turnTimer)
  if (bumpTimer) window.clearTimeout(bumpTimer)
  if (measureTimer) window.clearTimeout(measureTimer)
  pageModalOpen.value = false
})
</script>

<template>
  <div class="tasks-view" data-testid="tasks-page">
    <SceneHead title="任务板 · TASKS" :clock="clock">
      <span v-if="auth.isSuperuser" class="range hint" data-testid="tasks-range">
        共 {{ rangeText }}
      </span>
    </SceneHead>

    <h1 class="page-title px px-24 px-display">任务板</h1>

    <div v-if="!auth.isSuperuser" class="state px" data-testid="tasks-denied">
      <p class="state-title">仅超管可见</p>
      <p class="state-hint hint">
        任务板用于发布、编辑与查看 AI 协作任务（任务 / 定时任务 / 周期任务），只有业务库超管账号能用。
      </p>
    </div>

    <template v-else>
      <div class="cat-row" role="group" aria-label="任务板分类">
        <button
          v-for="(item, i) in CATEGORIES"
          :key="item.id"
          type="button"
          class="cat-btn focusable"
          :class="{ on: category === item.id, 'is-focused': zone === 0 && catIdx === i }"
          :data-testid="`tasks-cat-${item.id}`"
          :aria-pressed="category === item.id"
          @mouseenter="hoverCat(i)"
          @click="clickCat(i)"
        >
          <span class="cat-en px">{{ item.en }}</span>
          <span class="cat-cn">{{ item.label }}</span>
        </button>
      </div>

      <div class="toolbar">
        <div class="filter-row" role="group" aria-label="筛选">
          <button
            v-for="(item, i) in filterOptions"
            :key="item.value"
            type="button"
            class="fchip focusable mini"
            :class="{
              on: currentFilter === item.value,
              'is-focused': zone === 1 && toolIdx === i,
            }"
            :data-testid="`filter-${item.value}`"
            :aria-pressed="currentFilter === item.value"
            @mouseenter="hoverTool(i)"
            @click="clickTool(i)"
          >
            {{ item.label }}
          </button>
        </div>
        <button
          type="button"
          class="btn focusable primary"
          data-testid="tasks-new"
          :class="{ 'is-focused': zone === 1 && toolIdx === filterOptions.length }"
          @mouseenter="hoverTool(filterOptions.length)"
          @click="clickTool(filterOptions.length)"
        >
          ＋ {{ newLabel }}
        </button>
      </div>

      <div class="status-line" data-testid="tasks-status-line">
        <p v-if="actionError" class="err" role="alert" data-testid="tasks-action-error">
          ✕ {{ actionError }}
        </p>
        <p v-else-if="actionNote" class="note" role="status" data-testid="tasks-action-note">
          ✓ {{ actionNote }}
        </p>
      </div>

      <div
        ref="listArea"
        class="list-area"
        data-testid="tasks-list-area"
        :data-page-size="pageSize"
        :data-columns="columns"
      >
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
              :class="{ 'is-focused': zone === 2 && gridFocus.index.value === 0 }"
              @mouseenter="hoverRetry"
              @click="clickRetry"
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

          <div
            v-else
            class="grid"
            :class="[turnDir ? `turn-${turnDir}` : '', bumping ? 'bump' : '']"
            data-testid="tasks-cards"
          >
            <article
              v-for="(task, i) in tasks"
              :key="task.id"
              class="card focusable"
              data-testid="task-card"
              :data-task-id="task.id"
              :class="{ 'is-focused': zone === 2 && gridFocus.index.value === i }"
              @mouseenter="hoverCard(i)"
              @click="clickTaskCard(task, i)"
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
              </div>
              <p class="card-desc read" data-testid="task-desc">{{ task.description }}</p>
              <div class="card-meta px hint">
                <span>篇数：{{ postCountLabel(task.target_post_count) }}</span>
                <span>分组：{{ groupLabel(task.target_group_id, task.target_group_name) }}</span>
                <span>标签：{{ tagsLabel(task.target_tags) }}</span>
                <span>要求：{{ (task.post_requirements ?? []).length }} 条</span>
                <span>可接取：{{ assigneesLabel(task.allowed_user_ids) }}</span>
              </div>
              <div class="card-meta px hint">
                <span v-if="task.schedule_id">排程：{{ task.schedule_id }}</span>
                <span v-if="(task.submitted_post_ids ?? []).length">
                  已提交 {{ (task.submitted_post_ids ?? []).length }} 篇
                </span>
                <span v-else>进度：{{ task.progress || '—' }}</span>
              </div>
              <div class="card-actions">
                <button
                  v-for="action in taskActions(task)"
                  :key="action.kind"
                  type="button"
                  class="btn mini focusable"
                  :class="{ danger: action.kind === 'delete' || action.kind === 'cancel' }"
                  :data-testid="`task-${action.kind}`"
                  :data-task-action="action.kind"
                  @click.stop="clickTaskAction(task, action.kind, i)"
                >
                  {{ action.label }}
                </button>
              </div>
            </article>
          </div>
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
              :class="{ 'is-focused': zone === 2 && gridFocus.index.value === 0 }"
              @mouseenter="hoverRetry"
              @click="clickRetry"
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

          <div
            v-else
            class="grid"
            :class="[turnDir ? `turn-${turnDir}` : '', bumping ? 'bump' : '']"
            data-testid="schedules-cards"
          >
            <article
              v-for="(schedule, i) in schedules"
              :key="schedule.id"
              class="card focusable"
              data-testid="schedule-card"
              :data-schedule-id="schedule.id"
              :data-schedule-kind="schedule.kind"
              :class="{ 'is-focused': zone === 2 && gridFocus.index.value === i }"
              @mouseenter="hoverCard(i)"
              @click="clickScheduleCard(schedule, i)"
            >
              <div class="card-head">
                <h2 class="card-title">{{ schedule.title }}</h2>
                <span class="badge px" data-testid="schedule-kind">
                  {{ schedule.kind === 'once' ? '定时' : '周期' }}
                </span>
                <span
                  class="badge px"
                  :class="scheduleStateClass(schedule)"
                  data-testid="schedule-state"
                  :data-state="scheduleState(schedule)"
                >
                  {{ SCHEDULE_STATE_LABELS[scheduleState(schedule)] }}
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
              <p class="card-desc read" data-testid="schedule-desc">{{ schedule.description }}</p>
              <div class="card-meta px hint">
                <span>篇数：{{ postCountLabel(schedule.target_post_count) }}</span>
                <span>分组：{{ groupLabel(schedule.target_group_id) }}</span>
                <span>标签：{{ tagsLabel(schedule.target_tags) }}</span>
                <span>要求：{{ (schedule.post_requirements ?? []).length }} 条</span>
                <span>可接取：{{ assigneesLabel(schedule.allowed_user_ids) }}</span>
              </div>
              <div class="card-meta px hint">
                <span>
                  {{ schedule.kind === 'once' ? '触发时间' : '首次触发' }}：{{
                    formatDateTime(schedule.run_at)
                  }}
                </span>
                <span>
                  下次：<b class="px" data-testid="schedule-next-run">{{
                    formatDateTime(schedule.next_run_at)
                  }}</b>
                </span>
                <span>
                  上次：<b class="px" data-testid="schedule-last-run">{{
                    formatDateTime(schedule.last_run_at)
                  }}</b>
                </span>
                <span>
                  结果：<b class="px" data-testid="schedule-last-result">{{
                    scheduleResultLabel(schedule.last_result)
                  }}</b>
                </span>
              </div>
              <div class="card-actions">
                <button
                  v-for="action in scheduleActions(schedule)"
                  :key="action.kind"
                  type="button"
                  class="btn mini focusable"
                  :class="{ danger: action.kind === 'delete' }"
                  :data-testid="`schedule-${action.kind}`"
                  :data-schedule-action="action.kind"
                  :disabled="action.kind === 'toggle' && togglingId === schedule.id"
                  @click.stop="clickScheduleAction(schedule, action.kind, i)"
                >
                  {{
                    action.kind === 'toggle' && togglingId === schedule.id
                      ? '处理中…'
                      : action.label
                  }}
                </button>
              </div>
            </article>
          </div>
        </section>
      </div>

      <!-- 固定翻页条：上一页 / 页码点 / PAGE x / y / 下一页 / 跳页 -->
      <div class="foot sticky-foot px" data-testid="tasks-pager">
        <button
          class="pbtn focusable mini"
          data-testid="pager-prev"
          :disabled="displayPage <= 1"
          @click="turn(-1)"
        >
          ◀ 上一页 (PgUp)
        </button>

        <span class="dots">
          <i
            v-for="n in pageCount"
            :key="n"
            class="dot focusable mini"
            :class="{ on: n === displayPage }"
            :data-testid="`page-dot-${n}`"
            @click="goPageNumber(n)"
          />
        </span>

        <span class="pcount" data-testid="tasks-page-info">
          PAGE {{ displayPage }} / {{ pageCount }}
        </span>

        <button
          class="pbtn focusable mini"
          data-testid="pager-next"
          :disabled="displayPage >= pageCount"
          @click="turn(1)"
        >
          下一页 (PgDn) ▶
        </button>

        <span v-if="jumpOpen" class="jump" :class="{ bump: bumping }">
          <label class="jump-cap px" for="tasks-jump-input">跳页</label>
          <input
            id="tasks-jump-input"
            ref="jumpEl"
            v-model="jumpValue"
            class="jump-input"
            data-testid="jump-input"
            type="text"
            inputmode="numeric"
            spellcheck="false"
            @keydown.enter.prevent="submitJump"
            @keydown.esc.stop="closeJump"
          />
          <span class="jump-of px">/ {{ pageCount }}</span>
          <button class="pbtn focusable mini" data-testid="jump-go" @click="submitJump">
            跳转
          </button>
        </span>
        <button
          v-else
          class="pbtn focusable mini"
          data-testid="pager-jump"
          :disabled="pageCount < 2"
          @click="openJump"
        >
          跳页 (J)
        </button>

        <span class="keys hint">
          ↑↓←→ / WASD 按位置移动 · PgUp/PgDn 翻页 · J 跳页 · ENTER 查看/触发 · P / ESC 菜单
        </span>
      </div>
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
                />
                <span>{{ user.display_name || user.username }}</span>
                <span class="hint px">@{{ user.username }}</span>
              </label>
            </div>
          </fieldset>

          <div class="field">
            <label class="field-cap" for="task-form-group-input">指定分组</label>
            <div class="inline-add-row">
              <select
                id="task-form-group-input"
                v-model="form.targetGroupId"
                class="input flex-input"
                data-testid="task-form-group"
                name="target_group_id"
              >
                <option value="">不指定分组</option>
                <option v-for="group in groups" :key="group.id" :value="group.id">
                  {{ group.name }}
                </option>
              </select>
              <button
                ref="groupNewBtnEl"
                type="button"
                class="btn mini focusable"
                data-testid="task-group-new"
                :aria-expanded="groupCreateOpen"
                @click="toggleGroupCreate"
              >
                {{ groupCreateOpen ? '收起' : '＋ 新建分组' }}
              </button>
            </div>
          </div>
          <div v-if="groupCreateOpen" class="inline-add-row" data-testid="group-create-row">
            <input
              ref="groupInputEl"
              v-model="groupCreateName"
              class="input flex-input"
              data-testid="task-group-name"
              type="text"
              maxlength="50"
              placeholder="新分组名（1–50 字）"
              aria-label="新分组名"
              @input="groupCreateError = ''"
              @keydown.enter.prevent="runCreateGroup"
            />
            <button
              type="button"
              class="btn mini focusable primary"
              data-testid="task-group-create"
              :disabled="groupCreating"
              @click="runCreateGroup"
            >
              {{ groupCreating ? '创建中…' : '建' }}
            </button>
            <button
              type="button"
              class="btn mini focusable ghost"
              data-testid="task-group-cancel"
              :disabled="groupCreating"
              @click="cancelGroupCreate"
            >
              取消
            </button>
          </div>
          <p v-if="groupCreateError" class="err" role="alert" data-testid="group-create-error">
            ✕ {{ groupCreateError }}
          </p>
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
            <div class="inline-add-row">
              <input
                ref="tagInputEl"
                v-model="tagInput"
                class="input flex-input"
                data-testid="task-tag-input"
                type="text"
                maxlength="50"
                placeholder="新标签名（1–50 字，回车或「加」）"
                aria-label="新增公共标签"
                @input="tagCreateError = ''"
                @keydown.enter.prevent="commitTagCreate"
              />
              <button
                type="button"
                class="btn mini focusable"
                data-testid="task-tag-add"
                :disabled="tagCreating"
                @click="commitTagCreate"
              >
                {{ tagCreating ? '添加中…' : '加' }}
              </button>
            </div>
            <p v-if="tagCreateError" class="err" role="alert" data-testid="tag-create-error">
              ✕ {{ tagCreateError }}
            </p>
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
              />
              <label class="check-item">
                <input
                  type="checkbox"
                  data-testid="task-count-unlimited"
                  :checked="form.countMode === 'unlimited'"
                  @change="onUnlimitedChange"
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
                  />
                  <select
                    class="input unit-select"
                    data-testid="schedule-unit"
                    name="unit"
                    :value="form.unit"
                    aria-label="周期单位"
                    @change="onUnitChange"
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
                />
                <span>唯一性：已有未完成（待接取 / 进行中）的同一排程任务时，到点仅跳过并推进下次时间</span>
              </label>
            </template>

            <template v-if="formTarget === 'once' && formPublishedOnce">
              <label class="check-item">
                <input
                  type="checkbox"
                  data-testid="schedule-enabled"
                  name="enabled"
                  :checked="true"
                  disabled
                />
                <span>启用</span>
              </label>
              <p class="hint" data-testid="schedule-republish-hint">
                已发布：保存后按新触发时间再次发布
              </p>
            </template>
            <label v-else class="check-item">
              <input
                v-model="form.enabled"
                type="checkbox"
                data-testid="schedule-enabled"
                name="enabled"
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

    <!-- 完整详情（任务 / 排程共用，弹窗内可滚动） -->
    <div
      v-if="detailTarget"
      class="modal-mask"
      data-testid="task-detail-mask"
      @click.self="closeDetail"
    >
      <div
        class="modal-panel detail-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="detail-heading"
        data-focus-trap="cycle"
        :data-testid="detailTarget.kind === 'task' ? 'task-detail-dialog' : 'schedule-detail-dialog'"
      >
        <div class="modal-head">
          <h2 id="detail-heading" class="panel-title">
            {{ detailTarget.kind === 'task' ? '任务详情' : '排程详情' }}
          </h2>
          <template v-if="detailTarget.kind === 'task'">
            <span
              class="badge px"
              :class="`status-${detailTarget.task.status}`"
              data-testid="task-detail-status"
            >
              {{ statusLabel(detailTarget.task.status) }}
            </span>
          </template>
          <template v-else>
            <span class="badge px" data-testid="schedule-detail-kind">
              {{ detailTarget.schedule.kind === 'once' ? '定时' : '周期' }}
            </span>
            <span
              class="badge px"
              :class="scheduleStateClass(detailTarget.schedule)"
              data-testid="schedule-detail-state"
              :data-state="scheduleState(detailTarget.schedule)"
            >
              {{ SCHEDULE_STATE_LABELS[scheduleState(detailTarget.schedule)] }}
            </span>
          </template>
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

        <div v-if="detailTarget.kind === 'task'" class="detail-body">
          <h3 class="detail-subtitle">{{ detailTarget.task.title }}</h3>
          <div class="detail-section">
            <h3 class="detail-subtitle">任务描述</h3>
            <p class="detail-text read" data-testid="task-detail-description">
              {{ detailTarget.task.description }}
            </p>
          </div>
          <dl class="detail-grid">
            <dt>发布者</dt>
            <dd>{{ publisherText(detailTarget.task) }}</dd>
            <dt>接取者</dt>
            <dd data-testid="task-detail-claimer">{{ claimerText(detailTarget.task) }}</dd>
            <dt>进度文本</dt>
            <dd class="progress-text" data-testid="task-detail-progress">
              {{ detailTarget.task.progress || '（暂无进度）' }}
            </dd>
            <dt>指定文章</dt>
            <dd>{{ postCountLabel(detailTarget.task.target_post_count) }}</dd>
            <dt>指定分组</dt>
            <dd>{{ groupLabel(detailTarget.task.target_group_id, detailTarget.task.target_group_name) }}</dd>
            <dt>公共标签</dt>
            <dd>{{ tagsLabel(detailTarget.task.target_tags) }}</dd>
            <dt>可接取用户</dt>
            <dd>{{ assigneesLabel(detailTarget.task.allowed_user_ids) }}</dd>
            <dt>排程来源</dt>
            <dd>{{ detailTarget.task.schedule_id || '手动发布' }}</dd>
            <dt>创建时间</dt>
            <dd>{{ formatDateTime(detailTarget.task.created_at) }}</dd>
            <dt>更新时间</dt>
            <dd>{{ formatDateTime(detailTarget.task.updated_at) }}</dd>
            <template v-if="detailTarget.task.claimed_at">
              <dt>接取时间</dt>
              <dd>{{ formatDateTime(detailTarget.task.claimed_at) }}</dd>
            </template>
            <template v-if="detailTarget.task.completed_at">
              <dt>完成时间</dt>
              <dd>{{ formatDateTime(detailTarget.task.completed_at) }}</dd>
            </template>
            <template v-if="detailTarget.task.cancelled_at">
              <dt>取消时间</dt>
              <dd>{{ formatDateTime(detailTarget.task.cancelled_at) }}</dd>
            </template>
          </dl>

          <div class="detail-section">
            <h3 class="detail-subtitle">单篇要求</h3>
            <p v-if="!(detailTarget.task.post_requirements ?? []).length" class="hint">无。</p>
            <ul v-else class="detail-list">
              <li
                v-for="(req, index) in detailTarget.task.post_requirements ?? []"
                :key="index"
                data-testid="task-detail-requirement"
              >
                {{ requirementText(req, index) }}
              </li>
            </ul>
          </div>

          <div class="detail-section" data-testid="task-detail-submitted">
            <h3 class="detail-subtitle">提交文章</h3>
            <p
              v-if="!(detailTarget.task.submitted_post_ids ?? []).length"
              class="hint"
              data-testid="task-detail-no-submitted"
            >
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

          <div v-if="taskDetailActions(detailTarget.task).length" class="detail-actions">
            <button
              v-for="action in taskDetailActions(detailTarget.task)"
              :key="action.kind"
              type="button"
              class="btn focusable"
              :class="{ danger: action.kind === 'delete' || action.kind === 'cancel' }"
              :data-testid="`task-detail-${action.kind}`"
              @click="runTaskDetailAction(action.kind)"
            >
              {{ action.label }}
            </button>
          </div>
        </div>

        <div v-else class="detail-body">
          <h3 class="detail-subtitle">{{ detailTarget.schedule.title }}</h3>
          <div class="detail-section">
            <h3 class="detail-subtitle">排程描述</h3>
            <p class="detail-text read" data-testid="schedule-detail-description">
              {{ detailTarget.schedule.description }}
            </p>
          </div>
          <dl class="detail-grid">
            <dt>创建者</dt>
            <dd>{{ detailTarget.schedule.created_by_username || detailTarget.schedule.created_by }}</dd>
            <dt>创建时间</dt>
            <dd>{{ formatDateTime(detailTarget.schedule.created_at) }}</dd>
            <dt>更新时间</dt>
            <dd>{{ formatDateTime(detailTarget.schedule.updated_at) }}</dd>
            <dt>{{ detailTarget.schedule.kind === 'once' ? '触发时间' : '首次触发时间' }}</dt>
            <dd data-testid="schedule-detail-run-at">{{ formatDateTime(detailTarget.schedule.run_at) }}</dd>
            <dt>周期</dt>
            <dd data-testid="schedule-detail-period">{{ periodText(detailTarget.schedule) }}</dd>
            <template v-if="detailTarget.schedule.kind === 'periodic'">
              <dt>唯一性</dt>
              <dd data-testid="schedule-detail-unique">{{ detailTarget.schedule.unique ? '开' : '关' }}</dd>
            </template>
            <dt>下次触发</dt>
            <dd data-testid="schedule-detail-next-run">{{ formatDateTime(detailTarget.schedule.next_run_at) }}</dd>
            <dt>上次触发</dt>
            <dd data-testid="schedule-detail-last-run">{{ formatDateTime(detailTarget.schedule.last_run_at) }}</dd>
            <dt>上次结果</dt>
            <dd data-testid="schedule-detail-last-result">{{ scheduleResultLabel(detailTarget.schedule.last_result) }}</dd>
            <dt>上次任务</dt>
            <dd data-testid="schedule-detail-last-task">{{ detailTarget.schedule.last_task_id || '—' }}</dd>
            <dt>指定文章</dt>
            <dd>{{ postCountLabel(detailTarget.schedule.target_post_count) }}</dd>
            <dt>指定分组</dt>
            <dd>{{ groupLabel(detailTarget.schedule.target_group_id) }}</dd>
            <dt>公共标签</dt>
            <dd>{{ tagsLabel(detailTarget.schedule.target_tags) }}</dd>
            <dt>可接取用户</dt>
            <dd>{{ assigneesLabel(detailTarget.schedule.allowed_user_ids) }}</dd>
            <dt>排程 ID</dt>
            <dd>{{ detailTarget.schedule.id }}</dd>
          </dl>

          <div class="detail-section">
            <h3 class="detail-subtitle">单篇要求</h3>
            <p v-if="!(detailTarget.schedule.post_requirements ?? []).length" class="hint">无。</p>
            <ul v-else class="detail-list">
              <li
                v-for="(req, index) in detailTarget.schedule.post_requirements ?? []"
                :key="index"
                data-testid="schedule-detail-requirement"
              >
                {{ requirementText(req, index) }}
              </li>
            </ul>
          </div>

          <div v-if="scheduleDetailActions(detailTarget.schedule).length" class="detail-actions">
            <button
              v-for="action in scheduleDetailActions(detailTarget.schedule)"
              :key="action.kind"
              type="button"
              class="btn focusable"
              :class="{ danger: action.kind === 'delete' }"
              :data-testid="`schedule-detail-${action.kind}`"
              @click="runScheduleDetailAction(action.kind)"
            >
              {{ action.label }}
            </button>
          </div>
        </div>

        <div class="keys hint">TAB 切换按钮 · ENTER 触发 · ESC 关闭 · 方向键 / PgUp / PgDn 滚动详情</div>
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
            class="btn focusable danger confirm-ok"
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
  </div>
</template>

<style scoped>
.tasks-view {
  flex: 1 1 auto;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 22px 10px;
  overflow: hidden;
}

.page-title {
  margin: 0;
}

.range {
  font-size: 12px;
}

.cat-row {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  flex: 0 0 auto;
}

.cat-btn {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font: inherit;
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  color: var(--blue-700);
  padding: 4px 10px;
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
  flex-wrap: nowrap;
  flex: 0 0 auto;
  min-height: 28px;
}

.filter-row {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: thin;
  min-width: 0;
}

.fchip {
  font: inherit;
  flex: 0 0 auto;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  background: var(--paper);
  border: 2px solid var(--blue-300);
  color: var(--blue-700);
  padding: 2px 9px;
  cursor: pointer;
}

.fchip.on {
  background: var(--blue-500);
  border-color: var(--blue-600);
  color: var(--paper);
}

.fchip.on.is-focused {
  background: var(--blue-400);
  border-color: var(--blue-500);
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
  border-color: var(--blue-400);
}

/* 破坏性确认键：深墨蓝实底反白；聚焦时保持深底反白，焦点光标改反白，不被全局浅蓝焦点底覆盖 */
.confirm-panel .btn.confirm-ok {
  background-color: var(--ink);
  border-color: var(--ink);
  color: var(--paper);
}

.confirm-panel .btn.confirm-ok:hover,
.confirm-panel .btn.confirm-ok:is(.is-focused, :focus-visible) {
  background-color: var(--ink);
  border-color: var(--ink);
  color: var(--paper);
}

.confirm-panel .btn.confirm-ok:is(.is-focused, :focus-visible)::before,
.confirm-panel .btn.confirm-ok:is(.is-focused, :focus-visible)::after {
  background: var(--paper);
}

.btn.mini {
  padding: 2px 8px;
  border-width: var(--border-thin);
}

.btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.toolbar .btn {
  flex: 0 0 auto;
  padding: 3px 10px;
}

.status-line {
  flex: 0 0 auto;
  height: 34px;
  overflow: hidden;
  display: flex;
  align-items: center;
}

.status-line .err,
.status-line .note {
  max-height: 34px;
  overflow-y: auto;
  flex: 1 1 auto;
}

.err,
.note {
  margin: 0;
  padding: 3px 10px;
  background: var(--blue-100);
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.err {
  border-left: 8px solid var(--ink);
  color: var(--blue-700);
}

.note {
  border-left: 8px solid var(--blue-500);
  color: var(--blue-700);
}

.list-area {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.list-sec {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.state {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: var(--border-frame) dashed var(--blue-400);
  padding: 12px;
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
  line-height: 1.7;
  max-width: 58ch;
}

.grid {
  flex: 0 0 auto;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  grid-auto-rows: 150px;
  gap: 10px;
  align-content: start;
}

.card {
  display: flex;
  flex-direction: column;
  gap: 3px;
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  padding: 6px 10px;
  min-width: 0;
  height: 150px;
  overflow: hidden;
  cursor: pointer;
}

.card-head {
  flex: 0 0 auto;
  height: 20px;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
}

.card-title {
  flex: 1 1 auto;
  min-width: 0;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 15px;
  line-height: 20px;
  height: 20px;
  margin: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.badge {
  flex: 0 0 auto;
  border: var(--border-thin) solid var(--blue-400);
  background: var(--blue-100);
  color: var(--blue-700);
  padding: 0 5px;
  line-height: 16px;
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
  border-color: var(--blue-300);
  background: var(--paper);
  color: var(--ink-soft);
}

.card-meta {
  flex: 0 0 auto;
  height: 16px;
  line-height: 16px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  display: block;
}

.card-meta b {
  font-weight: 400;
  color: var(--blue-700);
}

.card-desc {
  flex: 0 0 auto;
  margin: 0;
  height: 17px;
  line-height: 17px;
  font-size: 13px;
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.card-actions {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  overflow: hidden;
  border-top: var(--border-thin) solid var(--blue-200);
  padding-top: 4px;
  margin-top: auto;
}

.card-actions .btn.mini {
  padding: 1px 7px;
  line-height: 16px;
}

/* ── 固定翻页条（与文章列表同款） ── */
.foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 12px;
  border-top: 2px solid var(--blue-300);
  padding-top: 8px;
  flex-wrap: nowrap;
  min-height: 38px;
  overflow: hidden;
}

.pbtn {
  font: inherit;
  flex: 0 0 auto;
  background: var(--paper);
  color: var(--blue-700);
  border: 2px solid var(--blue-400);
  padding: 4px 12px;
  cursor: pointer;
}

.pbtn:disabled {
  opacity: 0.35;
  cursor: default;
}

.dots {
  display: flex;
  gap: 6px;
  flex: 0 0 auto;
}

.dot {
  width: 12px;
  height: 12px;
  border: 2px solid var(--blue-400);
  cursor: pointer;
}

.dot.on {
  background: var(--blue-500);
}

.pcount {
  flex: 0 0 auto;
  color: var(--ink-soft);
}

.jump {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
}

.jump-cap {
  color: var(--ink-faint);
}

.jump-input {
  width: 62px;
  text-align: center;
  font: inherit;
  background: var(--paper);
  color: var(--ink);
  border: 2px solid var(--blue-500);
  padding: 4px 6px;
  font-variant-numeric: tabular-nums;
}

.jump-of {
  color: var(--ink-faint);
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

.modal-head .btn:last-child {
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

.inline-add-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.flex-input {
  flex: 1 1 180px;
  min-width: 0;
}

.inline-add-row .btn {
  flex: 0 0 auto;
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

.detail-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.8;
  color: var(--ink);
  white-space: pre-wrap;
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

.detail-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  border-top: var(--border-thin) solid var(--blue-200);
  padding-top: 10px;
}

/* 页脚 keys 用同一类名但不在翻页条里时保持居中；翻页条内的由 .foot .keys 覆盖 */
.foot .keys {
  margin-top: 0;
  text-align: left;
  margin-left: auto;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
  font-size: 12px;
}

@media (max-width: 1100px) {
  .foot .keys {
    display: none;
  }
}

@media (max-width: 760px) {
  .tasks-view {
    padding: 10px 12px 8px;
    gap: 6px;
  }

  .grid {
    grid-template-columns: 1fr;
  }

  .toolbar {
    flex-wrap: wrap;
  }

  .detail-grid {
    grid-template-columns: 1fr;
  }
}
</style>
