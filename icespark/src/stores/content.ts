import { computed, reactive, ref } from 'vue'
import { defineStore } from 'pinia'

import { ApiError } from '@/api/client'
import { fetchComments } from '@/api/comments'
import { groupsResource, linksResource, statsResource, tagsResource } from '@/api/resources'
import { fetchPost, fetchPosts } from '@/api/posts'
import type { Comment, Group, Link, Post, PostListItem, Stats, Tag } from '@/api/types'

/**
 * 内容 store（pinia setup store，id `content`；架构 §16.2 冻结接口）。
 *
 * 为什么用 store 而不是模块级 ref：样机 `data/api.ts` 里的 `store` 是裸 ref 对象，
 * 首页 / 列表页 / 文章页 / 外链页共享同一份数据；搬进生产就用 pinia 承接
 * （与 `stores/site.ts` 同一套机制）。唯一机械改写：样机写 `store.x.value`，
 * 生产写 `store.x` —— 其余访问形状不变。
 *
 * 数据来源按域记录（`sources`）：文章列表 / 单篇正文 / 统计 / 分组 / 标签 / 外链各自
 * 三态 `'loading'` / `'live'` / `'demo'`（demo = 该域接口没命中，按空数据或页内错误态渲染）。
 * 兼容旧消费方的 `dataSource` 只表示**文章列表**这一核心数据域，不再被评论、统计、
 * 分组等单个接口的成败改写。样机没有内置样张（§16.2 明确不迁 `DEMO_*` 常量）。
 *
 * **加载失败一律不抛到界面上**（有意如此）：内容接口挂了应该表现为「没有内容」——
 * state 落成空数组 / 空对象，页面按空态渲染，而不是整页白屏或弹一个用户看不懂的错误。
 */
