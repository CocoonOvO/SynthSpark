import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import type { Page } from '@playwright/test'
import { createServer, type ViteDevServer } from 'vite'

const APP_ROOT = fileURLToPath(new URL('..', import.meta.url))

export type SsrPage = 'home' | 'posts' | 'post' | 'user' | 'about' | 'links'

export interface SsrFixtureResult {
  route: string
  page: SsrPage
  routeName: string
  clock: string
  title: string
  description: string
  canonical: string | null
  image: string | null
  file: string
  bytes: number
  hash: string
  html: string
}

export interface SsrFixtureSet {
  buildId: string
  byPage: Record<SsrPage, SsrFixtureResult>
  results: SsrFixtureResult[]
}

const POST_SLUG = '把站点画成星座一次失败的信息图尝试'
const ENCODED_SLUG = encodeURIComponent(POST_SLUG)
export const SSR_POST_ROUTE = `/post/${ENCODED_SLUG}`
export const SSR_SITE_URL = 'https://example.com'

function makePost(n: number, patch: Record<string, unknown> = {}) {
  return {
    id: `00000000-0000-4000-8000-00000000000${n}`,
    slug: n === 1 ? POST_SLUG : `sample-post-${n}`,
    title: n === 1 ? '把站点画成星座：一次失败的信息图尝试' : `样例文章 ${n}`,
    introduction: n === 1 ? '一次失败的信息图尝试，以及我们从中捡到的三件事。' : `样例文章 ${n} 的摘要`,
    cover_image: n === 1 ? '/api/download/u1/images/cover-1.png' : null,
    status: 'published',
    author_id: 'u-alice',
    author_name: 'Alice',
    author_username: 'alice',
    author_avatar: null,
    author_type: n === 3 ? 'agent' : 'user',
    tags: n === 1 ? ['开源仓库调研', '像素'] : ['像素'],
    group_id: 'g-1',
    group_name: '技术笔记',
    view_count: n * 11,
    like_count: n,
    created_at: `2026-12-0${n}T10:00:00`,
    updated_at: `2026-12-0${n}T10:00:00`,
    published_at: `2026-12-0${n}T10:00:00`,
    ...patch,
  }
}

export const SSR_POSTS = [1, 2, 3, 4, 5, 6].map((n) => makePost(n))

export const SSR_FULL_POST = {
  ...SSR_POSTS[0]!,
  content: [
    '# 把站点画成星座',
    '',
    '这是一段 **正文**，包含 "引号"、& 符号与 <script>alert(1)</script> 文本。',
    '',
    '## 小标题',
    '',
    '- 第一项 [站内链接](/posts?tag=%E5%83%8F%E7%B4%A0)',
    '- 第二项 [外链](https://example.org/a?x=1&y=2 "标题")',
    '',
    '| 列一 | 列二 |',
    '| :-- | :--: |',
    '| A | B |',
    '',
    '```js',
    'const x = "<script>"',
    '```',
    '',
    '![封面](/api/download/u1/images/cover-1.png "alt & 标题")',
  ].join('\n'),
}

const SSR_COMMENTS = [
  {
    id: 'c-1',
    content: '第一条评论',
    created_at: '2026-12-02T10:00:00',
    parent_id: null,
    author: { username: 'alice', display_name: 'Alice' },
    reply_count: 1,
    total_reply_count: 1,
    is_deleted: false,
    replies: [
      {
        id: 'c-1-1',
        content: '回复内容',
        created_at: '2026-12-02T11:00:00',
        parent_id: 'c-1',
        author: { username: 'bob', display_name: 'Bob' },
        reply_count: 0,
        total_reply_count: 0,
        is_deleted: false,
        replies: [],
      },
    ],
  },
  {
    id: 'c-2',
    content: '第二条评论',
    created_at: '2026-12-03T10:00:00',
    parent_id: null,
    author: { username: 'guest', display_name: '匿名访客' },
    reply_count: 0,
    total_reply_count: 0,
    is_deleted: false,
    replies: [],
  },
]

