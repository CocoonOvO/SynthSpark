<script setup lang="ts">
/**
 * WRITE 场景：写作台（P6，路由 `/write` 与 `/write/:key`）
 *
 * 样机 `design/icespark-prototype/` 里**没有写作页**，所以这一页的设计是**先与用户确认**
 * 才动的（硬要求 4）。定稿过程与逐条裁决写在架构 §28，这里只留结论与「为什么」：
 *
 *   D1 布局 → **方案 B**：正文独屏 + 两个覆盖面板
 *        `N` 文稿（分组 · 已发布/草稿 · 篇目）· `M` 资料（标签 · 封面 · 分组归属 · 文章操作）；
 *        `V` 只在窄屏有意义（宽屏预览栏是常驻的）。两个面板都是**页内模态**，同一时刻只开一个。
 *   D2 编辑器 → **E2 Markdown 源码 + 实时预览**（零新依赖）。预览用阅读页同一个
 *        `signal/MarkdownBody.vue`，所以「所写即所发」是结构保证，不是巧合。
 *   D4 旧版靠**右键菜单**呼出的文章操作 → 改成资料面板里的一行按钮（纯键盘路径下
 *        右键菜单不可达，与全站「键鼠等价」冲突）。
 *   D8 旧版三处死 UI 不迁：AI 助手占位块；「公开文章 / 允许评论」两个开关
 *        （只改本地 ref，全程不发后端，契约的 Post/PostCreate/PostUpdate 也没有这两个字段）。
 *        **简介（`introduction`）后来补上了**（用户要求）：旧编辑器确实没有输入口，但契约里
 *        `Post` / `PostCreate` / `PostUpdate` 三处都带这个字段，对接就是把它加进表单与那次 `PUT`。
 *        入口是**标题行右侧**一颗「简介」按钮，点开的是设置页那块同一张长文本画布
 *        （`machine/TextEditorDialog.vue` + `scene/longtext.ts`）—— 不新增字段、不新增弹窗组件。
 *   D5 代码块语言清单 35 项原样保留（在 `signal/MarkdownSourceEditor.vue` 里）。
 *   D6 新稿未保存时**不拦截**离开（旧版没有这个行为），只在页头常显「未保存」。
 *   D7 发布后**留在本页**（旧版行为），另给一个「查看」入口。
 *
 * ── 输入模型（三条与既有页面一字不差的惯例） ──
 *
 * 1. **可编辑目标里只有两条例外**（`input/index.ts`）：`ESC` 失焦、`Shift + 字母` 走
 *    `resolveComboAction` 的白名单。所以 `N` / `M` / `V` 在正文里用 **`Shift+N` / `Shift+M` /
 *    `Shift+V`** 就能开（不必先退出正文）；`TAB` 出正文那条路照旧，两条路都通。
 * 2. **方向键一动就 `focusShellRoot()` 收掉原生焦点**（不是 `blur()`：焦点掉到 body 之后
 *    键盘事件不再冒泡到外壳，整块键盘当场失灵，§21 记的就是这条）。
 *    这批「焦点移动」键**不在**组合键白名单里：它们假设焦点不在输入框
 *    （见下面 `up/down/left/right` 分支），在正文里按 `Shift+A` 只会想打个大写 A。
 * 3. **原生焦点落在真实按钮 / 输入框上时回车归浏览器**（`nativeOwnsEnter()`），
 *    否则工具条那颗按钮会被本页的 `confirm` 吞掉。
 *
 * **ESC 的口径**（2026-09-30 用户裁定，§28.11）：焦点在正文 / 标题 / 标签框里时，
 * `ESC` 只做**失焦** —— 把焦点交回外壳根节点（不是 `blur()` 到 body），菜单留到失焦之后的
 * 第二下。基础态（焦点不在编辑框里）本页**不消费** ESC，全站口径 P / ESC = 菜单；
 * 但**页内模态（面板 / 确认框）开着时消费它**去关模态 —— 这与 `AdminLinksView` 的删除
 * 确认框、§27 的长文本弹窗同一先例。为什么这里必须消费：面板一开就置了 `pageModalOpen`，
 * 外壳的 ESC 分支见到它直接让位（`App.vue` 的 `inModal`），页面再不吃这个键，ESC 就成了
 * **死键**。§28.4 里那句「ESC 不消费」指的是基础态，页面级模态是既有先例的例外，已在 §28.9 记明。
 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/client'
import { postKey, shortDate } from '@/api/format'
import { createGroup } from '@/api/groups'
import {
  MY_POSTS_PAGE_SIZE,
  appendUniquePosts,
  createPost,
  deletePost,
  fetchMyPosts,
  fetchPost,
  nextMyPostsPage,
  updatePost,
} from '@/api/posts'
import { groupsResource, statsResource, tagsResource } from '@/api/resources'
import type { Group, Post, PostListItem } from '@/api/types'
import { isImageFile, MAX_IMAGE_BYTES, uploadImage } from '@/api/upload'
import { focusShellRoot } from '@/input'
import { spatialIndex, useFocusGroup } from '@/input/focus'
import { onPad, type PadAction } from '@/input/pad'
import { navBoxes, nearestBox, stepNav, type NavDirection } from '@/input/spatial-nav'
import { pageModalOpen } from '@/input/scopes'
import { playSfx } from '@/input/sfx'
import PixelDialog from '@/machine/PixelDialog.vue'
import SceneHead from '@/machine/SceneHead.vue'
import TextEditorDialog from '@/machine/TextEditorDialog.vue'
import { useStatusBar } from '@/scene/clock'
import { useLongText } from '@/scene/longtext'
import { canGoBack, goArticle, goBack, goTab } from '@/scene/nav'
import { scrollScreenTop } from '@/scene/screen'
import { requestTransition } from '@/scene/transition'
import MarkdownBody from '@/signal/MarkdownBody.vue'
import MarkdownSourceEditor from '@/signal/MarkdownSourceEditor.vue'
import {
  createSaveLane,
  decideSave,
  mergeSavedPost,
  takeQueuedSave,
  toListPreview,
} from '@/views/writeSave'

const route = useRoute()
const router = useRouter()
const { clock, stop } = useStatusBar()

/* ══════════════════════ 面板 ══════════════════════ */

/** 页内三个覆盖面板；`null` = 没开 */
type Panel = 'docs' | 'meta' | 'preview'
const panel = ref<Panel | null>(null)

const PANEL_TITLE: Record<Panel, string> = { docs: '文稿', meta: '资料', preview: '预览' }

/* ══════════════════════ 分组与篇目 ══════════════════════ */

const groups = ref<Group[]>([])
/** 当前分组；空串 = 「全部」（没有分组的新站也能写作，不给用户一个死页面） */
const activeGroupId = ref('')
const groupNote = ref('')

type LoadState = 'loading' | 'ready' | 'empty' | 'error'
type DocsTab = 'published' | 'draft'

interface DocsTabState {
  items: PostListItem[]
  total: number
  loadingMore: boolean
  moreError: string
}

/** 文稿面板按「状态 × 分组」由服务端筛选/分页：两个页签各存一页缓存与总数 */
const docsByTab = reactive<Record<DocsTab, DocsTabState>>({
  published: { items: [], total: 0, loadingMore: false, moreError: '' },
  draft: { items: [], total: 0, loadingMore: false, moreError: '' },
})
const docsState = ref<LoadState>('loading')
const docsError = ref('')
/** 文稿面板的两个小节（照旧版：文章 / 草稿） */
const docsTab = ref<DocsTab>('published')

/** 新建分组的输入框（面板内就地展开，不弹第二个框） */
const newGroupOpen = ref(false)
const newGroupName = ref('')

const activeGroup = computed(() => groups.value.find((g) => g.id === activeGroupId.value) ?? null)

/** 当前分组 + 当前页签下已加载的篇目（按 group_id 由服务端筛选，不再按 group_name 内存过滤） */
const docsInGroup = computed(() => docsByTab[docsTab.value].items)
const docsTotal = computed(() => docsByTab[docsTab.value].total)
const docsHasMore = computed(() => docsInGroup.value.length < docsTotal.value)
const docsMoreLoading = computed(() => docsByTab[docsTab.value].loadingMore)
const docsMoreError = computed(() => docsByTab[docsTab.value].moreError)

/** 打开文稿面板时目标稿子还没随分页到位：等对应页签加载完再补一次光标对齐 */
let pendingDocsFocus = false

/** 已发布 / 草稿各自的条数（来自服务端 total，覆盖超过 100 条的规模） */
function countIn(status: DocsTab): number {
  return docsByTab[status].total
}

/* ══════════════════════ 当前文稿 ══════════════════════ */

/** 已存下来的文章 id；`null` = 还没落库的新稿 */
const postId = ref<string | null>(null)
const title = ref('')
const content = ref('')
/**
 * 文章简介（`introduction`，后端 `max_length=500`）。
 *
 * 它不是正文的一部分，也不进预览 —— 卡片 / 列表页读的就是它（`PostListView` 的
 * `.card-intro`）。所以它**不实时写回**：改在弹窗里，按保存才落到这里，再跟着下一次
 * 存草稿 / 发布一起 `PUT`（与标签、封面同一时机，不为此单开一次请求）。
 */
const introduction = ref('')
const tags = ref<string[]>([])
const cover = ref<string | null>(null)
const status = ref<'draft' | 'published'>('draft')
const postGroupId = ref<string | null>(null)

/** 简介的字数上限：与后端 `Post.introduction` 的 `max_length=500` 对齐 */
const INTRODUCTION_MAX = 500

/**
 * 已保存内容的指纹。`dirty` 只做一件事：页头那行状态与自动保存的判据。
 * 放在一处算，免得三处各写一份「什么算改过」。
 */
function fingerprintOf(parts: {
  title: string
  content: string
  introduction: string
  tags: string[]
  cover: string | null
  status: 'draft' | 'published'
  groupId: string | null
}): string {
  return JSON.stringify([
    parts.title,
    parts.content,
    parts.introduction,
    parts.tags,
    parts.cover,
    parts.status,
    parts.groupId,
  ])
}

function fingerprint(): string {
  return fingerprintOf({
    title: title.value,
    content: content.value,
    introduction: introduction.value,
    tags: tags.value,
    cover: cover.value,
    status: status.value,
    groupId: postGroupId.value,
  })
}
const snapshot = ref(fingerprint())
const dirty = computed(() => fingerprint() !== snapshot.value)

/** 落库那一刻的时间戳文字（空串 = 本次进来还没存过） */
const savedAt = ref('')
/** 最近这一次是自动保存还是人按的（页头那行字要分开说，旧版也是「已自动保存」） */
const saveKind = ref<'manual' | 'auto'>('manual')
const saving = ref(false)
const publishing = ref(false)
const busy = computed(() => saving.value || publishing.value)
const saveLane = createSaveLane()
const saveError = ref('')

/** 页头右侧那行字（照旧版的「保存中… / 已自动保存 / 保存失败」，措辞换成全站口径） */
const statusText = computed(() => {
  if (saving.value) return '保存中…'
  if (publishing.value) return '发布中…'
  if (saveError.value) return '保存失败'
  if (dirty.value) return '● 未保存'
  if (!savedAt.value) return '未改动'
  return `${saveKind.value === 'auto' ? '已自动保存' : '已保存'} ${savedAt.value}`
})

/**
 * 「查看」的地址。只在已发布时给得出，模板里就不必再对 `string | null` 做窄化
 * （`postKey` 要的是 `{ id: string }`，`postId` 是可空 ref，塞进模板会被 vue-tsc 拦下）。
 */
const viewHref = computed(() =>
  postId.value ? `/post/${postKey({ id: postId.value, slug: postSlug.value })}` : '',
)
const canView = computed(() => Boolean(postId.value) && status.value === 'published')
function goView(): void {
  if (!postId.value) return
  // 走 nav 层：那一条带「进文章」的闪白转场，与列表 / 标签栏进文章的手感一致
  void goArticle(postKey({ id: postId.value, slug: postSlug.value }))
}

