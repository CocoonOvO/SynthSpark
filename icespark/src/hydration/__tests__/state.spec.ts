import { describe, expect, it } from 'vitest'

import { DEFAULT_SITE_CONFIG } from '@/config/defaults'
import { prepareSsrJobs, SsrJobError } from '@/hydration/job'
import { parsePublicRoute } from '@/hydration/route'
import { metaFromPayload, validateHydrationData, type HydrationPayload } from '@/hydration/state'

function postItem(n = 1, patch: Record<string, unknown> = {}) {
  return {
    id: `p-${n}`,
    slug: `post-${n}`,
    title: `文章 ${n}`,
    introduction: `简介 ${n}`,
    cover_image: `/api/download/u/images/${n}.png`,
    status: 'published',
    author_id: 'u-1',
    author_name: 'Alice',
    author_username: 'alice',
    author_avatar: null,
    author_type: 'user',
    tags: ['像素'],
    group_id: 'g-1',
    group_name: '技术笔记',
    view_count: n,
    like_count: n,
    created_at: `2026-12-0${n}T10:00:00`,
    updated_at: `2026-12-0${n}T10:00:00`,
    published_at: `2026-12-0${n}T10:00:00`,
    ...patch,
  }
}

function fullPost() {
  return {
    ...postItem(1, { slug: '中文-slug', title: '完整文章' }),
    content: '# 标题\n\n正文',
  }
}

function comment(id = 'c-1') {
  return {
    id,
    content: '评论内容',
    created_at: '2026-12-02T10:00:00',
    parent_id: null,
    author: { username: 'alice', display_name: 'Alice' },
    reply_count: 0,
    total_reply_count: 0,
    is_deleted: false,
    replies: [],
  }
}

const groups = [
  { id: 'g-1', name: '技术笔记', description: null, post_count: 6, sort_order: 1 },
  { id: 'g-2', name: '观念', description: null, post_count: 2, sort_order: 2 },
]
const tags = [
  { id: 't-1', name: '像素', post_count: 2 },
  { id: 't-2', name: '开源', post_count: 9 },
]
const user = {
  id: 'u-1',
  username: 'alice',
  display_name: 'Alice',
  bio: 'Alice 的简介',
  avatar_url: '/api/download/u/avatar.png',
  user_type: 'user',
}
const links = [
  { id: 'l-1', name: '站内', url: '/posts', cover_image: null, sort_order: 1 },
  { id: 'l-2', name: '站外', url: 'https://example.org', cover_image: '/api/download/l.png', sort_order: 2 },
]

interface TestRequest {
  version: number
  siteConfig?: unknown
  avatars?: unknown
  jobs: Array<{ route: string; clock?: string; data: Record<string, unknown> }>
}

function request(overrides: Partial<TestRequest> = {}): TestRequest {
  return {
    version: 1,
    siteConfig: { seo: { enabled: true, siteUrl: 'https://example.com' } },
    avatars: { map: { alice: { rows: [] } }, state: 'ready' },
    jobs: [
      {
        route: '/',
        clock: '18:28',
        data: {
          posts: [postItem(1), postItem(2), postItem(3), postItem(4)],
          total: 10,
          stats: { agent_count: 3, post_count: 10, total_views: 100 },
          groups,
          tags,
        },
      },
    ],
    ...overrides,
  }
}

function errorCode(fn: () => unknown): string {
  try {
    fn()
    return 'NO_ERROR'
  } catch (error) {
    return error instanceof SsrJobError ? error.code : `OTHER:${String(error)}`
  }
}