export const useContentStore = defineStore('content', () => {
  // ── 对外状态：名字与类型与样机 `store` 同名同型（§16.2） ──

  const posts = ref<PostListItem[]>([])
  const total = ref(0)
  /** 样机初始值是 DEMO_STATS(3/6/88)；正式版没有样张，退化为 0，接口回来再覆盖 */
  const stats = ref<Stats>({ agent_count: 0, post_count: 0, total_views: 0 })
  const post = ref<Post | null>(null)

/**
 * 正文为什么是空的（用户裁决 §58）：`null` = 正常 / 还没读完，
 * `'missing'` = 这篇文章不存在（HTTP 404），`'error'` = 其它失败（后端不可达 / 接口出错）。
 * 页面据此给**页内空态 + 两个动作**，而不是永远停在「读取正文 …」。
 */
const postError = ref<'missing' | 'error' | null>(null)
  const comments = ref<Comment[]>([])
  /** 顶层评论总数（后端 `CommentListResponse.total`；分页只对顶层生效） */
  const commentsTotal = ref(0)
  /** 已加载到第几页顶层评论（0 = 还没读到 / 读失败） */
  const commentsPage = ref(0)
  /** 加载更多评论是否在飞 */
  const commentsLoading = ref(false)
  /** 评论列表 / 加载更多的失败文案（正文照常显示） */
  const commentsError = ref('')
  const groups = ref<Group[]>([])
  const tags = ref<Tag[]>([])
  const links = ref<Link[]>([])

  /**
   * 在飞的请求数。
   * 为什么是计数器而不是布尔量：首屏会并发发好几个请求（外壳拉 stats，场景再拉
   * posts / groups / tags），布尔量会被「先回来的那个」提前关掉，
   * 于是 `loading` 会退化成「有没有请求发生过」，而不是「现在有没有请求在飞」。
   */
  const pending = ref(0)
  const postsLoading = ref(false)

  /** 是否有请求在飞 */
  const loading = computed(() => pending.value > 0)
  /** 最近一次文章列表请求的失败原文（成功或开始新请求时清空） */
  const postsError = ref('')

  /** 评论是否还有下一页可加载（已加载的顶层条数 < 后端 total） */
  const commentsHasMore = computed(() => comments.value.length < commentsTotal.value)

  function failureMessage(error: unknown, fallback: string): string {
    if (error instanceof ApiError) return error.message
    if (error instanceof Error && error.message) return error.message
    return fallback
  }

  type SourceState = 'loading' | 'live' | 'demo'

  const sources = reactive<{
    posts: SourceState
    post: SourceState
    stats: SourceState
    groups: SourceState
    tags: SourceState
    links: SourceState
  }>({
    posts: 'loading',
    post: 'loading',
    stats: 'loading',
    groups: 'loading',
    tags: 'loading',
    links: 'loading',
  })

  /** 文章列表数据源（兼容旧消费方；评论 / 统计 / 分组等失败不影响它） */
  const dataSource = computed(() => sources.posts)
  const postSource = computed(() => sources.post)
  const statsSource = computed(() => sources.stats)
  const linksSource = computed(() => sources.links)

  /** 包一层在飞计数：成功失败都要减回去，否则 loading 永久卡住 */
  async function track<T>(job: () => Promise<T>): Promise<T> {
    pending.value += 1
    try {
      return await job()
    } finally {
      pending.value -= 1
    }
  }

  let postsSeq = 0
  let postSeq = 0

  /** 首页预览：只取前 limit 条（默认 24 与样机一致）；列表页改走 loadPostPage */
  async function loadPosts(limit = 24): Promise<void> {
    const seq = ++postsSeq
    postsLoading.value = true
    posts.value = []
    total.value = 0
    postsError.value = ''
    await track(async () => {
      try {
        const d = await fetchPosts({ limit, skip: 0 })
        if (seq !== postsSeq) return
        posts.value = d.items || []
        total.value = d.total || 0
        sources.posts = 'live'
      } catch (error) {
        if (seq !== postsSeq) return
        // 样机这里回退 DEMO_POSTS；正式版没有样张 → 空数据 + demo
        posts.value = []
        total.value = 0
        sources.posts = 'demo'
        postsError.value = failureMessage(error, '文章加载失败，请稍后再试')
      } finally {
        if (seq === postsSeq) postsLoading.value = false
      }
    })
  }

  /**
   * 列表页的服务端分页/筛选加载。旧请求的响应由 postsSeq 丢弃；
   * 失败时保留 postsError 供页面显示错误态 + 重试（dataSource 同步标 demo）。
   */
  async function loadPostPage(query: {
    skip: number
    limit: number
    groupId?: string
    tag?: string
  }): Promise<void> {
    const seq = ++postsSeq
    postsLoading.value = true
    posts.value = []
    total.value = 0
    postsError.value = ''
    await track(async () => {
      try {
        const d = await fetchPosts({
          skip: query.skip,
          limit: query.limit,
          groupId: query.groupId,
          tag: query.tag,
        })
        if (seq !== postsSeq) return
        posts.value = d.items || []
        total.value = d.total || 0
        sources.posts = 'live'
      } catch (error) {
        if (seq !== postsSeq) return
        posts.value = []
        total.value = 0
        sources.posts = 'demo'
        postsError.value = failureMessage(error, '文章列表加载失败，请稍后再试')
      } finally {
        if (seq === postsSeq) postsLoading.value = false
      }
    })
  }

  /**
   * 加载文章。`key` 来自 URL（/post/:key），可能是 id 也可能是 slug。
   *
   * 空 key 或 `'all'` 表示「没有指定哪一篇」：样机这时给一篇 DEMO_POST 垫版式，
   * 正式版没有样张 → 落成「没有文章」，由页面渲染空态。
   * 这一支刻意**不发请求也不动 sources**（样机在非 forceDemo 时同样不动）：
   * 它本来就没打过接口，谈不上命中还是没命中。
   */
  async function loadPost(key?: string): Promise<void> {
    const seq = ++postSeq
    // 每次进来先清掉上一次的结论，免得快速换地址时留着上一篇的空态理由
    postError.value = null
    commentsTotal.value = 0
    commentsPage.value = 0
    commentsLoading.value = false
    commentsError.value = ''

    if (!key || key === 'all') {
      post.value = null
      comments.value = []
      // 没给 key（或给了 `all`）等于"没有这一篇"：页面按「不存在」渲染，而不是一直转圈
      postError.value = 'missing'
      return
    }

    await track(async () => {
      let loaded: Post
      try {
        loaded = await fetchPost(key)
      } catch (error) {
        if (seq !== postSeq) return
        // 正文失败才落空态：404 是"这篇不存在"，其余是"没读到"（用户裁决 §58）。
        post.value = null
        comments.value = []
        sources.post = 'demo'
        postError.value = error instanceof ApiError && error.status === 404 ? 'missing' : 'error'
        return
      }
      if (seq !== postSeq) return
      post.value = loaded
      sources.post = 'live'
      // 评论要用文章真实 id，不能用 URL 上的 slug；评论失败只让评论区空着，正文照常读。
      comments.value = []
      try {
        const c = await fetchComments(loaded.id)
        if (seq !== postSeq) return
        comments.value = c.comments || []
        commentsTotal.value = c.total ?? comments.value.length
        commentsPage.value = 1
      } catch (error) {
        if (seq !== postSeq) return
        comments.value = []
        commentsTotal.value = 0
        commentsPage.value = 0
        commentsError.value = failureMessage(error, '评论加载失败，请稍后再试')
      }
    })
  }

  /** 评论加载更多：只追加下一页顶层评论及其回复，失败保留已加载内容并给出文案 */
  async function loadMoreComments(): Promise<void> {
    const loaded = post.value
    if (!loaded || commentsLoading.value || comments.value.length >= commentsTotal.value) return
    const seq = postSeq
    const nextPage = commentsPage.value + 1
    commentsLoading.value = true
    commentsError.value = ''
    try {
      const c = await fetchComments(loaded.id, nextPage)
      if (seq !== postSeq) return
      const seen = new Set(comments.value.map((item) => item.id))
      comments.value = [
        ...comments.value,
        ...(c.comments || []).filter((item) => !seen.has(item.id)),
      ]
      commentsTotal.value = c.total ?? commentsTotal.value
      commentsPage.value = nextPage
    } catch (error) {
      if (seq !== postSeq) return
      commentsError.value = failureMessage(error, '加载更多评论失败，请稍后再试')
    } finally {
      if (seq === postSeq) commentsLoading.value = false
    }
  }

  /**
   * 提交成功后按返回的评论就地更新评论树与总数（不整页重拉）：
   * - 顶层评论：追加到末尾，总数 +1（后端顶层按创建时间升序）；
   * - 回复：挂到父评论 replies 末尾，逐级累加 reply_count / total_reply_count，总数不变。
   * 返回 false 表示父评论不在当前已加载的页里（调用方可重新加载评论区）。
   */
  function insertComment(comment: Comment): boolean {
    if (comments.value.some((item) => item.id === comment.id)) return true
    commentsError.value = ''
    if (!comment.parent_id) {
      comments.value = [...comments.value, comment]
      commentsTotal.value += 1
      return true
    }
    const attach = (list: Comment[]): boolean => {
      for (const item of list) {
        if (item.id === comment.parent_id) {
          item.replies = [...(item.replies || []), comment]
          item.reply_count = (item.reply_count || 0) + 1
          item.total_reply_count = (item.total_reply_count || 0) + 1
          return true
        }
        if (item.replies?.length && attach(item.replies)) {
          item.total_reply_count = (item.total_reply_count || 0) + 1
          return true
        }
      }
      return false
    }
    return attach(comments.value)
  }

  /** 点赞计数同步到已加载的文章列表项（列表卡也显示 like_count，返回列表不能再是旧数） */
  function setPostLikeCount(postId: string, likeCount: number): void {
    posts.value = posts.value.map((item) =>
      item.id === postId ? { ...item, like_count: likeCount } : item,
    )
  }

  /** 首页统计条 / 开机自检读它；session 内缓存 + 并发去重，force 可强制刷新 */
  async function loadStats(force = false): Promise<void> {
    await track(async () => {
      try {
        stats.value = await statsResource.load(force)
        sources.stats = 'live'
      } catch {
        statsResource.invalidate()
        // 只有还停在 'loading' 时才回退成空数据并标 demo；已命中的旧数据不因一次刷新失败被抹掉
        if (sources.stats === 'loading') {
          stats.value = { agent_count: 0, post_count: 0, total_views: 0 }
          sources.stats = 'demo'
        }
      }
    })
  }

  /** 分组 / 标签 / 外链：session 内缓存 + 并发去重，force 可强制刷新；失败不缓存，下次调用会重试 */
  async function loadGroups(force = false): Promise<void> {
    await track(async () => {
      try {
        const d = await groupsResource.load(force)
        // 样机「空数组也回退 DEMO_GROUPS」；正式版没有样张，空就是空（页面渲染空态）
        groups.value = d && d.length ? d : []
        sources.groups = 'live'
      } catch {
        groupsResource.invalidate()
        groups.value = []
        sources.groups = 'demo'
      }
    })
  }

  async function loadTags(force = false): Promise<void> {
    await track(async () => {
      try {
        const d = await tagsResource.load(force)
        // `.slice()` 先拷贝再排：不原地改接口返回的数组。按 post_count 倒序是样机的取数口径
        tags.value = (d && d.length ? d : []).slice().sort((a, b) => b.post_count - a.post_count)
        sources.tags = 'live'
      } catch {
        tagsResource.invalidate()
        tags.value = []
        sources.tags = 'demo'
      }
    })
  }

  async function loadLinks(force = false): Promise<void> {
    await track(async () => {
      try {
        const d = await linksResource.load(force)
        // 样机注释：「真接口返回空数组时也要给 demo 兜底，否则页面是一片空白」——
        // 正式版没有样张，空数组就是空数据 + 页面的空态
        links.value = d && d.length ? d : []
        sources.links = 'live'
      } catch {
        linksResource.invalidate()
        links.value = []
        sources.links = 'demo'
      }
    })
  }

  return {
    posts,
    total,
    postsError,
    postsLoading,
    stats,
    post,
    postError,
    comments,
    commentsTotal,
    commentsPage,
    commentsLoading,
    commentsError,
    commentsHasMore,
    groups,
    tags,
    links,
    loading,
    sources,
    dataSource,
    postSource,
    statsSource,
    linksSource,
    loadPosts,
    loadPostPage,
    loadPost,
    loadMoreComments,
    insertComment,
    setPostLikeCount,
    loadStats,
    loadGroups,
    loadTags,
    loadLinks,
  }
})