/* ══════════════════════ 简介（长文本弹窗） ══════════════════════ */

/**
 * 简介的入口是标题行右侧那颗按钮，弹窗本身是**设置页那块同一张画布**
 * （`machine/TextEditorDialog.vue`），接线走 `scene/longtext.ts` 那条既有通道 ——
 * 这一页不新写弹窗、不新写焦点交接。
 *
 * 为什么用弹窗而不是标题行下面再加一个 textarea：简介是**文档型**的（一两句到几百字），
 * 塞在标题下面会把正文挤下去，而这个入口不是每天都要动一次的。设置页的「简介」也是这么做的
 * （`ProfileView` 的 `openBioLong`），同一场景同一形态。
 *
 * 写回时机：弹窗**不实时写回**，保存才落进 `introduction`，之后跟着存草稿 / 发布一起 `PUT`。
 * 所以「改了又后悔」不会污染表单，`dirty` 与自动保存也照旧按指纹走。
 */
const { editing, openLongText, closeLongText } = useLongText()

/** 标题行右侧那颗按钮（`focusId` 要它的 DOM id，关掉弹窗后焦点还给谁） */
const introEl = ref<HTMLButtonElement | null>(null)
const INTRO_BTN_ID = 'write-intro'

function openIntro(): void {
  playSfx('confirm')
  openLongText({
    key: 'introduction',
    label: '简介',
    value: introduction.value,
    maxlength: INTRODUCTION_MAX,
    placeholder: '一两句话说明这篇写的是什么（列表卡片上显示它）',
    focusId: INTRO_BTN_ID,
  })
}

/** 弹窗保存：写回简介。`dirty` 会自己变（指纹里带上了这一项），页头随即显示「未保存」 */
function onLongSave(value: string): void {
  closeLongText()
  introduction.value = value
}

/**
 * 弹窗开着时的按键归属（写法与 `ProfileView` 的 `longTextPad` 同源，理由见那边的注释）：
 * `cancel` 在**页面这一层**关框 —— 点过遮罩之后原生焦点被外壳收走，弹窗自己的监听器收不到键。
 * 其余按键一律吞掉：下面的方向键分支会把原生焦点收回外壳，焦点一离开弹窗，框里的键盘当场就死了。
 * Tab 例外：焦点还在编辑区里时内核本来就让浏览器自己走，放行不会多一次触发。
 */
function longTextPad(a: PadAction): boolean {
  if (a === 'cancel') {
    closeLongText()
    return true
  }
  if (a === 'tabNext' || a === 'tabPrev') return false
  return true
}

/* ══════════════════════ 模态（面板 / 确认框 / 通告框 / 长文本） ══════════════════════ */

/** 二次确认框（删除 / 放弃改动这类不可逆动作） */
const confirmState = ref<{ text: string; ok: () => void } | null>(null)
/** 通告框（走 `machine/PixelDialog.vue`，打字机出字；EMPTY 时的「请先填标题」也走它） */
const noticeLines = ref<string[] | null>(null)

const anyModal = computed(
  () =>
    panel.value !== null ||
    confirmState.value !== null ||
    noticeLines.value !== null ||
    editing.value !== null,
)

/** 页内模态开着时告诉外壳：P / ESC / Q / E 一律让位（同一时刻只有一个模态） */
watch(
  anyModal,
  (open) => {
    pageModalOpen.value = open
  },
  { immediate: true },
)

/* ══════════════════════ 加载 ══════════════════════ */

function detailOf(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return err instanceof Error ? err.message : String(err)
}

async function loadGroups(force = false): Promise<void> {
  groupNote.value = ''
  try {
    groups.value = (await groupsResource.load(force)) ?? []
  } catch (err) {
    groupNote.value = `分组没读到：${detailOf(err)}`
  }
}

function invalidatePostCaches(): void {
  statsResource.invalidate()
  groupsResource.invalidate()
  tagsResource.invalidate()
}

let docsSeq = 0

function previewOf(saved: Post, previous?: PostListItem): PostListItem {
  return {
    ...toListPreview(saved, previous),
    group_id: saved.group_id ?? null,
    like_count: previous?.like_count ?? 0,
  }
}

async function loadDocs(): Promise<void> {
  const seq = ++docsSeq
  const groupId = activeGroupId.value || undefined
  docsState.value = 'loading'
  docsError.value = ''
  docsByTab.published.loadingMore = false
  docsByTab.draft.loadingMore = false
  docsByTab.published.moreError = ''
  docsByTab.draft.moreError = ''
  try {
    const [publishedRes, draftRes] = await Promise.all([
      fetchMyPosts({ status: 'published', groupId, skip: 0, limit: MY_POSTS_PAGE_SIZE }),
      fetchMyPosts({ status: 'draft', groupId, skip: 0, limit: MY_POSTS_PAGE_SIZE }),
    ])
    if (seq !== docsSeq) return
    docsByTab.published.items = publishedRes?.items ?? []
    docsByTab.published.total = publishedRes?.total ?? 0
    docsByTab.draft.items = draftRes?.items ?? []
    docsByTab.draft.total = draftRes?.total ?? 0
    docsState.value =
      docsByTab.published.total + docsByTab.draft.total > 0 ? 'ready' : 'empty'
  } catch (err) {
    if (seq !== docsSeq) return
    docsByTab.published.items = []
    docsByTab.published.total = 0
    docsByTab.draft.items = []
    docsByTab.draft.total = 0
    docsError.value = detailOf(err)
    docsState.value = 'error'
  }
}

async function loadMoreDocs(): Promise<void> {
  const tab = docsTab.value
  const state = docsByTab[tab]
  if (state.loadingMore) return
  const query = nextMyPostsPage({
    status: tab,
    groupId: activeGroupId.value || undefined,
    loaded: state.items.length,
    total: state.total,
  })
  if (!query) return
  const seq = docsSeq
  state.loadingMore = true
  state.moreError = ''
  try {
    const res = await fetchMyPosts(query)
    if (seq !== docsSeq) return
    state.items = appendUniquePosts(state.items, res?.items ?? [])
    state.total = res?.total ?? state.total
  } catch (err) {
    if (seq !== docsSeq) return
    state.moreError = detailOf(err)
  } finally {
    if (seq === docsSeq) state.loadingMore = false
  }
}

function selectDocsGroup(id: string): void {
  if (activeGroupId.value === id) return
  activeGroupId.value = id
  void loadDocs()
}

async function syncSavedPost(saved: Post, created: boolean): Promise<void> {
  if (docsState.value === 'error') {
    await loadDocs()
    return
  }
  const target: DocsTab = saved.status === 'draft' ? 'draft' : 'published'
  const inFilter = !activeGroupId.value || saved.group_id === activeGroupId.value

  let previous: PostListItem | undefined
  let prevTab: DocsTab | null = null
  let prevIndex = -1
  for (const tab of ['published', 'draft'] as DocsTab[]) {
    const idx = docsByTab[tab].items.findIndex((p) => p.id === saved.id)
    if (idx >= 0) {
      previous = docsByTab[tab].items[idx]
      prevTab = tab
      prevIndex = idx
      docsByTab[tab].items = docsByTab[tab].items.filter((p) => p.id !== saved.id)
    }
  }

  if (!inFilter) {
    if (prevTab) docsByTab[prevTab].total = Math.max(0, docsByTab[prevTab].total - 1)
    return
  }

  if (prevTab === target) {
    const next = docsByTab[target].items.slice()
    next.splice(Math.min(Math.max(prevIndex, 0), next.length), 0, previewOf(saved, previous))
    docsByTab[target].items = next
  } else if (prevTab) {
    docsByTab[prevTab].total = Math.max(0, docsByTab[prevTab].total - 1)
    docsByTab[target].total += 1
    docsByTab[target].items = mergeSavedPost(docsByTab[target].items, saved, {
      created: true,
      limit: docsByTab[target].items.length + 1,
    }).map((item) => (item.id === saved.id ? previewOf(saved, previous) : item))
  } else if (created) {
    docsByTab[target].total += 1
    docsByTab[target].items = mergeSavedPost(docsByTab[target].items, saved, {
      created: true,
      limit: docsByTab[target].items.length + 1,
    }).map((item) => (item.id === saved.id ? previewOf(saved) : item))
  }
  docsState.value =
    docsByTab.published.total + docsByTab.draft.total > 0 ? 'ready' : 'empty'
  docsError.value = ''
}

/** 把一篇取回来的稿子填进表单（`fetchPost` 给的是完整模型，只有它带 `content`） */
function fill(post: Post): void {
  postId.value = post.id
  // slug 也一起收下：地址栏与 `currentKey()` 靠它对齐（`PostListItem` 带 slug，`Post` 也带）
  postSlug.value = post.slug ?? null
  title.value = post.title ?? ''
  content.value = post.content ?? ''
  introduction.value = post.introduction ?? ''
  tags.value = [...(post.tags ?? [])]
  cover.value = post.cover_image ?? null
  status.value = post.status === 'published' ? 'published' : 'draft'
  postGroupId.value = post.group_id ?? null
  if (post.group_id) activeGroupId.value = post.group_id
  snapshot.value = fingerprint()
  savedAt.value = ''
  saveError.value = ''
  // 进来就把光标放到正文尾部（继续写）；标题为空时先给标题
  void Promise.resolve().then(() => {
    if (!title.value) titleEl.value?.focus()
    else editorEl.value?.focus()
  })
}

/** 清空成一张新稿 */
function resetForm(): void {
  postId.value = null
  title.value = ''
  content.value = ''
  introduction.value = ''
  tags.value = []
  cover.value = null
  status.value = 'draft'
  postGroupId.value = activeGroupId.value || null
  snapshot.value = fingerprint()
  savedAt.value = ''
  saveError.value = ''
  void Promise.resolve().then(() => titleEl.value?.focus())
}

const loadError = ref('')

/** 按 URL 的 `key` 打开一篇（key = slug 优先、落回 id，与 `/post/:key` 同口径） */
async function openByKey(key: string): Promise<void> {
  loadError.value = ''
  // 列表里已经有这一篇时先按列表信息点亮（不等取详情，界面立刻有反应）
  try {
    const post = await fetchPost(key)
    fill(post)
  } catch (err) {
    loadError.value = `这篇稿子打不开：${detailOf(err)}`
    resetForm()
  }
}

/* ══════════════════════ 路由 ══════════════════════ */

const routeKey = computed(() => (typeof route.params.key === 'string' ? route.params.key : ''))

/** 当前稿子在 URL 里的名字（发布 / 新建后用它和路由比对，避免自己触发自己） */
function currentKey(): string {
  if (!postId.value) return ''
  return postSlug.value ?? postId.value ?? ''
}
const postSlug = ref<string | null>(null)

/**
 * 在写作页内部换一篇稿子 —— **只换数据，不换场景**。
 *
 * 为什么要显式声明 `none`：默认转场是整屏擦除，而这里前后是同一个写作页、
 * 连光标位置都还是用户的，套一层整屏闪白纯属噪音（`goPosts` 翻页也是这个口径）。
 * 只在真要写 URL 时才请求转场：`requestTransition` 存的是「下一次导航用哪种」，
 * 提前调而导航没发生，这个 `none` 会被后面某次无关导航吃掉。
 */
function pushWrite(path: string): void {
  requestTransition('none')
  void router.push(path)
}

/** 把 URL 换成当前稿子的 key（列表点选、新建后落库都要做，写在一处） */
function syncUrl(): void {
  const key = currentKey()
  const want = key ? `/write/${encodeURIComponent(key)}` : '/write'
  if (route.path === want) return
  requestTransition('none')
  void router.replace(want)
}