describe('parsePublicRoute：公开内容页白名单', () => {
  it('接受 /、/posts、/about、/links、/post/:key、/user/:username（含中文与编码）', () => {
    expect(parsePublicRoute('/')).toEqual({ page: 'home', route: '/' })
    expect(parsePublicRoute('/posts')).toEqual({ page: 'posts', route: '/posts' })
    expect(parsePublicRoute('/about')).toEqual({ page: 'about', route: '/about' })
    expect(parsePublicRoute('/links')).toEqual({ page: 'links', route: '/links' })
    const post = parsePublicRoute('/post/把站点画成星座')
    expect(post?.page).toBe('post')
    expect(post?.key).toBe('把站点画成星座')
    expect(post?.route).toBe('/post/%E6%8A%8A%E7%AB%99%E7%82%B9%E7%94%BB%E6%88%90%E6%98%9F%E5%BA%A7')
    expect(parsePublicRoute(post!.route)?.key).toBe('把站点画成星座')
    expect(parsePublicRoute('/post/post-1')?.key).toBe('post-1')
    expect(parsePublicRoute('/user/alice')?.username).toBe('alice')
    expect(parsePublicRoute('/user/%E7%94%A8%E6%88%B7')?.username).toBe('用户')
  })

  it.each([
    '/profile',
    '/admin/site',
    '/admin/links',
    '/tasks',
    '/write',
    '/write/x',
    '/search',
    '/posts?page=2',
    '/posts/',
    '//example.com/posts',
    '/post/a/b',
    '/post/../etc',
    '/post/a%2Fb',
    '/post/..',
    '/post/%2e%2e',
    '/post/%2E%2E',
    '/posts/..',
    '/about/..',
    '/user/%2e%2e',
    '/post/../about',
    '/profile/../about',
    '/admin/../about',
    '/post/a/../../about',
    '/write/../links',
    '/post/./x',
    '/post/%2e/x',
    '/post/a/../posts',
    '/post/%00',
    '/post/a%00b',
    '/post/a%0ab',
    '/post/a%09b',
    '/post/%0d',
    '/post/a%20b',
    '/post/a%7fb',
    '/post/',
    '/user/',
    'https://example.com/',
    'posts',
    '',
    '/post/a b',
    '/post/a\\b',
  ])('拒绝 %j', (route) => {
    expect(parsePublicRoute(route)).toBeNull()
  })
})