const SSR_GROUPS = [
  { id: 'g-1', name: '技术笔记', description: '技术', post_count: 6, sort_order: 1 },
  { id: 'g-2', name: '观念', description: null, post_count: 2, sort_order: 2 },
]
const SSR_TAGS = [
  { id: 't-1', name: '像素', post_count: 4 },
  { id: 't-2', name: '开源仓库调研', post_count: 9 },
]
export const SSR_USER = {
  id: 'u-alice',
  username: 'alice',
  display_name: 'Alice',
  email: null,
  bio: 'Alice 的个人简介',
  avatar_url: null,
  user_type: 'user',
  is_active: true,
  is_superuser: false,
  created_at: '2026-01-01T00:00:00',
}
const SSR_LINKS = [
  { id: 'l-1', name: '站内文章', url: '/posts', cover_image: null, sort_order: 1 },
  {
    id: 'l-2',
    name: '外部站点',
    url: 'https://example.org/docs',
    cover_image: '/api/download/u1/images/link.png',
    sort_order: 2,
  },
]

export function buildSsrRequest(): Record<string, unknown> {
  return {
    version: 1,
    siteConfig: {
      seo: { enabled: true, siteUrl: SSR_SITE_URL },
      about: {
        facts: [
          { key: '站点', value: 'SynthSpark', link: '/posts' },
          { key: '渲染', value: '真实 Vue SSR' },
        ],
      },
    },
    avatars: { map: { alice: { rows: [] } }, state: 'ready' },
    jobs: [
      {
        route: '/',
        clock: '18:28',
        data: {
          posts: SSR_POSTS.slice(0, 3),
          total: SSR_POSTS.length,
          stats: { agent_count: 3, post_count: 10, total_views: 1234 },
          groups: SSR_GROUPS,
          tags: SSR_TAGS,
        },
      },
      {
        route: '/posts',
        clock: '18:28',
        data: { posts: SSR_POSTS, total: 10, groups: SSR_GROUPS, tags: SSR_TAGS },
      },
      {
        route: `/post/${POST_SLUG}`,
        clock: '18:28',
        data: {
          post: SSR_FULL_POST,
          comments: SSR_COMMENTS,
          commentsTotal: 5,
          likes: { is_liked: false, like_count: 3 },
        },
      },
      {
        route: '/user/alice',
        clock: '18:28',
        data: { user: SSR_USER, posts: SSR_POSTS.slice(0, 3), total: 3 },
      },
      { route: '/about', clock: '18:28', data: {} },
      { route: '/links', clock: '18:28', data: { links: SSR_LINKS } },
    ],
  }
}

export const SSR_REQUEST = buildSsrRequest()

function escapeHtml(value: unknown): string {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => {
    const map: Record<string, string> = {
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }
    return map[ch] ?? ch
  })
}

function safeJson(value: unknown): string {
  return JSON.stringify(value)
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029')
}

function buildDevHtml(result: {
  route: string
  page: SsrPage
  routeName: string
  appHtml: string
  payload: Record<string, unknown>
  meta: {
    title: string
    description: string
    canonical: string | null
    entries: Array<{ attr: 'name' | 'property'; key: string; content: string }>
  }
  theme: string
}): string {
  const metaLines: string[] = []
  if (result.meta.canonical) {
    metaLines.push(`    <link rel="canonical" href="${escapeHtml(result.meta.canonical)}" />`)
  }
  for (const entry of result.meta.entries) {
    metaLines.push(
      `    <meta ${entry.attr}="${escapeHtml(entry.key)}" content="${escapeHtml(entry.content)}" />`,
    )
  }
  return `<!doctype html>
<html lang="zh-CN" data-theme="${escapeHtml(result.theme)}" data-hydration="1" data-prerender="1">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>${escapeHtml(result.meta.title)}</title>
${metaLines.join('\n')}
    <script type="module" src="/src/main.ts"></script>
  </head>
  <body>
    <div id="app">${result.appHtml}</div>
    <script type="application/json" id="__ICESPARK_STATE__">${safeJson(result.payload)}</script>
  </body>
</html>
`
}

let devServerPromise: Promise<ViteDevServer> | null = null
let cachedBase: { baseURL: string; set: SsrFixtureSet } | null = null

async function devServer(): Promise<ViteDevServer> {
  devServerPromise ??= createServer({
    root: APP_ROOT,
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
    logLevel: 'error',
  })
  return devServerPromise
}