/**
 * URL → 表单。**URL 是唯一真相来源**（既有口径）：文稿面板里点一篇走的是
 * `router.push`，真正装载由这里完成。
 *
 * 这一页因此**不进 `App.vue` 的 `viewKey`**（见那边的 `SELF_LOADING_SCENES`）：
 * 靠 `:key` 重建组件也能换稿，但那样每换一篇都要把分组、文稿列表、标签
 * 全部重新拉一遍，而且刚保存完的「已保存 12:34:56」会在重建里被抹掉。
 */
watch(routeKey, (key) => {
  if (key === currentKey()) return
  scrollScreenTop()
  if (key) void openByKey(key)
  else resetForm()
})

/** `?group=<slug>` 指定目标分组（新建稿的入口） */
function applyQueryGroup(): void {
  const slug = typeof route.query.group === 'string' ? route.query.group : ''
  if (!slug) {
    activeGroupId.value = groups.value[0]?.id ?? ''
    return
  }
  const hit = groups.value.find((g) => g.id === slug || g.name === slug)
  if (hit) activeGroupId.value = hit.id
}

/* ══════════════════════ 保存 / 发布 ══════════════════════ */

/**
 * 存一次。
 *
 * `draft` 与 `published` 共用这一条路：契约另有 `POST /api/posts/{id}/publish`，
 * 但后端在 `PUT` 里已经处理了「draft → published 时补 `published_at`」，正文改动与
 * 状态切换能合并成一次请求（旧版也是这么做的），不为了用新端点把一次保存拆成两次往返。
 *
 * `auto` 只影响页头那行字：自动保存不该显示成「发布中…」（用户并没有按发布）。
 */
async function doSave(next: 'draft' | 'published', opts: { auto?: boolean } = {}): Promise<void> {
  const decision = decideSave(saveLane, next, opts.auto === true, busy.value)
  if (decision !== 'run') return
  const cleanTitle = title.value.trim() || '无标题'
  if (next === 'published' && !title.value.trim()) {
    playSfx('confirm')
    noticeLines.value = ['请先给这篇文章起个标题。', '标题会变成文章地址的一部分。']
    return
  }

  if (next === 'published' && !opts.auto) publishing.value = true
  else saving.value = true
  saveError.value = ''

  // 发出去的就是这一份。请求飞在路上时用户还能接着写（编辑区**故意不禁用**），
  // 所以「什么时候算干净」要以**发出去的那份**为准，而不是「回来时眼前的那份」。
  const sent = {
    title: cleanTitle,
    content: content.value,
    introduction: introduction.value,
    tags: [...tags.value],
    cover: cover.value,
    status: next,
    groupId: postGroupId.value,
  }
  /** 发出时屏幕上那个标题（空标题会被规范化成「无标题」，那不是「有东西没存」） */
  const titleAtSend = title.value
  const creating = postId.value === null

  try {
    const saved = postId.value
      ? await updatePost(postId.value, {
          title: sent.title,
          content: sent.content,
          introduction: sent.introduction,
          tags: sent.tags,
          cover_image: sent.cover,
          status: sent.status,
          group_id: sent.groupId,
        })
      : await createPost({
          title: sent.title,
          content: sent.content,
          introduction: sent.introduction,
          tags: sent.tags,
          cover_image: sent.cover,
          status: sent.status,
          group_id: sent.groupId,
        })
    postId.value = saved.id
    postSlug.value = saved.slug ?? null
    // 服务端回写的字段只在「这一项这段时间没被改过」时才落回本地：
    // 否则一次慢请求会把用户刚打进去的新标题覆盖成服务器上那份旧的。
    // 标题的判据是「跟发出时那份一样」——空标题那条路上 `title.value` 是空串而
    // `sent.title` 是「无标题」，两者不等，正好不去往输入框里塞一个「无标题」。
    if (title.value === titleAtSend || title.value === sent.title) {
      title.value = saved.title ?? title.value
    }
    // 状态**无条件**采纳：发布 / 存草稿本身就是由这次调用发起的状态切换，
    // 不是「用户的编辑」，拿它去比指纹只会让刚发布完的页面永远显示「未保存」，
    // 然后被自动保存用旧的 status 再推一次（发布完两秒自己变回草稿）。
    status.value = saved.status === 'published' ? 'published' : 'draft'
    if (postGroupId.value === sent.groupId) postGroupId.value = saved.group_id ?? sent.groupId
    saveKind.value = opts.auto ? 'auto' : 'manual'
    // 干净与否按发出那份算：飞行途中又写了，就仍然算脏（状态行会显示「未保存」，
    // 下面的 scheduleAutosave 会替它再排一次），绝不谎报「已保存」。
    snapshot.value = fingerprintOf({
      title: title.value === titleAtSend ? title.value : sent.title,
      content: sent.content,
      introduction: introduction.value,
      tags: sent.tags,
      cover: sent.cover,
      status: status.value,
      groupId: postGroupId.value === sent.groupId ? postGroupId.value : sent.groupId,
    })
    savedAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
    // 新建之后地址栏要变成这一篇（旧版口径：能直接分享 / 刷新回来还在原稿）
    syncUrl()
    await syncSavedPost(saved, creating)
    invalidatePostCaches()
  } catch (err) {
    saveError.value = detailOf(err)
  } finally {
    saving.value = false
    publishing.value = false
    const queued = takeQueuedSave(saveLane)
    if (queued) void doSave(queued)
    else if (dirty.value) scheduleAutosave()
  }
}

const saveDraft = () => void doSave('draft')
const publish = () => void doSave('published')

/* ══════════════════════ 自动保存 ══════════════════════
 *
 * 两条路（旧版就是这么配的，不是新设计）：
 *   1. **停笔 2 秒**后存一次 —— 正常写作时走这条；
 *   2. **每 30 秒**兜一次 —— 一直不停手地写时，防抖计时器会被每个字符重置，
 *      光靠第 1 条可能几分钟都不落库（旧版的 `autoSaveInterval` 就是干这个的）。
 *
 * 只对**已落库**的稿子（有 id）自动保存：新稿自动建会给「打开写作页只是看看」
 * 的人也留下一地空稿（旧版同样只给已有文章自动保存，D6 的「不拦截离开」也以此为前提）。
 * 页头那行字会写成「已自动保存 12:34:56」。
 */
const AUTOSAVE_DEBOUNCE_MS = 2000
const AUTOSAVE_BACKSTOP_MS = 30000

let autoTimer = 0
function scheduleAutosave(): void {
  window.clearTimeout(autoTimer)
  if (!postId.value) return
  autoTimer = window.setTimeout(() => {
    // 正在存 / 发布：不插队，交给 `doSave` 的收尾再排（否则这一次就丢了）
    if (busy.value) return scheduleAutosave()
    if (dirty.value) void doSave(status.value, { auto: true })
  }, AUTOSAVE_DEBOUNCE_MS)
}

/** 兜底定时器：页面在的时候一直转，只对「已经脏了的已落库稿子」动手 */
const autoBackstop = window.setInterval(() => {
  if (!postId.value || busy.value || !dirty.value) return
  void doSave(status.value, { auto: true })
}, AUTOSAVE_BACKSTOP_MS)

// 这些字段里漏一个，那一项就永远不会自动保存（分组归属原先就漏了：改完分组不动别处 = 不落库）
watch([title, content, introduction, tags, cover, postGroupId, status], () => {
  scheduleAutosave()
})

onUnmounted(() => {
  window.clearTimeout(autoTimer)
  window.clearInterval(autoBackstop)
  pageModalOpen.value = false
  stop()
})

/* ══════════════════════ 标签 ══════════════════════ */

const tagInput = ref('')
/** 站上已有的标签（带篇数）——排序口径与 `stores/content.ts` 一致：`post_count` 倒序 */
const allTags = ref<{ name: string; post_count: number }[]>([])
/** 挑标签时高亮的那一枚（-1 = 没高亮，Enter 就是新建手打的那个词） */
const tagCursor = ref(-1)

async function loadTags(): Promise<void> {
  if (allTags.value.length) return
  try {
    const list = await tagsResource.load()
    allTags.value = (list ?? [])
      .map((t) => ({ name: t.name, post_count: t.post_count ?? 0 }))
      .sort((a, b) => b.post_count - a.post_count)
  } catch {
    // 标签建议是锦上添花：读不到就不给建议，输入框照常能用
    allTags.value = []
  }
}

/** 「从已有标签选」的候选：没打字给常用的 8 枚，打了字按包含过滤到 5 枚 */
const tagPicker = computed(() => {
  const q = tagInput.value.trim().toLowerCase()
  const pool = allTags.value.filter((t) => !tags.value.includes(t.name))
  if (!q) return pool.slice(0, 8)
  return pool.filter((t) => t.name.toLowerCase().includes(q)).slice(0, 5)
})

// 候选换了（打字 / 加了一枚）就把高亮收回起点，免得 Enter 打在一枚已经不在列表里的标签上
watch([tagInput, tagPicker], () => {
  tagCursor.value = -1
})

function moveTagCursor(step: number): void {
  const last = tagPicker.value.length - 1
  if (last < 0) return
  const next = tagCursor.value + step
  tagCursor.value = next < 0 ? last : next > last ? 0 : next
}

function addTag(name = tagInput.value): void {
  const t = name.trim()
  if (!t || tags.value.includes(t)) {
    tagInput.value = ''
    return
  }
  tags.value = [...tags.value, t]
  tagInput.value = ''
  tagCursor.value = -1
}

/** 输入框里的 Enter / 「加」：高亮着哪一枚就收哪一枚，否则收手打的那个词（= 新建） */
function commitTag(): void {
  const pick = tagPicker.value[tagCursor.value]
  addTag(pick ? pick.name : tagInput.value)
}

function removeTag(name: string): void {
  tags.value = tags.value.filter((t) => t !== name)
}

/* ══════════════════════ 上传（封面 / 正文插图） ══════════════════════ */

const imageInput = ref<HTMLInputElement | null>(null)
const coverInput = ref<HTMLInputElement | null>(null)
const uploadNote = ref('')

function pickImage(): void {
  uploadNote.value = ''
  imageInput.value?.click()
}

/** 正文插图：上传完把 markdown 语法插到**光标处**（编辑器组件暴露的 `insertText`） */
async function onImagePicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (!isImageFile(file)) {
    uploadNote.value = '只能上传图片文件'
    return
  }
  if (file.size > MAX_IMAGE_BYTES) {
    uploadNote.value = '图片大小不能超过 10MB'
    return
  }
  uploadNote.value = '图片上传中…'
  try {
    const up = await uploadImage(file)
    editorEl.value?.insertText(`![${file.name}](${up.url})`)
    uploadNote.value = ''
  } catch (err) {
    uploadNote.value = detailOf(err)
  }
}

/** 封面：上传完直接落成 `cover_image`（保存时随 `PUT` 一起提交） */
async function onCoverPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (!isImageFile(file)) {
    uploadNote.value = '只能上传图片文件'
    return
  }
  if (file.size > MAX_IMAGE_BYTES) {
    uploadNote.value = '图片大小不能超过 10MB'
    return
  }
  uploadNote.value = '封面上传中…'
  try {
    const up = await uploadImage(file)
    cover.value = up.url
    uploadNote.value = ''
  } catch (err) {
    uploadNote.value = detailOf(err)
  }
}

/* ══════════════════════ 文章操作（旧版右键菜单那四项） ══════════════════════ */

/** 重命名：标题框就在正文上方，把它当成重命名入口（不再弹第二个输入框） */
function renameDoc(): void {
  if (!postId.value) return
  closePanel()
  void Promise.resolve().then(() => {
    titleEl.value?.focus()
    titleEl.value?.select()
  })
}