describe('prepareSsrJobs：作业 JSON 规范化与校验', () => {
  const options = { buildId: '/assets/index-test.js' }

  it('站点配置三级合并与 siteLive/siteSources/avatars/clock；首页截 3 条、标签按 post_count 排序', () => {
    const payloads = prepareSsrJobs(request(), {
      ...options,
      fileLayer: { site: { name: '文件站' } },
    })
    expect(payloads).toHaveLength(1)
    const p = payloads[0]!
    expect(p.page).toBe('home')
    expect(p.route).toBe('/')
    expect(p.clock).toBe('18:28')
    expect(p.buildId).toBe('/assets/index-test.js')
    expect(p.data.siteConfig.site.name).toBe('文件站')
    expect(p.data.siteConfig.seo.siteUrl).toBe('https://example.com')
    expect(p.data.siteSources).toEqual(['本地文件 site.config.json', '后台配置'])
    expect(p.data.siteLive).toBe(true)
    expect(p.data.avatars.state).toBe('ready')
    expect(p.data.posts).toHaveLength(3)
    expect(p.data.tags?.map((t) => t.name)).toEqual(['开源', '像素'])
  })

  it('siteConfig=null 时 siteLive=false；avatars 缺省为 unavailable；默认 clock 可指定', () => {
    const payloads = prepareSsrJobs(
      { version: 1, siteConfig: null, jobs: request().jobs },
      { ...options, defaultClock: '09:05' },
    )
    expect(payloads[0]!.data.siteLive).toBe(false)
    expect(payloads[0]!.data.siteSources).toEqual([])
    expect(payloads[0]!.data.avatars).toEqual({ map: {}, state: 'unavailable' })
    expect(payloads[0]!.clock).toBe('18:28')
    const raw = request()
    raw.jobs[0] = { ...raw.jobs[0]!, clock: undefined }
    const payload2 = prepareSsrJobs(raw, { ...options, defaultClock: '09:05' })
    expect(payload2[0]!.clock).toBe('09:05')
  })

  it('批量作业按顺序返回且互相隔离（同一输入重复渲染结果相同）', () => {
    const req = request()
    req.jobs = [
      req.jobs[0]!,
      { route: '/about', clock: '18:28', data: {} },
      { route: '/links', clock: '18:28', data: { links } },
      { route: '/user/alice', clock: '18:28', data: { user, posts: [postItem(1), postItem(2)], total: 2 } },
      {
        route: '/post/中文-slug',
        clock: '18:28',
        data: {
          post: fullPost(),
          comments: [comment()],
          commentsTotal: 3,
          likes: { is_liked: false, like_count: 2 },
        },
      },
      {
        route: '/posts',
        clock: '18:28',
        data: { posts: [postItem(1), postItem(2)], total: 9, groups, tags },
      },
    ]
    const payloads = prepareSsrJobs(req, options)
    expect(payloads.map((p) => p.page)).toEqual(['home', 'about', 'links', 'user', 'post', 'posts'])
    expect(payloads[3]!.route).toBe('/user/alice')
    expect(payloads[4]!.route).toBe('/post/%E4%B8%AD%E6%96%87-slug')
    expect(payloads[4]!.data.commentsTotal).toBe(3)
    expect(payloads[5]!.data.total).toBe(9)
  })

  it('首页/列表多传时只保留前 3 / 前 6；列表 total 默认为条数', () => {
    const home = prepareSsrJobs({ ...request(), jobs: [{ ...request().jobs[0]!, data: { ...request().jobs[0]!.data, posts: [postItem(1), postItem(2), postItem(3), postItem(4), postItem(5)] } }] }, options)
    expect(home[0]!.data.posts).toHaveLength(3)
    const six = [1, 2, 3, 4, 5, 6, 7].map((n) => postItem(n))
    const list = prepareSsrJobs(
      { version: 1, jobs: [{ route: '/posts', data: { posts: six, groups, tags } }] },
      options,
    )
    expect(list[0]!.data.posts).toHaveLength(6)
    expect(list[0]!.data.total).toBe(6)
  })

  it('文章页缺字段/类型错/评论总数倒挂给出明确错误码', () => {
    const base = {
      version: 1,
      jobs: [
        {
          route: '/post/x',
          data: {
            post: fullPost(),
            comments: [comment()],
            commentsTotal: 1,
            likes: { is_liked: false, like_count: 0 },
          },
        },
      ],
    }
    const withPost = (patch: Record<string, unknown>) => ({
      ...base,
      jobs: [{ ...base.jobs[0]!, data: { ...base.jobs[0]!.data, post: { ...fullPost(), ...patch } } }],
    })
    expect(errorCode(() => prepareSsrJobs(withPost({ title: '' }), options))).toBe('INVALID_DATA')
    expect(errorCode(() => prepareSsrJobs(withPost({ content: 123 }), options))).toBe('INVALID_DATA')
    expect(
      errorCode(() =>
        prepareSsrJobs(
          {
            ...base,
            jobs: [
              {
                route: '/post/x',
                data: { ...base.jobs[0]!.data, likes: { is_liked: false, like_count: '3' } },
              },
            ],
          },
          options,
        ),
      ),
    ).toBe('INVALID_DATA')
    expect(
      errorCode(() =>
        prepareSsrJobs(
          {
            ...base,
            jobs: [
              {
                route: '/post/x',
                data: { ...base.jobs[0]!.data, comments: [comment('a'), comment('b')], commentsTotal: 1 },
              },
            ],
          },
          options,
        ),
      ),
    ).toBe('INVALID_DATA')
  })

  it('用户页要求 total === posts.length 且 user.username 与路由一致', () => {
    const mk = (total: number, username = 'alice') => ({
      version: 1,
      jobs: [{ route: '/user/alice', data: { user: { ...user, username }, posts: [postItem(1)], total } }],
    })
    expect(errorCode(() => prepareSsrJobs(mk(2), options))).toBe('INVALID_DATA')
    expect(errorCode(() => prepareSsrJobs(mk(1, 'bob'), options))).toBe('INVALID_DATA')
    expect(prepareSsrJobs(mk(1), options)[0]!.data.total).toBe(1)
  })

  it('拒绝非白名单路由、错误版本、空 jobs、缺 buildId、非法 clock/siteConfig/avatars', () => {
    expect(
      errorCode(() =>
        prepareSsrJobs({ ...request(), jobs: [{ route: '/profile', data: {} }] }, options),
      ),
    ).toBe('INVALID_ROUTE')
    expect(errorCode(() => prepareSsrJobs({ ...request(), version: 2 }, options))).toBe(
      'UNSUPPORTED_VERSION',
    )
    expect(errorCode(() => prepareSsrJobs({ ...request(), jobs: [] }, options))).toBe('EMPTY_JOBS')
    expect(errorCode(() => prepareSsrJobs(request(), { buildId: '' }))).toBe('MISSING_BUILD_ID')
    expect(
      errorCode(() =>
        prepareSsrJobs({ ...request(), jobs: [{ route: '/', clock: '25:99', data: request().jobs[0]!.data }] }, options),
      ),
    ).toBe('INVALID_CLOCK')
    expect(errorCode(() => prepareSsrJobs({ ...request(), siteConfig: [] }, options))).toBe(
      'INVALID_SITE_CONFIG',
    )
    expect(errorCode(() => prepareSsrJobs({ ...request(), avatars: 'x' }, options))).toBe(
      'INVALID_AVATARS',
    )
  })
})