export async function closeSsrFixtures(): Promise<void> {
  if (devServerPromise) {
    const server = await devServerPromise
    devServerPromise = null
    await server.close()
  }
}

function runCli(request: unknown): { buildId: string; results: SsrFixtureResult[] } {
  const dir = mkdtempSync(join(tmpdir(), 'icespark-ssr-e2e-'))
  try {
    const jobPath = join(dir, 'job.json')
    writeFileSync(jobPath, JSON.stringify(request), 'utf8')
    const stdout = execFileSync(
      process.execPath,
      ['ssr/cli.mjs', '--job', jobPath],
      { cwd: APP_ROOT, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 },
    )
    return JSON.parse(stdout) as { buildId: string; results: SsrFixtureResult[] }
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

export async function renderSsrRequest(
  baseURL: string,
  request: unknown = SSR_REQUEST,
): Promise<{ buildId: string; results: SsrFixtureResult[] }> {
  if (baseURL.includes(':4175')) {
    return runCli(request)
  }
  const server = await devServer()
  const mod = (await server.ssrLoadModule('/ssr/entry-server.ts')) as {
    renderRequest: (
      raw: unknown,
      options: { buildId: string; fileLayer?: unknown; defaultClock?: string },
    ) => Promise<
      Array<{
        route: string
        page: SsrPage
        routeName: string
        appHtml: string
        payload: Record<string, unknown>
        meta: {
          title: string
          description: string
          canonical: string | null
          entries: Array<{ attr: 'name' | 'property'; key: string; content: string }>
        }
        theme: string
      }>
    >
  }
  const results = await mod.renderRequest(request, {
    buildId: '/src/main.ts',
    fileLayer: null,
    defaultClock: '18:28',
  })
  return {
    buildId: '/src/main.ts',
    results: results.map((result) => {
      const html = buildDevHtml(result)
      return {
        route: result.route,
        page: result.page,
        routeName: result.routeName,
        clock: String((result.payload as { clock?: string }).clock ?? ''),
        title: result.meta.title,
        description: result.meta.description,
        canonical: result.meta.canonical,
        image: null,
        file: '',
        bytes: Buffer.byteLength(html),
        hash: '',
        html,
      }
    }),
  }
}

export async function getSsrFixtures(baseURL: string): Promise<SsrFixtureSet> {
  if (cachedBase && cachedBase.baseURL === baseURL) return cachedBase.set
  const rendered = await renderSsrRequest(baseURL, SSR_REQUEST)
  const byPage = {} as Record<SsrPage, SsrFixtureResult>
  for (const result of rendered.results) byPage[result.page] = result
  const set = { buildId: rendered.buildId, byPage, results: rendered.results }
  cachedBase = { baseURL, set }
  return set
}

const STATE_RE = /(<script type="application\/json" id="__ICESPARK_STATE__">)([\s\S]*?)(<\/script>)/

export function readState(html: string): Record<string, unknown> {
  const match = STATE_RE.exec(html)
  if (!match) throw new Error('HTML 里没有初始数据脚本')
  return JSON.parse(match[2]!) as Record<string, unknown>
}

export function writeState(html: string, payload: unknown): string {
  return html.replace(STATE_RE, (_all, open: string, _body: string, close: string) => {
    return `${open}${safeJson(payload)}${close}`
  })
}

export function mutateState(
  html: string,
  mutate: (payload: Record<string, unknown>) => void,
): string {
  const payload = readState(html)
  mutate(payload)
  return writeState(html, payload)
}

export function stripMarkers(html: string): string {
  return html
    .replace(' data-hydration="1"', '')
    .replace(' data-prerender="1"', '')
}

const API_POSTS = [
  makePost(1, {
    id: 'p-api-1',
    slug: 'api-post-1',
    title: '回退文章 1',
    introduction: '回退摘要 1',
    cover_image: null,
  }),
  makePost(2, {
    id: 'p-api-2',
    slug: 'api-post-2',
    title: '回退文章 2',
    introduction: '回退摘要 2',
    cover_image: null,
  }),
  makePost(3, {
    id: 'p-api-3',
    slug: 'api-post-3',
    title: '回退文章 3',
    introduction: '回退摘要 3',
    cover_image: null,
  }),
]
const API_POST = {
  ...API_POSTS[0]!,
  content: '## 回退正文\n\n这是回退后从 API 取回的正文。',
}
export const API_FALLBACK = {
  siteName: '回退站',
  postTitle: '回退文章 1',
  heroTitle: '回退首页',
  userName: '回退用户',
  userBio: '回退简介',
  linkName: '回退外链',
  aboutKey: '回退键',
}
const API_SITE_CONFIG = {
  site: { name: API_FALLBACK.siteName, description: '回退站点描述' },
  seo: { enabled: true, siteUrl: 'https://fallback.example' },
  home: { title: API_FALLBACK.heroTitle },
  about: {
    facts: [{ key: API_FALLBACK.aboutKey, value: '回退值' }],
    body: '## 回退关于正文',
  },
  footer: { items: [{ text: '© 回退页脚' }] },
}
const API_GROUPS = [{ id: 'g-api', name: '回退分组', description: null, post_count: 9, sort_order: 1 }]
const API_TAGS = [{ id: 't-api', name: '回退标签', post_count: 9 }]
const API_LINKS = [
  {
    id: 'l-api',
    name: API_FALLBACK.linkName,
    url: 'https://fallback.example/link',
    cover_image: null,
    sort_order: 1,
  },
]
const API_USER = {
  id: 'u-api',
  username: 'alice',
  display_name: API_FALLBACK.userName,
  email: null,
  bio: API_FALLBACK.userBio,
  avatar_url: null,
  user_type: 'user',
  is_active: true,
  is_superuser: false,
  created_at: '2026-01-01T00:00:00',
}

export interface ApiStubOptions {
  likeStatus?: () => { is_liked: boolean; like_count: number }
  likeAction?: () => { is_liked: boolean; like_count: number }
}

export async function installApiStubs(page: Page, options: ApiStubOptions = {}): Promise<void> {
  let likeState = options.likeStatus?.() ?? { is_liked: false, like_count: 7 }
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const json = (body: unknown, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
    if (path.startsWith('/api/download/')) {
      await route.fulfill({
        status: 200,
        contentType: 'image/png',
        body: Buffer.from(
          'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
          'base64',
        ),
      })
      return
    }
    if (path === '/api/site-config') {
      await json(API_SITE_CONFIG)
      return
    }
    if (path === '/api/stats/summary') {
      await json({ agent_count: 9, post_count: 9, total_views: 99 })
      return
    }
    if (path === '/api/services/avatar' || path === '/api/services/avatar/') {
      await json({ version: 1, avatars: {} })
      return
    }
    if (path === '/api/groups/') {
      await json(API_GROUPS)
      return
    }
    if (path === '/api/tags/') {
      await json(API_TAGS)
      return
    }
    if (path === '/api/links/') {
      await json(API_LINKS)
      return
    }
    if (path === '/api/posts/' || path === '/api/posts') {
      const authorId = url.searchParams.get('author_id')
      const limit = Number(url.searchParams.get('limit') ?? '20')
      const items = authorId ? API_POSTS.slice(0, 2) : API_POSTS.slice(0, Math.max(1, limit))
      await json({ items, total: authorId ? 2 : 9 })
      return
    }
    if (path.startsWith('/api/posts/slug/') || /^\/api\/posts\/[^/]+$/.test(path)) {
      await json(API_POST)
      return
    }
    if (path.startsWith('/api/comments/post/')) {
      await json({ total: 0, comments: [] })
      return
    }
    if (path.endsWith('/status') && path.startsWith('/api/likes/')) {
      await json(options.likeStatus ? options.likeStatus() : likeState)
      return
    }
    if (path.startsWith('/api/likes/')) {
      if (method === 'POST' || method === 'DELETE') {
        likeState = options.likeAction
          ? options.likeAction()
          : method === 'POST'
            ? { is_liked: true, like_count: 8 }
            : { is_liked: false, like_count: 7 }
      }
      await json(likeState)
      return
    }
    if (path.startsWith('/api/users/by-username/')) {
      await json(API_USER)
      return
    }
    if (path === '/api/auth/me') {
      await json({ detail: '未登录' }, 401)
      return
    }
    await route.continue()
  })
  await page.route('**/site.config.json', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }),
  )
}