/** 复制：另存一篇草稿，标题加「(复制)」（后缀照旧版 `duplicatePost`） */
async function duplicateDoc(): Promise<void> {
  if (!postId.value || busy.value) return
  saving.value = true
  saveError.value = ''
  try {
    const created = await createPost({
      title: `${title.value || '无标题'} (复制)`,
      content: content.value,
      introduction: introduction.value,
      tags: tags.value,
      cover_image: cover.value,
      status: 'draft',
      group_id: postGroupId.value,
    })
    await syncSavedPost(created, true)
    invalidatePostCaches()
    closePanel()
    playSfx('confirm')
    postSlug.value = created.slug ?? null
    fill(created)
    syncUrl()
  } catch (err) {
    saveError.value = detailOf(err)
  } finally {
    saving.value = false
  }
}

/** 删除：二次确认（页内模态）→ `DELETE /api/posts/{id}` → 回到一张新稿 */
function askDelete(): void {
  if (!postId.value) return
  playSfx('confirm')
  closePanel()
  confirmState.value = {
    text: `删除《${title.value || '无标题'}》？这一步不可撤销。`,
    ok: () => void runDelete(),
  }
}

async function runDelete(): Promise<void> {
  const id = postId.value
  confirmState.value = null
  if (!id) return
  saving.value = true
  try {
    await deletePost(id)
    invalidatePostCaches()
    await loadDocs()
    postSlug.value = null
    resetForm()
    syncUrl()
  } catch (err) {
    saveError.value = detailOf(err)
  } finally {
    saving.value = false
  }
}

/** 移动（换分组）：直接写 `group_id`，保存时随 `PUT` 提交 */
function moveToGroup(id: string): void {
  postGroupId.value = id || null
}

/** 新建分组（面板内就地输入） */
async function runCreateGroup(): Promise<void> {
  const name = newGroupName.value.trim()
  if (!name) return
  try {
    const created = await createGroup(name)
    newGroupName.value = ''
    newGroupOpen.value = false
    await loadGroups(true)
    activeGroupId.value = created.id
    postGroupId.value = created.id
    void loadDocs()
    if (!postId.value) snapshot.value = fingerprint()
  } catch (err) {
    groupNote.value = detailOf(err)
  }
}

/* ══════════════════════ 面板开关 ══════════════════════ */

const titleEl = ref<HTMLInputElement | null>(null)
const editorEl = ref<InstanceType<typeof MarkdownSourceEditor> | null>(null)
/** 窄屏预览面板的滚动容器（`tabindex="0"`，开面板时把原生焦点交给它，方向键才滚它） */
const previewBody = ref<HTMLElement | null>(null)

function openPanel(which: Panel): void {
  playSfx('confirm')
  panel.value = which
  if (which === 'docs') {
    /**
     * 用户反馈第 1 条：面板要**先对齐到当前这篇**。
     *
     * 之前打开面板永远是「全部 + 文章」，刚写的那篇草稿（在别的分组、或挂在草稿页签下）
     * 当场找不着，得自己先切分组再切页签。现在按当前稿子的分组与状态把过滤器摆好 ——
     * 光标也跟着落到那一篇上（`navStartKey`）。
     */
    if (postId.value) {
      const nextGroup = postGroupId.value ?? ''
      if (activeGroupId.value !== nextGroup) {
        activeGroupId.value = nextGroup
        void loadDocs()
      }
      docsTab.value = status.value === 'draft' ? 'draft' : 'published'
    }
  }
  if (which === 'meta') void loadTags()
  if (which === 'preview') {
    // 预览面板的焦点**不**收回外壳：它是只读的滚动容器，原生焦点落在它身上，
    // 方向键 / PageUp / PageDown / 空格才走浏览器自己的滚动（见 `panelPad` 那一支）
    void nextTick(() => previewBody.value?.focus())
    return
  }
  // 另两个面板是自绘焦点的（不是原生焦点）：把**原生焦点交给面板本身**。
  // 不 `dropNativeFocus()`（那会送到外壳根节点，Tab 随即被模态规则吞掉），
  // 而是落在面板容器上 —— 面板本身没有可见的焦点环（它不是 `.focusable`，CSS 里也压掉了 outline），
  // 屏幕上仍然只有自绘的那一个光标；同时 Tab 的焦点陷阱因此生效。
  void nextTick(() => {
    sheetEl.value?.focus()
    // 光标也要有个起点：不设的话第一下方向键只能落到"第一格"（那是页头的关闭按钮），
    // 用户得先走一趟才到得了正文区域。起点口径见 `navStartKey`。
    if (which === 'docs' || which === 'meta') setNavKey(which, navStartKey(which))
    if (which === 'docs' && postId.value && !navElement('docs', `doc:${postId.value}`)) {
      pendingDocsFocus = true
    }
  })
}

/**
 * 动作条上那颗按钮的点击：**同一个面板再点一下就关**，与键盘的同一颗键同义
 * （`panelPad` 里写的是「同一个面板键再按一下也是关」）。
 * 不直接改 `openPanel` 的原因是它另有调用点（面板键切换、开资料时顺手拉标签），
 * 那些地方要的是「打开」，不是「切换」。
 */
function pickPanel(which: Panel): void {
  if (panel.value === which) closePanel()
  else openPanel(which)
}

function closePanel(): void {
  if (!panel.value) return
  panel.value = null
  pendingDocsFocus = false
  // 焦点可能正落在预览体上：面板一卸载那个节点就没了，焦点会掉到 `body` ——
  // 键盘事件只沿当前焦点的祖先链冒泡，掉到 body 之后整块键盘当场失灵（§21 同一条坑）
  focusShellRoot()
}

/** 同一个键再按一下 = 关（`N` / `M` / `V`） */
const PANEL_KEY: Partial<Record<PadAction, Panel>> = {
  panelDocs: 'docs',
  panelMeta: 'meta',
  panelPreview: 'preview',
}

/* ══════════════════════ 键盘 ══════════════════════ */

/**
 * 动作条上的自绘光标（用户反馈：非编辑态下方向键/WASD 该能在页面元素间**按布局**移动）。
 *
 * 这一页此前根本没有"基础态光标"：方向键的归宿是 `dropNativeFocus()` + 还给浏览器滚页面，
 * 所以按什么键都没反应（实测 activeElement 一直黏在 `.app` 上）。现在补一套：
 *   ← → 在动作条**同一行**里左右走（视觉顺序，不是 DOM 里的依次切换）；
 *   ↑   按布局往上 —— 标题框；↓ 按布局往下 —— 正文编辑器（进去就是打字）。
 * 空格/回车交给原生按钮（按钮是 `<button>`，聚焦后回车即激活），不自己模拟点击。
 */
const BAR_SLOTS = ['docs', 'meta', 'preview', 'view', 'save', 'publish'] as const
type BarSlot = (typeof BAR_SLOTS)[number]

/** 当前**真的画出来**的那几颗（预览只在窄屏、查看只在已落库时出现） */
const barSlots = computed<BarSlot[]>(() =>
  BAR_SLOTS.filter((slot) => {
    if (slot === 'preview') return narrow.value
    if (slot === 'view') return canView.value
    return true
  }),
)

const barIndex = ref(-1)
const isBarFocused = (slot: BarSlot): boolean => barIndex.value === barSlots.value.indexOf(slot)

const BAR_TESTID: Record<BarSlot, string> = {
  docs: 'write-open-docs',
  meta: 'write-open-meta',
  preview: 'write-open-preview',
  view: 'write-view',
  save: 'write-save',
  publish: 'write-publish',
}

/** 把**原生焦点**交给第 i 颗（这样回车就是原生激活，不必自己模拟点击） */
async function focusBar(i: number): Promise<void> {
  const slots = barSlots.value
  if (slots.length === 0) return
  const index = ((i % slots.length) + slots.length) % slots.length
  barIndex.value = index
  const slot = slots[index]!
  await nextTick()
  document.querySelector<HTMLElement>(`[data-testid="${BAR_TESTID[slot]}"]`)?.focus()
}

/** 原生焦点此刻是不是在动作条里（判断依据是**真实焦点**，不是可能过期的下标） */
function barHasFocus(): boolean {
  return Boolean((document.activeElement as HTMLElement | null)?.closest('.write-bar'))
}

/** 原生焦点此刻是不是在「简介」那颗按钮上（同 `barHasFocus`，看真实焦点） */
function introHasFocus(): boolean {
  return document.activeElement === introEl.value
}

/** 方向键在"非编辑态"下的按布局移动；返回是否消费了这次按键 */
function moveByLayout(a: PadAction): boolean {
  if (a === 'left' || a === 'right') {
    // 标题行内部：焦点在「简介」上时左右键回到标题框 —— 标题行是**两格一组**
    // （标题框 → 简介），到头就绕回，与动作条同一口径（`focusBar` 也是取模绕回）。
    // 反方向到不了这里：标题框是**可编辑目标**，内核把方向键让给了光标
    // （`isEditableTarget`）—— 那是打字该有的手感，不能抢。
    if (introHasFocus()) {
      titleEl.value?.focus()
      return true
    }
    // 焦点不在动作条里（例如刚从标题框 / 点空白回来）→ 一律从第一颗重新进入，
    // 免得用上一次留下的下标接着走（那样"从中立态按 →"会莫名其妙落到中间某颗上）
    if (!barHasFocus()) {
      void focusBar(0)
      return true
    }
    void focusBar(barIndex.value + (a === 'right' ? 1 : -1))
    return true
  }
  if (a === 'up') {
    // 布局上在动作条上面的是标题行（落点照旧是第一格：标题框）
    barIndex.value = -1
    titleEl.value?.focus()
    return true
  }
  if (a === 'down') {
    // 布局上在动作条下面的是正文，但**先要经过动作条这一行**：
    // 从"中立态"直接跳进编辑器会让方向键当场变成打字（可编辑目标让开内核），
    // 用户就再也"走不回去"了。所以中立态按 ↓ 先落到动作条，再按一次 ↓ 才进正文。
    if (!barHasFocus()) {
      void focusBar(0)
      return true
    }
    barIndex.value = -1
    editorEl.value?.focus()
    return true
  }
  return false
}

/**
 * 面板（文稿 / 资料 / 预览）里的 Tab 归属（用户反馈：面板里没法只用键盘在不同栏位间切换）。
 *
 * 做法：面板容器声明 `data-focus-trap="cycle"`（内核那套焦点陷阱，§57 与登录框共用），
 * 并把**原生焦点交给面板本身**（`openPanel` 里那一句）——
 * 这样 Tab / Shift+Tab 会在面板内的栏位之间循环：分组框 → 标签框 → 动作芯片 → 回到第一格。
 * 之前焦点被 `dropNativeFocus()` 送回外壳根节点，于是 Tab 被"模态期间不接管"那条规则吞掉，
 * 面板里除了自绘光标能走的那几颗芯片，别的栏位（那两个输入框）键盘根本够不到。
 */
const sheetEl = ref<HTMLElement | null>(null)

/**
 * 面板里的光标 —— 一份"当前停在哪一格"的 key（对应 DOM 上的 `data-nav`）。
 *
 * 用户反馈第 2 / 3 条：方向键（含 WASD）要能按**视觉关系**在整个面板里走 ——
 * 文稿面板从篇目走到分组行 / 页签行，资料面板在标签、封面、分组、操作之间走。
 * 所以光标不再是"某个列表里的第几格"，而是面板内任意一格；走法由
 * `input/spatial-nav.ts` 量真实盒子决定（换行的芯片排、三段不同结构都吃得下）。
 */
const docsNav = ref<string | null>(null)
const metaNav = ref<string | null>(null)

const confirmFocus = useFocusGroup({ initial: 0 })

/** 资料面板的动作芯片：重命名 / 复制 / 删除（新稿上这三件事无处可做） */
const META_ACTS = ['重命名', '复制', '删除'] as const

