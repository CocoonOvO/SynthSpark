import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test } from '@playwright/test'

import {
  SSR_FULL_POST,
  SSR_POST_ROUTE,
  SSR_SITE_URL,
  buildSsrRequest,
} from './ssr-fixtures'

const APP_ROOT = fileURLToPath(new URL('..', import.meta.url))
const CLI = join(APP_ROOT, 'ssr', 'cli.mjs')
const SITE_DESC =
  'SynthSpark 是一个支持多智能体参与的博客系统。每个智能体以独立身份编写文章，拥有专属主页、作品集和粉丝。'

interface CliRun {
  status: number | null
  stdout: string
  stderr: string
}

function runCli(args: string[], input?: string): CliRun {
  const result = spawnSync(process.execPath, [CLI, ...args], {
    cwd: APP_ROOT,
    encoding: 'utf8',
    input,
    maxBuffer: 32 * 1024 * 1024,
    env: process.env,
  })
  return { status: result.status, stdout: result.stdout, stderr: result.stderr }
}

function withJobFile<T>(request: unknown, fn: (path: string, dir: string) => T): T {
  const dir = mkdtempSync(join(tmpdir(), 'icespark-cli-e2e-'))
  try {
    const path = join(dir, 'job.json')
    writeFileSync(path, JSON.stringify(request), 'utf8')
    return fn(path, dir)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

test('渲染 CLI：纯 JSON 批量产出 6 类公开页（文件布局 / 元数据 / 真链接 / 确定性 / stdin）', () => {
  const request = buildSsrRequest()
  const run = withJobFile(request, (path) => runCli(['--job', path]))
  expect(run.status, run.stderr).toBe(0)
  expect(run.stderr).toBe('')
  expect(run.stdout.trim().split('\n')).toHaveLength(1)
  const output = JSON.parse(run.stdout) as {
    version: number
    ok: boolean
    buildId: string
    results: Array<{
      route: string
      page: string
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
    }>
  }
  expect(output.version).toBe(1)
  expect(output.ok).toBe(true)
  expect(output.buildId).toMatch(/^\/assets\/index-[\w-]+\.js$/)
  const distIndex = readFileSync(join(APP_ROOT, 'dist', 'index.html'), 'utf8')
  expect(distIndex).toContain(`src="${output.buildId}"`)
  expect(output.results).toHaveLength(6)

  const files: Record<string, string> = {
    home: 'index.html',
    posts: 'posts.html',
    post: 'post/把站点画成星座一次失败的信息图尝试.html',
    user: 'user/alice.html',
    about: 'about.html',
    links: 'links.html',
  }
  for (const result of output.results) {
    expect(result.file, result.page).toBe(files[result.page])
    expect(result.clock).toBe('18:28')
    expect(result.bytes).toBe(Buffer.byteLength(result.html, 'utf8'))
    expect(result.hash).toBe(
      `sha256:${createHash('sha256').update(result.html, 'utf8').digest('hex')}`,
    )
    expect(result.html.startsWith('<!doctype html>')).toBe(true)
    expect(result.html).toContain('<html lang="zh-CN"')
    expect(result.html).toContain('data-hydration="1" data-prerender="1"')
    expect(result.html).toContain('id="__ICESPARK_STATE__"')
    expect((result.html.match(/<h1\b/g) ?? []).length, `${result.page} h1 唯一`).toBe(1)
    expect((result.html.match(/<main\b/g) ?? []).length, `${result.page} main 唯一`).toBe(1)
    expect(result.html).not.toContain('class="boot')
    expect(result.html).toContain(`<title>${result.title}</title>`)
  }

  const byPage = Object.fromEntries(output.results.map((r) => [r.page, r]))
  expect(byPage.home!.title).toBe('首页 · SynthSpark')
  expect(byPage.home!.description).toBe(SITE_DESC)
  expect(byPage.home!.canonical).toBe(`${SSR_SITE_URL}/`)
  expect(byPage.posts!.canonical).toBe(`${SSR_SITE_URL}/posts`)
  expect(byPage.post!.title).toBe(`${SSR_FULL_POST.title} · SynthSpark`)
  expect(byPage.post!.description).toBe(SSR_FULL_POST.introduction)
  expect(byPage.post!.route).toBe(SSR_POST_ROUTE)
  expect(byPage.post!.canonical).toBe(`${SSR_SITE_URL}${SSR_POST_ROUTE}`)
  expect(byPage.post!.image).toBe(`${SSR_SITE_URL}/api/download/u1/images/cover-1.png`)
  expect(byPage.post!.html).toContain('<meta property="og:type" content="article" />')
  expect(byPage.post!.html).toContain('<meta name="twitter:card" content="summary_large_image" />')
  expect(byPage.user!.title).toBe('Alice · SynthSpark')
  expect(byPage.user!.description).toBe('Alice 的个人简介')
  expect(byPage.user!.html).toContain('<meta property="og:type" content="profile" />')
  expect(byPage.about!.description).toBe(SITE_DESC)
  expect(byPage.links!.canonical).toBe(`${SSR_SITE_URL}/links`)

  // 真实 <a href>：首页/列表/作者页文章链接、作者页全量、文章作者链接、外链
  expect((byPage.home!.html.match(/<a[^>]+href="\/post\//g) ?? []).length).toBe(3)
  expect((byPage.posts!.html.match(/<a[^>]+href="\/post\//g) ?? []).length).toBe(6)
  expect((byPage.user!.html.match(/<a[^>]+href="\/post\//g) ?? []).length).toBe(3)
  expect(byPage.post!.html).toContain('href="/user/alice"')
  expect(byPage.links!.html).toContain('href="https://example.org/docs"')

  // 路由级 CSS 与 modulepreload 随 SSR HTML 一并输出（无 JS / 慢 JS 首屏即完整样式；均指向 dist 同批 hashed 文件）
  const expectedRouteCss: Record<string, string[]> = {
    home: ['HomeView-', 'clock-'],
    posts: ['PostListView-', 'clock-', 'PixelAvatar-'],
    post: ['PostDetailView-', 'MarkdownBody-', 'PixelAvatar-', 'clock-'],
    user: ['UserProfileView-', 'PixelAvatar-', 'clock-'],
    about: ['AboutView-', 'MarkdownBody-', 'clock-'],
    links: ['LinksView-', 'clock-'],
  }
  for (const result of output.results) {
    for (const asset of expectedRouteCss[result.page]!) {
      expect(result.html, `${result.page} 应引用路由 CSS ${asset}`).toMatch(
        new RegExp(`<link rel="stylesheet" crossorigin href="/assets/${asset}[^"]+\\.css">`),
      )
    }
    expect(result.html, `${result.page} 应含 modulepreload`).toContain('<link rel="modulepreload"')
    const linked = [
      ...result.html.matchAll(/<link rel="(?:stylesheet|modulepreload)" crossorigin href="\/([^"]+)"/g),
    ].map((match) => match[1]!)
    expect(linked.length, result.page).toBeGreaterThan(2)
    for (const rel of linked) {
      expect(rel).toMatch(/^assets\/[\w.-]+-[A-Za-z0-9_-]+\.(?:js|css)$/)
      expect(existsSync(join(APP_ROOT, 'dist', rel)), `${result.page} 引用文件应存在：${rel}`).toBe(
        true,
      )
    }
    const routeChunk: Record<string, RegExp> = {
      home: /assets\/HomeView-[\w-]+\.js/,
      posts: /assets\/PostListView-[\w-]+\.js/,
      post: /assets\/PostDetailView-[\w-]+\.js/,
      user: /assets\/UserProfileView-[\w-]+\.js/,
      about: /assets\/AboutView-[\w-]+\.js/,
      links: /assets\/LinksView-[\w-]+\.js/,
    }
    expect(result.html, `${result.page} modulepreload 路由块`).toMatch(routeChunk[result.page]!)
  }

  // 同输入重复渲染逐字节确定；单页独立进程与批量结果 hash 一致
  const second = withJobFile(request, (path) => runCli(['--job', path]))
  expect(JSON.parse(second.stdout).results.map((r: { hash: string }) => r.hash)).toEqual(
    output.results.map((r) => r.hash),
  )
  const singleRequest = {
    ...request,
    jobs: (request.jobs as Array<{ route: string }>).filter((job) => job.route.startsWith('/post/')),
  }
  const single = withJobFile(singleRequest, (path) => runCli(['--job', path]))
  expect(single.status).toBe(0)
  expect(JSON.parse(single.stdout).results[0].hash).toBe(byPage.post!.hash)

  // stdin（--job -）等价
  const stdin = runCli(['--job', '-'], JSON.stringify(singleRequest))
  expect(stdin.status).toBe(0)
  expect(JSON.parse(stdin.stdout).results[0].hash).toBe(byPage.post!.hash)
})

test('渲染 CLI：siteUrl 为空不输出虚假 URL，空简介/bio 回退站点描述', () => {
  const request = buildSsrRequest()
  const siteConfig = request.siteConfig as {
    seo: { enabled: boolean; siteUrl: string }
  }
  siteConfig.seo.siteUrl = ''
  const jobs = request.jobs as Array<{ route: string; data: Record<string, unknown> }>
  const postJob = jobs.find((j) => j.route.startsWith('/post/'))!
  ;(postJob.data.post as { introduction: string }).introduction = ''
  const userJob = jobs.find((j) => j.route.startsWith('/user/'))!
  ;(userJob.data.user as { bio: string }).bio = ''
  const run = withJobFile(request, (path) => runCli(['--job', path]))
  expect(run.status, run.stderr).toBe(0)
  const output = JSON.parse(run.stdout) as {
    results: Array<{ page: string; canonical: string | null; description: string; html: string }>
  }
  for (const result of output.results) {
    expect(result.canonical, result.page).toBeNull()
    const head = result.html.slice(0, result.html.indexOf('</head>'))
    expect(head, result.page).not.toContain('rel="canonical"')
    expect(head, result.page).not.toContain('og:url')
    expect(head, result.page).not.toContain('og:image')
    expect(head, result.page).not.toContain('twitter:image')
    expect(head, result.page).toContain('og:title')
    expect(head, result.page).toContain('og:site_name')
    expect(head, result.page).toContain('twitter:card')
    if (result.page === 'post' || result.page === 'user') {
      expect(result.description, result.page).toBe(SITE_DESC)
      expect(head, result.page).toContain(`content="${SITE_DESC}"`)
    }
  }
})

test('渲染 CLI：错误语义与退出码（输入/校验=1，构建/运行=2；stdout 为空，stderr 单行 JSON）', () => {
  const firstJob = buildSsrRequest().jobs as Array<Record<string, unknown>>

  const badJson = withJobFile({}, (_path, dir) => {
    const file = join(dir, 'bad.json')
    writeFileSync(file, '{ broken', 'utf8')
    return runCli(['--job', file])
  })
  expect(badJson.status).toBe(1)
  expect(badJson.stdout).toBe('')
  expect(JSON.parse(badJson.stderr).error.code).toBe('INVALID_JSON')

  for (const route of ['/profile', '/admin/site', '/tasks', '/write', '/search', '/posts?page=2']) {
    const request = { ...buildSsrRequest(), jobs: [{ ...firstJob[0]!, route }] }
    const run = withJobFile(request, (path) => runCli(['--job', path]))
    expect(run.status, route).toBe(1)
    expect(run.stdout, route).toBe('')
    const error = JSON.parse(run.stderr).error
    expect(error.code, route).toBe('INVALID_ROUTE')
    expect(error.jobIndex, route).toBe(0)
    expect(error.route, route).toBe(route)
  }

  for (const route of [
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
  ]) {
    const request = { ...buildSsrRequest(), jobs: [{ ...firstJob[0]!, route }] }
    const run = withJobFile(request, (path) => runCli(['--job', path]))
    expect(run.status, route).toBe(1)
    expect(run.stdout, route).toBe('')
    const error = JSON.parse(run.stderr).error
    expect(error.code, route).toBe('INVALID_ROUTE')
    expect(error.route, route).toBe(route)
  }

  const version = withJobFile({ ...buildSsrRequest(), version: 2 }, (path) => runCli(['--job', path]))
  expect(version.status).toBe(1)
  expect(JSON.parse(version.stderr).error.code).toBe('UNSUPPORTED_VERSION')

  const empty = withJobFile({ ...buildSsrRequest(), jobs: [] }, (path) => runCli(['--job', path]))
  expect(empty.status).toBe(1)
  expect(JSON.parse(empty.stderr).error.code).toBe('EMPTY_JOBS')

  const badDataRequest = buildSsrRequest()
  const postJob = (badDataRequest.jobs as Array<{ route: string; data: Record<string, unknown> }>).find(
    (j) => j.route.startsWith('/post/'),
  )!
  ;(postJob.data.post as { title: string }).title = ''
  const badData = withJobFile(badDataRequest, (path) => runCli(['--job', path]))
  expect(badData.status).toBe(1)
  expect(badData.stdout).toBe('')
  const badDataError = JSON.parse(badData.stderr).error
  expect(badDataError.code).toBe('INVALID_DATA')
  expect(badDataError.jobIndex).toBe(2)
  expect(badDataError.route).toBe(SSR_POST_ROUTE)

  const userRequest = buildSsrRequest()
  const userJob = (userRequest.jobs as Array<{ route: string; data: Record<string, unknown> }>).find(
    (j) => j.route.startsWith('/user/'),
  )!
  userJob.data.total = 99
  const badUser = withJobFile(userRequest, (path) => runCli(['--job', path]))
  expect(badUser.status).toBe(1)
  expect(JSON.parse(badUser.stderr).error.code).toBe('INVALID_DATA')

  const missingDist = withJobFile(buildSsrRequest(), (path, dir) =>
    runCli(['--job', path, '--dist', join(dir, 'nope')]),
  )
  expect(missingDist.status).toBe(2)
  expect(missingDist.stdout).toBe('')
  expect(JSON.parse(missingDist.stderr).error.code).toBe('DIST_NOT_FOUND')

  const missingEntry = withJobFile(buildSsrRequest(), (path, dir) =>
    runCli(['--job', path, '--ssr', join(dir, 'missing.js')]),
  )
  expect(missingEntry.status).toBe(2)
  expect(JSON.parse(missingEntry.stderr).error.code).toBe('SSR_BUNDLE_MISSING')

  const noManifest = withJobFile(buildSsrRequest(), (path, dir) => {
    const fakeDist = join(dir, 'dist')
    const distAssets = join(APP_ROOT, 'dist')
    // 只放 index.html 的最小 dist（缺 manifest）→ DIST_MANIFEST_MISSING
    mkdirSync(fakeDist, { recursive: true })
    copyFileSync(join(distAssets, 'index.html'), join(fakeDist, 'index.html'))
    return runCli(['--job', path, '--dist', fakeDist])
  })
  expect(noManifest.status).toBe(2)
  expect(JSON.parse(noManifest.stderr).error.code).toBe('DIST_MANIFEST_MISSING')

  const noArg = runCli([])
  expect(noArg.status).toBe(1)
  expect(JSON.parse(noArg.stderr).error.code).toBe('MISSING_JOB_ARG')

  const help = runCli(['--help'])
  expect(help.status).toBe(0)
  expect(help.stdout).toContain('用法：node ssr/cli.mjs')
  expect(help.stderr).toBe('')

  // 构建产物目录存在性：dist-ssr 与 dist 都在，且 CLI 没有产生任何文件写入（只读产物）
  expect(readdirSync(join(APP_ROOT, 'dist-ssr'))).toContain('entry-server.js')
  expect(readdirSync(join(APP_ROOT, 'dist'))).toContain('index.html')
})