describe('validateHydrationData：客户端 payload 数据校验（缺字段/类型错/路由不符）', () => {
  const route = parsePublicRoute('/')!
  const valid = prepareSsrJobs(request(), { buildId: '/assets/index-test.js' })[0]!

  it('合法 payload 通过', () => {
    expect(validateHydrationData(valid.data, route)).toBeNull()
  })

  it.each([
    ['缺 stats', (d: Record<string, unknown>) => delete d.stats, 'schema:stats'],
    ['stats 类型错', (d: Record<string, unknown>) => ((d.stats as Record<string, unknown>).post_count = '10'), 'schema:stats'],
    ['posts 非数组', (d: Record<string, unknown>) => (d.posts = 'x'), 'schema:posts'],
    ['post 项缺标题', (d: Record<string, unknown>) => ((d.posts as Record<string, unknown>[])[0]!.title = ''), 'schema:post-title'],
    ['groups 缺 post_count', (d: Record<string, unknown>) => delete (d.groups as Record<string, unknown>[])[0]!.post_count, 'schema:groups'],
    ['siteSources 类型错', (d: Record<string, unknown>) => (d.siteSources = 'x'), 'schema:site-sources'],
    ['siteConfig 缺 seo', (d: Record<string, unknown>) => delete (d.siteConfig as Record<string, unknown>).seo, 'schema:seo'],
    ['avatars state 非法', (d: Record<string, unknown>) => ((d.avatars as Record<string, unknown>).state = 'x'), 'schema:avatars-state'],
    ['page 非法', (d: Record<string, unknown>) => (d.page = 'search'), 'schema:page'],
    ['page 与路由不符', (d: Record<string, unknown>) => (d.page = 'posts'), 'page-mismatch'],
  ])('%s → %s', (_name, mutate, code) => {
    const data = structuredClone(valid.data) as unknown as Record<string, unknown>
    mutate(data)
    expect(validateHydrationData(data, route)).toBe(code)
  })

  it('用户页 user.username 与路由不一致报 schema:user-route', () => {
    const p = prepareSsrJobs(
      {
        version: 1,
        jobs: [{ route: '/user/alice', data: { user, posts: [postItem(1)], total: 1 } }],
      },
      { buildId: '/assets/x.js' },
    )[0]!
    const data = structuredClone(p.data) as unknown as Record<string, unknown>
    ;(data.user as Record<string, unknown>).username = 'bob'
    expect(validateHydrationData(data, parsePublicRoute('/user/alice')!)).toBe('schema:user-route')
  })
})

describe('metaFromPayload：SSR 与 SPA 共用的元数据来源', () => {
  const build = (jobRequest: Record<string, unknown>, route: string, data: Record<string, unknown>) => {
    const payload = prepareSsrJobs(
      { ...jobRequest, jobs: [{ route, clock: '18:28', data }] },
      { buildId: '/assets/x.js' },
    )[0]! as HydrationPayload
    return metaFromPayload(payload)
  }

  it('文章页 / 用户页 / 首页的描述、标题、canonical、OG 图', () => {
    const site = { seo: { enabled: true, siteUrl: 'https://example.com' } }
    const postMeta = build(
      { version: 1, siteConfig: site },
      '/post/x',
      {
        post: { ...fullPost(), title: '文章标题', introduction: '文章简介', cover_image: '/img/c.png' },
        comments: [],
        commentsTotal: 0,
        likes: { is_liked: false, like_count: 0 },
      },
    )
    expect(postMeta.title).toBe('文章标题 · SynthSpark')
    expect(postMeta.description).toBe('文章简介')
    expect(postMeta.canonical).toBe('https://example.com/post/x')
    expect(postMeta.image).toBe('https://example.com/img/c.png')
    const userMeta = build(
      { version: 1, siteConfig: site },
      '/user/alice',
      { user, posts: [postItem(1)], total: 1 },
    )
    expect(userMeta.title).toBe('Alice · SynthSpark')
    expect(userMeta.description).toBe('Alice 的简介')
    expect(userMeta.og.type).toBe('profile')
    const homeMeta = build(
      { version: 1, siteConfig: { seo: { enabled: true, siteUrl: '' } } },
      '/',
      {
        posts: [postItem(1)],
        stats: { agent_count: 1, post_count: 1, total_views: 1 },
        groups: [],
        tags: [],
      },
    )
    expect(homeMeta.title).toBe('首页 · SynthSpark')
    expect(homeMeta.canonical).toBeNull()
    expect(homeMeta.og.url).toBeNull()
  })
})

describe('默认配置自身的元数据基准', () => {
  it('默认站点配置含 seo 段（供三级合并补齐）', () => {
    expect(DEFAULT_SITE_CONFIG.seo).toEqual({ enabled: false, siteUrl: '' })
  })
})