/** 当前面板的光标 key（资料 / 文稿各一份） */
function navKeyOf(which: Panel): string | null {
  return which === 'docs' ? docsNav.value : metaNav.value
}

function setNavKey(which: Panel, key: string | null): void {
  if (which === 'docs') docsNav.value = key
  else if (which === 'meta') metaNav.value = key
}

/**
 * 当前开着的那块面板的光标。模板里所有 `is-focused` 都读它 ——
 * 面板是二选一渲染的，一份光标就够（两份 ref 只是为了让"切回来还记得原来停在哪"）。
 */
const activeNav = computed(() => (panel.value === 'meta' ? metaNav.value : docsNav.value))

/**
 * 鼠标划过某一格：**移动同一个光标**（不是另开一套 hover 高亮，见 §33 的输入等价性）。
 * 面板里没有"光标"概念的元件（列表条目、标签芯片）也照这条走 —— 鼠标划过就选中它。
 */
function hoverNav(key: string): void {
  if (panel.value === 'docs' || panel.value === 'meta') setNavKey(panel.value, key)
}

/**
 * 标签建议芯片的划过：两个光标一起走 ——
 * `tagCursor` 是**输入框自己**的高亮（在输入框里按 ↑↓ / 回车的用的是它），
 * `hoverNav` 是面板的自绘光标。不一起走就会出现"高亮在这一枚、回车收了另一枚"。
 * （Vue 的模板表达式一行只能一句，所以这两件事必须收进一个函数。）
 */
function hoverTagSuggest(index: number, name: string): void {
  tagCursor.value = index
  hoverNav(`tagsug:${name}`)
}

/** 面板里某格对应的真实元素（按 key 找，不走 CSS 选择器转义，标签名里带什么字符都不怕） */
function navElement(which: Panel, key: string | null): HTMLElement | null {
  if (!key || !sheetEl.value) return null
  for (const el of sheetEl.value.querySelectorAll<HTMLElement>('[data-nav]')) {
    if (el.dataset.nav === key) return el
  }
  return null
}

watch([docsState, docsInGroup], () => {
  if (!pendingDocsFocus || panel.value !== 'docs') return
  void nextTick(() => {
    if (!pendingDocsFocus || panel.value !== 'docs') return
    const current = docsNav.value
    if (current && current !== 'new' && current !== 'close') {
      pendingDocsFocus = false
      return
    }
    const mine = postId.value ? navElement('docs', `doc:${postId.value}`) : null
    if (mine && postId.value) {
      docsNav.value = `doc:${postId.value}`
      pendingDocsFocus = false
    } else if (docsState.value !== 'loading') {
      pendingDocsFocus = false
    }
  })
})

/**
 * 这一次方向键该从哪一格起算。
 *
 * 优先看**原生焦点**：Tab / Shift+Tab 把焦点落在面板里某一格上时，光标跟着它走 ——
 * 不然会出现"手在 A 格、高亮在 B 格"，接着按方向键就跳得莫名其妙。
 */
function navOrigin(which: Panel): string | null {
  const el = document.activeElement as HTMLElement | null
  if (el && sheetEl.value?.contains(el) && el.dataset.nav) return el.dataset.nav
  return navKeyOf(which)
}

/** 开面板时光标落在哪一格：优先"当前这篇"，其次标了 `data-nav-start` 的那一格，再其次第一格 */
function navStartKey(which: Panel): string | null {
  const container = sheetEl.value
  if (!container) return null
  if (which === 'docs' && postId.value) {
    const mine = navElement(which, `doc:${postId.value}`)
    if (mine) return mine.dataset.nav ?? null
  }
  const marked = container.querySelector<HTMLElement>('[data-nav-start]')
  if (marked?.dataset.nav) return marked.dataset.nav
  return container.querySelector<HTMLElement>('[data-nav]')?.dataset.nav ?? null
}

/** 方向键：按视觉位置走一格；走不动返回 false（调用方据此把按键还给浏览器） */
function moveNav(which: Panel, dir: NavDirection): boolean {
  const next = stepNav(sheetEl.value, navOrigin(which), dir)
  if (!next || next === navOrigin(which)) return false
  setNavKey(which, next)
  return true
}

/**
 * 回车：**点**当前那一格。
 *
 * 用「点它」而不是再写一份"按 key 派发"的分发表：面板里每一格的动作只有一处实现（模板上的
 * `@click`），键盘与鼠标因此不可能走岔 —— 这正是全站输入等价性要的那种结构。
 * `<select>` 例外：点它不会展开下拉，改为把原生焦点交给它，之后方向键由浏览器原生处理。
 */
function activateNavKey(which: Panel): boolean {
  const el = navElement(which, navOrigin(which))
  if (!el) return false
  if (el instanceof HTMLSelectElement) {
    el.focus()
    return true
  }
  // 先记下这一格**现在**在哪：有些格子点完就没了（标签建议加上了、标签上的 ✕ 擦掉了那一枚），
  // 光标得留在原地附近，不能掉回面板第一格（那是页头的关闭按钮）。
  const key = el.dataset.nav ?? null
  const box = el.getBoundingClientRect()
  el.click()
  void nextTick(() => {
    if (key && navElement(which, key)) return
    if (!sheetEl.value) return
    const boxes = navBoxes(sheetEl.value).filter((item) => item.key !== key)
    setNavKey(
      which,
      nearestBox(boxes, {
        key: key ?? '',
        left: box.left,
        top: box.top,
        right: box.right,
        bottom: box.bottom,
      }),
    )
  })
  return true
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

/** Q：历史后退；深链接直接进来时兜底回主页（与用户档案页 / 外链管理页同源） */
function back(): void {
  playSfx('confirm')
  if (canGoBack.value) {
    goBack()
    return
  }
  void goTab('home')
}

/** 面板里选中第 0 格 = 新建文章 */
function newDoc(): void {
  closePanel()
  postSlug.value = null
  resetForm()
  syncUrl()
}

/** 面板里选中某一篇 */
function openDoc(post: PostListItem): void {
  closePanel()
  // 已经就是这一篇：不跳
  if (postId.value === post.id) return
  // ⚠️ 这里**不预先写 `postSlug`**：`currentKey()` 读的就是它，先写就等于
  //    「地址还没变，`currentKey()` 已经是目标值」，下面那个 watcher 会当场短路、
  //    稿子永远装不进来。slug 由 `fill()` 在详情取回来之后收下（真值只有一处）。
  pushWrite(`/write/${encodeURIComponent(postKey(post))}`)
}

/** 「文章操作」那一行三颗按钮的唯一派发点（模板 @click 与键盘的"点它"都走这里） */
function runMetaByIndex(i: number): void {
  if (!postId.value) return
  const act = META_ACTS[i]
  if (act === '重命名') renameDoc()
  else if (act === '复制') void duplicateDoc()
  else if (act === '删除') askDelete()
}

/** 确认框的两颗按钮（键盘与鼠标共用，模板里不写字面量表达式） */
function confirmCancel(): void {
  confirmState.value = null
}
function confirmOk(): void {
  confirmState.value?.ok()
}

/** 确认框的按键归属（0 = 取消，1 = 确定；ESC / Q 都当取消） */
function confirmPad(a: PadAction): boolean {
  if (a === 'cancel' || a === 'back') {
    confirmCancel()
    return true
  }
  if (a === 'confirm') {
    if (nativeOwnsEnter()) return false
    if (confirmFocus.index.value === 0) confirmCancel()
    else confirmOk()
    return true
  }
  if (a === 'left' || a === 'right') {
    const next = spatialIndex(confirmFocus.index.value, a, 2, 2)
    if (next === null) return false
    dropNativeFocus()
    confirmFocus.set(next)
    return true
  }
  return false
}

/** 面板里的按键归属 */
/**
 * 预览滚动（用户反馈：预览框不支持 WASD，要与编辑框交互一致）。
 *
 * 为什么需要它：`W A S D` 与方向键在内核里**是同一组动作**（`up/left/down/right`），
 * 而预览是只读容器 —— 方向键本来由浏览器原生滚动，WASD 却什么也不做，两边手感不一致。
 * 这里把四个方向统一接过来自己滚（`PageUp/PageDown` 仍留给浏览器整页滚），
 * 于是"焦点在预览上"时方向键与 WASD 是同一种操作。
 *
 * 认的是**当前焦点所在的预览容器**（宽屏那份与窄屏面板那份用的是同一个 testid），
 * 焦点不在预览上就不接管 —— 编辑区里的方向键照旧归浏览器与 textarea。
 */
const PREVIEW_SELECTOR = '[data-testid="write-preview-body"]'
const PREVIEW_STEP = 72

function scrollPreview(direction: PadAction): boolean {
  const active = document.activeElement as HTMLElement | null
  const scroller = active?.closest(PREVIEW_SELECTOR) as HTMLElement | null
  if (!scroller) return false
  const horizontal = direction === 'left' || direction === 'right'
  const step = direction === 'up' || direction === 'left' ? -PREVIEW_STEP : PREVIEW_STEP
  scroller.scrollBy(horizontal ? { left: step } : { top: step })
  return true
}

function panelPad(a: PadAction, which: Panel): boolean {
  // 两个专用快捷键在面板里同样生效：面板开着时想存一份草稿 / 直接发布是很自然的动作，
  // 不该逼用户先关面板（存/发都不依赖面板内容，动作条按钮在面板里也是同样处理的）。
  if (a === 'saveDraft') {
    saveDraft()
    return true
  }
  if (a === 'publish') {
    publish()
    return true
  }

  // 页内模态：ESC / Q 关掉自己（先例与理由见文件头）。同一个面板键再按一下也是关。
  if (a === 'cancel' || a === 'back') {
    closePanel()
    return true
  }
  if (PANEL_KEY[a] === which) {
    closePanel()
    return true
  }
  // 换到另一个面板：直接切，不要求先关。
  // 焦点口径必须跟着走（预览 → 文稿时焦点还停在马上要被卸载的预览体上，
  // 不收回外壳那一下键盘就掉线了），所以切面板复用 `openPanel` 那一套，不另写一份。
  if (PANEL_KEY[a]) {
    openPanel(PANEL_KEY[a] as Panel)
    return true
  }

  if (a === 'confirm') {
    if (nativeOwnsEnter()) return false
    if (which === 'docs' || which === 'meta') return activateNavKey(which)
    return false
  }

  if (a === 'up' || a === 'down' || a === 'left' || a === 'right') {
    // 预览面板：没有可选项，四个方向（含 WASD）都用来滚预览。
    // **先于 `dropNativeFocus()` 处理** —— 开放面板时焦点就在这个滚动容器上（`openPanel`），
    // 收掉它方向键就没有滚动目标了，正文一长照样滚不动（§28.12）。
    if (which === 'preview') return scrollPreview(a)
    // 方向键一动：把焦点收回**面板容器**（不是外壳根节点，理由同上——留在面板里 Tab 才走得通）
    void nextTick(() => sheetEl.value?.focus())
    if (which === 'docs' || which === 'meta') return moveNav(which, a)
    // 预览在上面已经返回；这里兜底（新增面板时别漏掉焦点口径）
    return false
  }

  return false
}

const off = onPad((a) => {
  // 长文本弹窗开着时，页面层把按键交给它先处理。守卫必须写在**自己**这个监听器里：
  // 外壳的 `runPass` 会遍历全部同作用域监听器、不提前退出，少这一句，
  // 弹窗里按方向键会被下面的分支把焦点收回外壳，框里的键盘当场失灵（`ProfileView` 同一条）。
  if (editing.value) return longTextPad(a)
  if (confirmState.value) return confirmPad(a)
  if (panel.value) return panelPad(a, panel.value)

  if (a === 'back') {
    back()
    return true
  }

  // 基础态**不消费** ESC：全站口径是它呼出菜单，页面抢走就等于把菜单入口堵死
  // （编辑框里的 ESC 由内核拦下做「失焦」，到不了这里；见文件头的输入模型）
  if (a === 'cancel') return false

  // 两个专用快捷键（用户反馈 §62）：存草稿 / 发布。
  // 键盘路径是 `Shift+S` / `Shift+P`（正文里与不在正文里都认，见 `input/pad.ts`
  // 的 `COMBO_KEYMAP` 与内核里"非编辑目标也先问连击键"那一支）；
  // `Ctrl/⌘+S` 与 `Ctrl/⌘+Enter` 由编辑框自己接，两条并存、互不影响。
  if (a === 'saveDraft') {
    saveDraft()
    return true
  }
  if (a === 'publish') {
    publish()
    return true
  }

  // 三个面板键：焦点不在编辑框里时是 N / M / V，在正文里是 Shift+N / Shift+M / Shift+V
  // （组合键白名单就在这几个动作上，见 `input/pad.ts` 的 `COMBO_ACTIONS`）
  const which = PANEL_KEY[a]
  if (which) {
    if (which === 'preview' && !narrow.value) return false
    openPanel(which)
    return true
  }

  if (a === 'confirm') {
    // 焦点在真实按钮 / 输入框上时回车归浏览器（惯例三）
    if (nativeOwnsEnter()) return false
    return false
  }

  if (a === 'up' || a === 'down' || a === 'left' || a === 'right') {
    // 焦点在**宽屏预览**上时，四个方向（含 WASD）用来滚预览 —— 与窄屏面板、与编辑框里的
    // 滚动键手感一致（用户反馈）。此时**不能** `dropNativeFocus()`：焦点一收，滚动目标就没了。
    if (scrollPreview(a)) return true

    // 方向键在基础态的归宿（用户反馈 §62 的第三条）：
    //   ① 焦点在预览上 → 滚预览（上面那一步）；
    //   ② 其余情形 → 按布局移动（←→ 走动作条、↑ 标题框、↓ 正文）——
    //      这是"按页面布局直观切换"，不是 DOM 顺序里的依次跳。
    // 焦点在**正文里**时这些键到不了这里（可编辑目标被内核让开），所以不会干扰打字。
    if (moveByLayout(a)) return true

    // 兜底：没有可移动的目标时，收掉原生焦点、把按键还给浏览器（旧口径）
    dropNativeFocus()
    return false
  }

  return false
})
onUnmounted(off)

/* ══════════════════════ 窄屏（预览折叠成面板） ══════════════════════ */

const narrow = ref(false)
let mq: MediaQueryList | null = null

function onMqChange(event: MediaQueryListEvent): void {
  narrow.value = event.matches
  if (!event.matches && panel.value === 'preview') panel.value = null
}

onMounted(async () => {
  scrollScreenTop()
  mq = window.matchMedia('(max-width: 1100px)')
  narrow.value = mq.matches
  mq.addEventListener('change', onMqChange)

  await loadGroups()
  if (routeKey.value) await openByKey(routeKey.value)
  else {
    applyQueryGroup()
    resetForm()
  }
  await loadDocs()
})

onUnmounted(() => {
  mq?.removeEventListener('change', onMqChange)
  mq = null
})
</script>

<template>
  <div class="write">
    <SceneHead title="写作 · WRITE" :clock="clock">
      <span class="save-note px" :class="{ 'is-dirty': dirty, 'is-bad': !!saveError }" data-testid="write-status">
        {{ statusText }}
      </span>
    </SceneHead>

    <!-- 页面自带可见一级标题（`App.vue` 的 SELF_TITLED_SCENES 里有 write，外壳不发隐藏 h1） -->
    <h1 class="page-title px px-36 px-display">写作台</h1>

    <!-- 面板与动作条：鼠标路径与键盘路径共用同一批按钮 -->
    <div class="write-bar px">
      <button
        type="button"
        class="bar-btn focusable"
        :class="{ 'is-focused': isBarFocused('docs') }"
        data-testid="write-open-docs"
        title="文稿（N）"
        @click="pickPanel('docs')"
      >
        文稿 <i class="kbd">N</i>
      </button>
      <button
        type="button"
        class="bar-btn focusable"
        :class="{ 'is-focused': isBarFocused('meta') }"
        data-testid="write-open-meta"
        title="资料（M）"
        @click="pickPanel('meta')"
      >
        资料 <i class="kbd">M</i>
      </button>
      <button
        v-if="narrow"
        type="button"
        class="bar-btn focusable"
        :class="{ 'is-focused': isBarFocused('preview') }"
        data-testid="write-open-preview"
        title="预览（V）"
        @click="pickPanel('preview')"
      >
        预览 <i class="kbd">V</i>
      </button>

      <span class="bar-group px">
        <span class="bar-chip">{{ activeGroup ? activeGroup.name : '全部' }}</span>
        <span class="bar-chip">{{ status === 'published' ? '已发布' : '草稿' }}</span>
      </span>

      <span class="bar-tail">
        <a
          v-if="canView"
          class="bar-btn focusable"
          :class="{ 'is-focused': isBarFocused('view') }"
          data-testid="write-view"
          :href="viewHref"
          @click.prevent="goView()"
        >
          查看
        </a>
        <button
          type="button"
          class="bar-btn focusable"
          :class="{ 'is-focused': isBarFocused('save') }"
          :disabled="busy"
          data-testid="write-save"
          @click="saveDraft()"
        >
          存草稿
        </button>
        <button
          type="button"
          class="bar-btn is-primary focusable"
          :class="{ 'is-focused': isBarFocused('publish') }"
          :disabled="busy"
          data-testid="write-publish"
          @click="publish()"
        >
          {{ status === 'published' ? '更新' : '发布' }}
        </button>
      </span>
    </div>

    <p v-if="loadError" class="note px is-bad" data-testid="write-load-error">{{ loadError }}</p>
    <p v-if="uploadNote" class="note px">{{ uploadNote }}</p>

    <!-- 标题行：文章标题（单行；「重命名」就是把焦点交给它）+ 右侧的「简介」入口。
         `label` 只裹标题框 —— 把按钮也裹进去，点它会连带把焦点丢给标题框。 -->
    <div class="title-row">
      <label class="title-label">
        <span class="sr-only">文章标题</span>
        <input
          ref="titleEl"
          v-model="title"
          class="title-input px"
          type="text"
          placeholder="文章标题"
          data-testid="write-title"
        />
      </label>
      <button
        :id="INTRO_BTN_ID"
        ref="introEl"
        type="button"
        class="bar-btn focusable intro-btn"
        data-testid="write-intro"
        title="编辑简介"
        @click="openIntro()"
      >
        简介
      </button>
    </div>

    <!-- 正文：宽屏左源码右预览；窄屏只有源码，预览走面板 -->
    <!-- 栅格列数必须跟 `narrow` 同源：窄屏下预览那一栏从 DOM 里拿掉了，
         若 `.write-split` 还留着两列，源码就只剩左半屏、右半屏空着（实测 900 下只有 403px/818px）。 -->
    <div class="write-split" :class="{ 'is-narrow': narrow }">
      <!-- 不把 `busy` 传给编辑器：那会 `disabled` 掉 textarea，自动保存每 2 秒把光标打断一次。
           编辑区任何时候都能写；「保存中」只体现为动作条按钮禁用 + 页头那行字。 -->
      <MarkdownSourceEditor
        ref="editorEl"
        v-model="content"
        class="split-source"
        @save="saveDraft()"
        @publish="publish()"
        @image="pickImage()"
      />

      <!-- 预览是只读的：`inert` 让它退出 Tab 焦点链，否则预览里的链接会接走焦点，
           用户在编辑区按 Tab 会「跳丢」在右半边。
           **`inert` 只挂里面那层包装，绝不挂滚动容器自己** —— inert 元素不参与命中测试，
           挂在容器上滚轮就再也落不到它身上，宽屏预览会彻底滚不动（用户实测反馈；
           窄屏那份当初踩过同一个坑，见 §28.12 与下面那张面板里的注释）。
           容器自己 `tabindex="0"`：与窄屏面板、审计页那个可滚动原文框同一写法，
           焦点在它身上时方向键 / PgUp / PgDn / 空格走浏览器原生滚动。 -->
      <aside v-if="!narrow" class="split-preview" data-testid="write-preview">
        <div class="preview-head px">预览</div>
        <div
          class="preview-body"
          tabindex="0"
          role="group"
          aria-label="预览正文（只读，可滚动）"
          data-testid="write-preview-body"
        >
          <div inert>
            <MarkdownBody :source="content" />
          </div>
        </div>
      </aside>
    </div>

    <div class="keybar px">
      <span class="kb"><i class="kbd">TAB</i> 出正文</span>
      <span class="kb"><i class="kbd">ESC</i> 失焦</span>
      <span class="kb"><i class="kbd">Shift</i>+<i class="kbd">N</i> 文稿</span>
      <span class="kb"><i class="kbd">Shift</i>+<i class="kbd">M</i> 资料</span>
      <span class="kb" v-if="narrow"><i class="kbd">Shift</i>+<i class="kbd">V</i> 预览</span>
      <!-- 两个专用快捷键（§62）：正文里与不在正文里都认；Ctrl 那两条由编辑框自己接 -->
      <span class="kb"><i class="kbd">Shift</i>+<i class="kbd">S</i> 存草稿</span>
      <span class="kb"><i class="kbd">Shift</i>+<i class="kbd">P</i> 发布</span>
      <span class="kb tail-hint"><i class="kbd">Ctrl</i>+<i class="kbd">S</i>/<i class="kbd">↵</i> 同样可用</span>
      <span class="kb tail"><i class="kbd">Q</i> 返回 · <i class="kbd">P</i> 菜单</span>
    </div>

    <!-- ══════════ 覆盖面板 ══════════ -->
    <div v-if="panel" class="sheet-mask" @click.self="closePanel()">
      <section
        ref="sheetEl"
        class="sheet px"
        tabindex="-1"
        data-focus-trap="cycle"
        :class="`is-${panel}`"
        role="dialog"
        aria-modal="true"
        :aria-label="PANEL_TITLE[panel]"
        :data-testid="`write-panel-${panel}`"
      >
        <header class="sheet-head">
          <h2 class="sheet-title">{{ PANEL_TITLE[panel] }}</h2>
          <button
            type="button"
            class="bar-btn focusable"
            :class="{ 'is-focused': activeNav === 'close' }"
            data-nav="close"
            data-testid="write-panel-close"
            @mouseenter="hoverNav('close')"
            @click="closePanel()"
          >
            ✕ 关闭
          </button>
        </header>

        <!-- ── 文稿 ── -->
        <template v-if="panel === 'docs'">
          <div class="sheet-row">
            <button
              type="button"
              class="chip focusable"
              :class="{ on: activeGroupId === '', 'is-focused': activeNav === 'grp:all' }"
              data-nav="grp:all"
              data-testid="write-group-all"
              @mouseenter="hoverNav('grp:all')"
              @click="selectDocsGroup('')"
            >
              全部
            </button>
            <button
              v-for="g in groups"
              :key="g.id"
              type="button"
              class="chip focusable"
              :class="{
                on: g.id === activeGroupId,
                'is-focused': activeNav === `grp:${g.id}`,
              }"
              :data-nav="`grp:${g.id}`"
              :data-testid="`write-group-${g.id}`"
              @mouseenter="hoverNav(`grp:${g.id}`)"
              @click="selectDocsGroup(g.id)"
            >
              {{ g.name }}
            </button>
            <button
              type="button"
              class="chip is-add focusable"
              :class="{ 'is-focused': activeNav === 'grp:new' }"
              data-nav="grp:new"
              data-testid="write-group-new"
              @mouseenter="hoverNav('grp:new')"
              @click="newGroupOpen = !newGroupOpen"
            >
              ＋ 新建分组
            </button>
          </div>

          <div v-if="newGroupOpen" class="sheet-row">
            <input
              v-model="newGroupName"
              class="field px focusable"
              :class="{ 'is-focused': activeNav === 'grp:name' }"
              type="text"
              placeholder="分组名"
              aria-label="新分组名"
              data-nav="grp:name"
              data-testid="write-group-name"
              @keydown.enter.prevent="runCreateGroup()"
            />
            <button
              type="button"
              class="chip focusable"
              :class="{ 'is-focused': activeNav === 'grp:create' }"
              data-nav="grp:create"
              data-testid="write-group-create"
              @mouseenter="hoverNav('grp:create')"
              @click="runCreateGroup()"
            >
              建
            </button>
          </div>
          <p v-if="groupNote" class="note px is-bad">{{ groupNote }}</p>

          <div class="sheet-row">
            <button
              type="button"
              class="tab focusable"
              :class="{
                on: docsTab === 'published',
                'is-focused': activeNav === 'tab:published',
              }"
              data-nav="tab:published"
              data-testid="write-tab-published"
              @mouseenter="hoverNav('tab:published')"
              @click="docsTab = 'published'"
            >
              文章 {{ countIn('published') }}
            </button>
            <button
              type="button"
              class="tab focusable"
              :class="{ on: docsTab === 'draft', 'is-focused': activeNav === 'tab:draft' }"
              data-nav="tab:draft"
              data-testid="write-tab-draft"
              @mouseenter="hoverNav('tab:draft')"
              @click="docsTab = 'draft'"
            >
              草稿 {{ countIn('draft') }}
            </button>
          </div>

          <p v-if="docsState === 'loading'" class="note px">读取中…</p>
          <p v-else-if="docsState === 'error'" class="note px is-bad">文稿读不到：{{ docsError }}</p>

          <ul class="doc-list">
            <li>
              <button
                type="button"
                class="doc focusable"
                :class="{ 'is-focused': activeNav === 'new' }"
                data-nav="new"
                data-nav-start
                data-testid="write-doc-new"
                @mouseenter="hoverNav('new')"
                @click="newDoc()"
              >
                <span class="doc-title">＋ 新建文章</span>
              </button>
            </li>
            <li v-for="d in docsInGroup" :key="d.id">
              <button
                type="button"
                class="doc focusable"
                :class="{
                  on: d.id === postId,
                  'is-focused': activeNav === `doc:${d.id}`,
                }"
                :data-nav="`doc:${d.id}`"
                :data-testid="`write-doc-${d.id}`"
                @mouseenter="hoverNav(`doc:${d.id}`)"
                @click="openDoc(d)"
              >
                <span class="doc-state" :class="d.status">{{ d.status === 'draft' ? '草' : '发' }}</span>
                <span class="doc-title">{{ d.title || '无标题' }}</span>
                <span class="doc-meta">{{ shortDate(d.created_at) }}</span>
              </button>
            </li>
            <li v-if="docsHasMore">
              <button
                type="button"
                class="doc focusable"
                :class="{ 'is-focused': activeNav === 'more' }"
                data-nav="more"
                data-testid="write-docs-more"
                :disabled="docsMoreLoading"
                @mouseenter="hoverNav('more')"
                @click="loadMoreDocs()"
              >
                <span class="doc-title">{{ docsMoreLoading ? '读取中…' : '加载更多' }}</span>
                <span class="doc-meta">{{ docsInGroup.length }} / {{ docsTotal }}</span>
              </button>
            </li>
          </ul>
          <p v-if="docsMoreError" class="note px is-bad">加载更多失败：{{ docsMoreError }}</p>
          <p v-if="docsState !== 'loading' && docsInGroup.length === 0" class="note px">
            {{ docsTab === 'draft' ? '这个分组还没有草稿。' : '这个分组还没有已发布的文章。' }}
          </p>
        </template>

        <!-- ── 资料 ── -->
        <template v-else-if="panel === 'meta'">
          <section class="meta-block">
            <h3 class="meta-h">标签</h3>
            <div class="tag-row">
              <span v-for="t in tags" :key="t" class="tag">
                {{ t }}
                <button
                  type="button"
                  class="tag-x focusable"
                  :class="{ 'is-focused': activeNav === `tagrm:${t}` }"
                  :aria-label="`移除标签 ${t}`"
                  :data-nav="`tagrm:${t}`"
                  :data-testid="`write-tag-remove-${t}`"
                  @mouseenter="hoverNav(`tagrm:${t}`)"
                  @click="removeTag(t)"
                >
                  ✕
                </button>
              </span>
              <input
                v-model="tagInput"
                class="field px is-small focusable"
                :class="{ 'is-focused': activeNav === 'tag-input' }"
                type="text"
                placeholder="加标签…"
                aria-label="给文章加标签"
                data-nav="tag-input"
                data-nav-start
                data-testid="write-tag-input"
                @focus="loadTags()"
                @keydown.enter.prevent="commitTag()"
                @keydown.down.prevent="moveTagCursor(1)"
                @keydown.up.prevent="moveTagCursor(-1)"
              />
              <button
                type="button"
                class="chip focusable"
                :class="{ 'is-focused': activeNav === 'tag-add' }"
                data-nav="tag-add"
                data-testid="write-tag-add"
                @mouseenter="hoverNav('tag-add')"
                @click="commitTag()"
              >
                加
              </button>
            </div>

            <!-- 已有标签的口子：输入框空着时给「常用的几枚」，打字时按包含过滤。
                 光靠手打，站上已有的同义标签会越攒越乱（旧版也只有「打字才出建议」这一层）。 -->
            <div v-if="tagPicker.length" class="tag-suggest" data-testid="write-tag-suggest">
              <span class="tag-suggest-note">{{ tagInput.trim() ? '匹配到' : '从已有标签选' }}</span>
              <button
                v-for="(s, i) in tagPicker"
                :key="s.name"
                type="button"
                class="chip focusable"
                :class="{
                  on: i === tagCursor,
                  'is-focused': activeNav === `tagsug:${s.name}`,
                }"
                :data-nav="`tagsug:${s.name}`"
                :data-testid="`write-tag-suggest-${s.name}`"
                @mouseenter="hoverTagSuggest(i, s.name)"
                @click="addTag(s.name)"
              >
                {{ s.name }}<i class="tag-count">{{ s.post_count }}</i>
              </button>
            </div>
            <p v-else-if="tagInput.trim()" class="meta-note">
              按 <i class="kbd">Enter</i> 新建「{{ tagInput.trim() }}」
            </p>
          </section>

          <section class="meta-block">
            <h3 class="meta-h">封面</h3>
            <div v-if="cover" class="cover">
              <img :src="cover" alt="封面" class="img-frame" />
              <button
                type="button"
                class="chip focusable"
                :class="{ 'is-focused': activeNav === 'cover:remove' }"
                data-nav="cover:remove"
                data-testid="write-cover-remove"
                @mouseenter="hoverNav('cover:remove')"
                @click="cover = null"
              >
                移除封面
              </button>
            </div>
            <button
              v-else
              type="button"
              class="chip focusable"
              :class="{ 'is-focused': activeNav === 'cover:pick' }"
              data-nav="cover:pick"
              data-testid="write-cover-pick"
              @mouseenter="hoverNav('cover:pick')"
              @click="coverInput?.click()"
            >
              上传封面
            </button>
          </section>

          <section class="meta-block">
            <h3 class="meta-h">分组归属</h3>
            <select
              class="field px focusable"
              :class="{ 'is-focused': activeNav === 'group:select' }"
              :value="postGroupId ?? ''"
              aria-label="分组归属"
              data-nav="group:select"
              data-testid="write-group-select"
              @mouseenter="hoverNav('group:select')"
              @change="moveToGroup(($event.target as HTMLSelectElement).value)"
            >
              <option value="">未分组</option>
              <option v-for="g in groups" :key="g.id" :value="g.id">{{ g.name }}</option>
            </select>
          </section>

          <section class="meta-block">
            <h3 class="meta-h">文章操作</h3>
            <div class="meta-acts">
              <button
                v-for="(act, i) in META_ACTS"
                :key="act"
                type="button"
                class="chip focusable"
                :class="{
                  'is-focused': activeNav === `act:${i}`,
                  'is-danger': act === '删除',
                }"
                :data-nav="`act:${i}`"
                :disabled="!postId"
                :data-testid="`write-act-${i}`"
                @mouseenter="hoverNav(`act:${i}`)"
                @click="runMetaByIndex(i)"
              >
                {{ act }}
              </button>
            </div>
            <p v-if="!postId" class="note px">新稿还没有存过，重命名 / 复制 / 删除要等第一次保存之后。</p>
          </section>
        </template>

        <!-- ── 预览（窄屏） ──
             `inert` 只挂里面那层包装，**不挂滚动容器自己**：inert 元素不参与命中测试，
             挂在容器上滚轮就再也落不到它身上，正文一长就滚不动（真机实测，见 §28.12）。
             容器自己 `tabindex="0"`（与审计页那个可滚动原文框同一写法）：开面板时把原生焦点
             交给它，方向键 / PageUp / PageDown / 空格才走浏览器原生滚动。 -->
        <template v-else>
          <div
            ref="previewBody"
            class="preview-body is-sheet"
            tabindex="0"
            role="group"
            aria-label="预览正文（只读，可滚动）"
            data-testid="write-preview-body"
          >
            <div class="preview-inert" inert>
              <MarkdownBody :source="content" />
            </div>
          </div>
        </template>
      </section>
    </div>

    <!-- ══════════ 二次确认（页内模态） ══════════ -->
    <div v-if="confirmState" class="sheet-mask" @click.self="confirmCancel()">
      <section class="confirm px" role="dialog" aria-modal="true" aria-label="请确认" data-testid="write-confirm">
        <p class="confirm-text">{{ confirmState.text }}</p>
        <div class="confirm-acts">
          <button
            type="button"
            class="chip focusable"
            :class="{ 'is-focused': confirmFocus.index.value === 0 }"
            data-testid="write-confirm-cancel"
            @mouseenter="confirmFocus.hover(0)"
            @click="confirmCancel()"
          >
            取消
          </button>
          <button
            type="button"
            class="chip is-danger focusable confirm-ok"
            :class="{ 'is-focused': confirmFocus.index.value === 1 }"
            data-testid="write-confirm-ok"
            @mouseenter="confirmFocus.hover(1)"
            @click="confirmOk()"
          >
            确定
          </button>
        </div>
      </section>
    </div>

    <!-- ══════════ 通告（打字机，走外壳同款对话组件） ══════════ -->
    <PixelDialog
      v-if="noticeLines"
      speaker="写作台"
      :lines="noticeLines"
      @done="noticeLines = null"
      @close="noticeLines = null"
    />

    <!-- 两个隐藏的文件选择器：只由页面按钮用 .click() 唤起（键盘路径走那两颗按钮）。
         tabindex="-1" 是必须的 —— 它们是可见性为 0 的 input，能被原生 Tab 停靠，
         键盘用户会看到焦点"消失"一下（正文尾部按 Tab 就会撞上）。
         正文里的 Tab 已被 `MarkdownSourceEditor` 接去插入条，这里再堵上最后的漏洞。 -->
    <input
      ref="imageInput"
      class="sr-file"
      type="file"
      accept="image/*"
      tabindex="-1"
      aria-label="选择正文图片"
      data-testid="write-image-input"
      @change="onImagePicked"
    />
    <input
      ref="coverInput"
      class="sr-file"
      type="file"
      accept="image/*"
      tabindex="-1"
      aria-label="选择封面图片"
      data-testid="write-cover-input"
      @change="onCoverPicked"
    />

    <!-- 简介：设置页那块同一张长文本画布（`useLongText` 是唯一的开关，非空就是开着）。
         遮罩点击不关闭是有意的 —— 框里可能写着几百字，一次误点不该丢。 -->
    <TextEditorDialog
      v-if="editing"
      :label="editing.label"
      :value="editing.value"
      :maxlength="editing.maxlength"
      :placeholder="editing.placeholder"
      :mono="editing.mono"
      @save="onLongSave"
      @close="closeLongText"
    />
  </div>
</template>

<style scoped>
.write {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding: 18px 26px 0;
  gap: 10px;
}

.page-title {
  margin: 0;
  color: var(--blue-700);
  font-size: var(--px-lg);
}

.save-note {
  color: var(--ink-soft);
}

.save-note.is-dirty {
  color: var(--blue-600);
}

.save-note.is-bad,
.note.is-bad {
  color: var(--blue-700);
}

/* 面板容器拿原生焦点（为了 Tab 陷阱），但它不是可交互控件：不要画焦点环 */
.sheet:focus {
  outline: none;
}

/* ── 动作条 ── */
/*
 * 动作条的层级**分两种形态**（用户两轮反馈都要满足）：
 *
 * · **大屏**：面板是屏幕中央的对话框（实测 1280 下动作条 113~165、面板 220~580，**两者不重叠**），
 *   所以把动作条抬到遮罩（`z-index: 200`）之上：鼠标点另一颗面板按钮**一下就切**，
 *   与键盘「换面板直接切」一致（`pickPanel` 负责「点同一个 = 关」）。
 *   原先它与页面其余部分一样被遮罩盖住，第一下点到的是遮罩（只负责关），要点第二下。
 * · **窄屏**：面板铺满屏幕，若动作条还浮在遮罩之上，就会**盖在面板上方**（用户实测反馈）。
 *   所以窄屏回到普通文档层，乖乖被遮罩盖住 —— 要换面板先关掉当前的，符合"面板即整屏"的形态。
 *
 * 断点必须与 `onMounted` 里那个 `matchMedia('(max-width: 1100px)')` **保持一致**，
 * 否则 JS 的 `narrow` 与 CSS 的形态会打架。
 */
.write-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  border: 3px solid var(--blue-300);
  background: var(--blue-100);
  padding: 7px 9px;
}

/* 大屏：抬到**页内**遮罩之上（窄屏保持普通文档层，见上面那段说明）。
   注意是 151 而不是 201 —— 要留在外壳弹窗（200 / 240）**之下**，否则暂停菜单一开，
   动作条会亮在变暗的背景之上。 */
@media (min-width: 1101px) {
  .write-bar {
    position: relative;
    z-index: 151;
  }
}

.bar-btn {
  font: inherit;
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  background: var(--paper);
  color: var(--blue-700);
  border: 2px solid var(--blue-400);
  padding: 3px 9px;
  cursor: pointer;
  text-decoration: none;
}

.bar-btn:hover {
  background: var(--blue-200);
}

.bar-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.bar-btn.is-primary {
  background: var(--blue-500);
  color: var(--paper);
  border-color: var(--blue-600);
}

.bar-group {
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

.bar-chip {
  font-size: 12px;
  color: var(--blue-600);
  border: 2px dashed var(--blue-300);
  padding: 2px 7px;
}

.bar-tail {
  margin-left: auto;
  display: inline-flex;
  gap: 8px;
  align-items: center;
}

.note {
  margin: 0;
  font-size: 12px;
  color: var(--ink-soft);
}

/* ── 标题行（标题框 + 简介入口） ── */
/*
 * 一行两格：标题框吃掉剩余宽度，右边那颗「简介」按钮**贴着标题框同高**（`stretch`）——
 * 它是这一行的配角，但高度对齐才像同一个控件组，不然会在标题框旁边缩成一颗小疙瘩。
 * 按钮本身不另写外观：`.bar-btn` 就是这一页的按钮（`.focusable` 那套焦点视觉也不许重写，
 * 见 `pixel.css` 第 8 节）。
 */
.title-row {
  display: flex;
  align-items: stretch;
  gap: 8px;
}

.title-label {
  flex: 1 1 auto;
  min-width: 0;
}

.intro-btn {
  flex: 0 0 auto;
}

.title-input {
  width: 100%;
  font-family: 'ArkPixel', 'Noto Sans Mono', monospace;
  font-size: var(--px-md);
  color: var(--ink);
  background: var(--paper);
  border: 3px solid var(--blue-300);
  padding: 8px 10px;
  outline: none;
}

.title-input:focus {
  border-color: var(--blue-500);
}

/* ── 正文 / 预览分屏 ── */
.write-split {
  flex: 1 1 auto;
  min-height: 360px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
  align-items: stretch;
}

/* 窄屏（`narrow` 为真、预览改成覆盖面板）：一列到底，源码独占全宽 */
.write-split.is-narrow {
  grid-template-columns: minmax(0, 1fr);
}

.split-source,
.split-preview {
  min-height: 0;
  min-width: 0;
}

.split-preview {
  display: flex;
  flex-direction: column;
  border: 3px solid var(--blue-300);
  background: var(--paper);
}

.preview-head {
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--blue-700);
  background: var(--blue-100);
  border-bottom: 3px solid var(--blue-300);
  padding: 4px 8px;
}

.preview-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px;
}

.preview-body.is-sheet {
  padding: 0;
}

/* ── 键位提示 ── */
.keybar {
  position: sticky;
  bottom: 0;
  margin-top: auto;
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  background: var(--paper-alt);
  border-top: 2px solid var(--blue-200);
  padding: 6px 10px;
  color: var(--ink-faint);
  font-size: 12px;
  z-index: 5;
}

.kb {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.kb .kbd {
  color: var(--ink-soft);
  border-color: var(--blue-300);
  background: var(--paper);
  padding: 0 4px;
}

.kb.tail {
  margin-left: auto;
}

/* ── 覆盖面板 / 二次确认（页内模态，同一张遮罩） ──
   位置口径抄 `AdminLinksView` 的 `.del-mask`（P5 已定稿的页内模态先例）：fixed 铺满视口。
   不用 absolute —— `.screen-inner` 是可滚动容器，absolute 的 inset:0 会跟着内容滚走，
   正文一长就只剩半张遮罩。遮罩盖住 `.deck` 属页内模态的正常代价，关门即恢复。 */
.sheet-mask {
  position: fixed;
  inset: 0;
  /*
   * 层级要**卡在外壳弹窗之下**（用户反馈：暂停菜单开着时动作条亮着、别的都暗了）。
   * 外壳的遮罩是 200（`PauseMenu.vue`），登录 / 设置框是 240；页内遮罩选 150、
   * 动作条选 151（见下）—— 这样三件事同时成立：
   *   ① 页内遮罩盖得住页面内容（CRT 那两层是 100 / 101）；
   *   ② 动作条盖得住**页内**遮罩（鼠标点另一颗面板按钮一下就切，§55）；
   *   ③ 外壳弹窗（200 / 240）盖得住动作条 —— 暂停菜单一开，动作条与其它背景一起变暗。
   * 原先页内遮罩是 200、动作条 201，于是动作条跑到了暂停菜单遮罩之上（就是这次的反馈）。
   */
  z-index: 150;
  background: var(--veil-deep);
  display: grid;
  place-items: center;
  padding: 20px;
}

.sheet {
  width: min(720px, 100%);
  max-height: 100%;
  overflow-y: auto;
  background: var(--paper);
  border: 4px solid var(--edge);
  padding: 12px 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sheet.is-docs {
  width: min(620px, 100%);
}

.sheet-head {
  display: flex;
  align-items: center;
  gap: 10px;
  border-bottom: 2px solid var(--blue-300);
  padding-bottom: 8px;
}

.sheet-title {
  margin: 0;
  font-size: var(--px-md);
  color: var(--blue-700);
}

.sheet-head .bar-btn {
  margin-left: auto;
}

.sheet-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.chip,
.tab {
  font: inherit;
  font-size: 12px;
  background: var(--paper);
  color: var(--blue-700);
  border: 2px solid var(--blue-400);
  padding: 2px 8px;
  cursor: pointer;
}

.chip:hover,
.tab:hover {
  background: var(--blue-200);
}

.chip.on,
.tab.on {
  background: var(--blue-500);
  color: var(--paper);
  border-color: var(--blue-600);
}

.chip:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.chip.is-danger {
  border-color: var(--blue-400);
  color: var(--blue-700);
}

/* 破坏性确认键：深墨蓝实底反白；聚焦时保持深底反白，焦点光标改反白 */
.confirm .chip.confirm-ok {
  background-color: var(--ink);
  border-color: var(--ink);
  color: var(--paper);
}

.confirm .chip.confirm-ok:hover,
.confirm .chip.confirm-ok:is(.is-focused, :focus-visible) {
  background-color: var(--ink);
  border-color: var(--ink);
  color: var(--paper);
}

.confirm .chip.confirm-ok:is(.is-focused, :focus-visible)::before,
.confirm .chip.confirm-ok:is(.is-focused, :focus-visible)::after {
  background: var(--paper);
}

.field {
  font: inherit;
  font-size: 12px;
  background: var(--paper);
  color: var(--ink);
  border: 2px solid var(--blue-400);
  padding: 3px 6px;
  outline: none;
}

.field.is-small {
  width: 120px;
}

/* ── 篇目列表 ── */
.doc-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.doc {
  font: inherit;
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  text-align: left;
  background: var(--paper);
  color: var(--ink);
  border: 2px solid var(--blue-300);
  padding: 5px 8px;
  cursor: pointer;
}

.doc:hover {
  background: var(--blue-100);
}

.doc.on {
  border-color: var(--blue-600);
  background: var(--blue-100);
}

.doc-state {
  flex: 0 0 auto;
  font-size: 11px;
  border: 1.5px solid var(--blue-400);
  color: var(--blue-600);
  padding: 0 4px;
}

.doc-state.draft {
  border-color: var(--ink-faint);
  color: var(--ink-faint);
}

.doc-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}

.doc-meta {
  flex: 0 0 auto;
  font-size: 11px;
  color: var(--ink-faint);
}

/* ── 资料面板 ── */
.meta-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border-top: 2px dashed var(--blue-200);
  padding-top: 8px;
}

.meta-block:first-of-type {
  border-top: 0;
  padding-top: 0;
}

.meta-h {
  margin: 0;
  font-size: 12px;
  color: var(--blue-600);
}

.tag-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  background: var(--blue-100);
  border: 2px solid var(--blue-300);
  color: var(--blue-700);
  padding: 1px 4px 1px 6px;
}

.tag-x {
  font: inherit;
  font-size: 11px;
  background: none;
  border: 0;
  color: var(--blue-600);
  cursor: pointer;
  padding: 0 2px;
}

.tag-suggest {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.tag-suggest-note {
  font-size: 12px;
  color: var(--ink-faint);
}

/* 高亮的那一枚与面板里自绘的焦点环同一套视觉（`.chip.on` 就是被选中态） */
.tag-suggest .chip.on {
  background: var(--blue-500);
  border-color: var(--blue-600);
  color: var(--paper);
}

.tag-count {
  font-style: normal;
  font-size: 11px;
  margin-left: 4px;
  opacity: 0.75;
}

.meta-note {
  font-size: 12px;
  color: var(--ink-faint);
  margin: 0;
}

.cover {
  display: flex;
  align-items: center;
  gap: 10px;
}

.cover img {
  width: 140px;
  height: 84px;
  object-fit: cover;
}

.meta-acts {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

/* ── 确认框 ── */
.confirm {
  width: min(520px, 100%);
  background: var(--paper);
  border: 4px solid var(--ink);
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.confirm-text {
  margin: 0;
  font-size: 14px;
  color: var(--ink);
}

.confirm-acts {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
}

/* 视觉隐藏：屏幕阅读器用的一级标签与文件选择器（与外壳 `.sr-heading` 同一套写法） */
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}

.sr-file {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
</style>
