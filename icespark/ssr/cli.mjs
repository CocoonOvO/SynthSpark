#!/usr/bin/env node
import { createHash } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const APP_ROOT = resolve(HERE, '..')
const STATE_SCRIPT_ID = '__ICESPARK_STATE__'

const USAGE = `用法：node ssr/cli.mjs --job <作业 JSON 文件 | -> [--dist <目录>] [--ssr <服务端构建入口>]

  --job   作业 JSON 文件路径；传 - 从标准输入读取
  --dist  客户端构建目录（默认 <icespark>/dist）：读取 index.html 的构建产物引用与 site.config.json
  --ssr   服务端构建入口（默认 <icespark>/dist-ssr/entry-server.js）
  --help  显示这段说明

输入（version 1）：
  {
    "version": 1,
    "siteConfig": { ...后台配置层... } | null,
    "avatars": { "map": { ... }, "state": "ready" | "unavailable" } | null,
    "jobs": [ { "route": "/...", "clock": "HH:MM", "data": { ... } } ]
  }

输出（stdout，单行 JSON）：
  { "version": 1, "ok": true, "buildId": "/assets/index-xxx.js", "results": [
    { "route": "...", "page": "...", "routeName": "...", "clock": "...",
      "title": "...", "description": "...", "canonical": "..." | null,
      "bytes": 0, "hash": "sha256:...", "file": "post/xxx.html", "html": "<!doctype html>..." }
  ] }

错误（stderr JSON，exit 1 = 输入/校验错误，exit 2 = 构建/渲染错误）：
  { "ok": false, "error": { "code": "...", "message": "...", "jobIndex": 0, "route": "/..." } }
`

function parseArgs(argv) {
  const args = { _: [] }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    if (arg === '--help' || arg === '-h') {
      args.help = true
    } else if (arg.startsWith('--')) {
      const key = arg.slice(2)
      const next = argv[i + 1]
      if (next === undefined || next.startsWith('--')) args[key] = true
      else {
        args[key] = next
        i += 1
      }
    } else {
      args._.push(arg)
    }
  }
  return args
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[ch])
}

function safeJson(value) {
  return JSON.stringify(value)
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029')
}

function shanghaiClock() {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(new Date())
  const match = /(\d{2}):(\d{2})/.exec(parts)
  return match ? `${match[1]}:${match[2]}` : '--:--'
}

class CliError extends Error {
  constructor(code, message, exitCode = 1, extra = {}) {
    super(message)
    this.code = code
    this.exitCode = exitCode
    this.jobIndex = extra.jobIndex ?? null
    this.route = extra.route ?? null
  }
}

function extractAssets(distHtml) {
  const head = /<head[^>]*>([\s\S]*?)<\/head>/i.exec(distHtml)?.[1] ?? ''
  const tags = head.match(/<link\b[^>]*>|<script\b[^>]*>[\s\S]*?<\/script>/gi) ?? []
  const keep = tags.filter((tag) => {
    if (/^<link\b/i.test(tag)) return /rel=["'](?:stylesheet|preload)["']/i.test(tag)
    return /^<script\b/i.test(tag) && /type=["']module["']/i.test(tag)
  })
  const script = keep.find((tag) => /^<script\b/i.test(tag))
  const buildId = script ? /\bsrc=["']([^"']+)["']/i.exec(script)?.[1] ?? '' : ''
  if (!buildId || !keep.some((tag) => /rel=["']stylesheet["']/i.test(tag))) {
    throw new CliError(
      'DIST_ASSETS_MISSING',
      'dist/index.html 缺少入口 module script 或 stylesheet，请先执行 npm run build',
      2,
    )
  }
  return { tags: keep, buildId }
}

const ROUTE_SOURCES = {
  home: 'src/views/HomeView.vue',
  posts: 'src/views/PostListView.vue',
  post: 'src/views/PostDetailView.vue',
  user: 'src/views/UserProfileView.vue',
  about: 'src/views/AboutView.vue',
  links: 'src/views/LinksView.vue',
}

function loadManifest(distDir) {
  const candidates = [join(distDir, '.vite', 'manifest.json'), join(distDir, 'manifest.json')]
  const found = candidates.find((path) => existsSync(path))
  if (!found) {
    throw new CliError(
      'DIST_MANIFEST_MISSING',
      '找不到构建清单 dist/.vite/manifest.json（请用 npm run build 重新构建客户端产物）',
      2,
    )
  }
  try {
    const parsed = JSON.parse(readFileSync(found, 'utf8'))
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('不是对象')
    return parsed
  } catch (error) {
    throw new CliError('DIST_MANIFEST_INVALID', `构建清单无法解析：${error.message}`, 2)
  }
}

function routeAssetsFor(manifest, page, buildId) {
  const entryFile = buildId.replace(/^\/+/, '')
  let entryKey = null
  for (const [key, value] of Object.entries(manifest)) {
    if (value && typeof value === 'object' && value.isEntry && value.file === entryFile) {
      entryKey = key
      break
    }
  }
  if (!entryKey) {
    for (const [key, value] of Object.entries(manifest)) {
      if (value && typeof value === 'object' && value.isEntry) {
        entryKey = key
        break
      }
    }
  }
  if (!entryKey) {
    throw new CliError('DIST_MANIFEST_INVALID', '构建清单里没有入口 chunk', 2)
  }
  const source = ROUTE_SOURCES[page]
  if (!source || !manifest[source]) {
    throw new CliError(
      'DIST_MANIFEST_ROUTE_MISSING',
      `构建清单里找不到页面入口：${String(source)}（请用 npm run build 重新构建）`,
      2,
    )
  }
  const entryCss = new Set(Array.isArray(manifest[entryKey].css) ? manifest[entryKey].css : [])
  const styles = []
  const preloads = []
  const seen = new Set()
  const visit = (key) => {
    if (seen.has(key) || key === entryKey) return
    seen.add(key)
    const entry = manifest[key]
    if (!entry || typeof entry !== 'object') return
    if (typeof entry.file === 'string' && entry.file.endsWith('.css')) {
      if (!entryCss.has(entry.file) && !styles.includes(entry.file)) styles.push(entry.file)
      return
    }
    if (typeof entry.file === 'string') {
      if (!entry.isEntry && !preloads.includes(entry.file)) preloads.push(entry.file)
    }
    if (Array.isArray(entry.css)) {
      for (const css of entry.css) {
        if (!entryCss.has(css) && !styles.includes(css)) styles.push(css)
      }
    }
    if (Array.isArray(entry.imports)) {
      for (const imported of entry.imports) visit(imported)
    }
  }
  visit(source)
  return { styles, preloads }
}

function fileForRoute(route) {
  if (route === '/') return 'index.html'
  try {
    const decoded = route
      .split('/')
      .slice(1)
      .map((segment) => decodeURIComponent(segment))
      .join('/')
    return `${decoded}.html`
  } catch {
    return `${route.replace(/^\/+/, '')}.html`
  }
}

function renderMetaHead(meta) {
  const lines = []
  if (meta.canonical) lines.push(`    <link rel="canonical" href="${escapeHtml(meta.canonical)}" />`)
  for (const entry of meta.entries) {
    lines.push(
      `    <meta ${entry.attr}="${escapeHtml(entry.key)}" content="${escapeHtml(entry.content)}" />`,
    )
  }
  return lines.join('\n')
}

function buildHtml(result, assets, stateJson) {
  const metaHead = renderMetaHead(result.meta)
  const assetLines = assets.tags.map((tag) => `    ${tag}`).join('\n')
  const routeStyleLines = assets.routeStyles
    .map((file) => `    <link rel="stylesheet" crossorigin href="/${file}">`)
    .join('\n')
  const routePreloadLines = assets.routePreloads
    .map((file) => `    <link rel="modulepreload" crossorigin href="/${file}">`)
    .join('\n')
  const extraLines = [routeStyleLines, routePreloadLines].filter(Boolean).join('\n')
  return `<!doctype html>
<html lang="zh-CN" data-theme="${escapeHtml(result.theme)}" data-hydration="1" data-prerender="1">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>${escapeHtml(result.meta.title)}</title>
${metaHead}
${assetLines}
${extraLines}
  </head>
  <body>
    <div id="app">${result.appHtml}</div>
    <script type="application/json" id="${STATE_SCRIPT_ID}">${stateJson}</script>
  </body>
</html>
`
}

async function readJobInput(jobArg) {
  let text
  try {
    if (jobArg === '-') {
      const chunks = []
      for await (const chunk of process.stdin) chunks.push(chunk)
      text = Buffer.concat(chunks).toString('utf8')
    } else {
      text = await readFile(resolve(process.cwd(), String(jobArg)), 'utf8')
    }
  } catch (error) {
    throw new CliError('JOB_READ_FAILED', `读取作业文件失败：${error.message}`, 1)
  }
  try {
    return JSON.parse(text)
  } catch (error) {
    throw new CliError('INVALID_JSON', `作业 JSON 解析失败：${error.message}`, 1)
  }
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  if (args.help) {
    process.stdout.write(USAGE)
    return
  }
  if (typeof args.job !== 'string' || args.job === '') {
    throw new CliError('MISSING_JOB_ARG', '缺少 --job <作业 JSON 文件 | ->；用 --help 查看契约', 1)
  }
  const distDir = args.dist ? resolve(process.cwd(), String(args.dist)) : join(APP_ROOT, 'dist')
  const ssrEntry = args.ssr
    ? resolve(process.cwd(), String(args.ssr))
    : join(APP_ROOT, 'dist-ssr', 'entry-server.js')

  const jobInput = await readJobInput(args.job)
  if (!existsSync(join(distDir, 'index.html'))) {
    throw new CliError('DIST_NOT_FOUND', `找不到客户端构建：${join(distDir, 'index.html')}（先 npm run build）`, 2)
  }
  const distHtml = await readFile(join(distDir, 'index.html'), 'utf8')
  const assets = extractAssets(distHtml)
  const manifest = loadManifest(distDir)
  let fileLayer = null
  const fileOverlayPath = join(distDir, 'site.config.json')
  if (existsSync(fileOverlayPath)) {
    try {
      fileLayer = JSON.parse(await readFile(fileOverlayPath, 'utf8'))
    } catch {
      fileLayer = null
    }
  }
  if (!existsSync(ssrEntry)) {
    throw new CliError(
      'SSR_BUNDLE_MISSING',
      `找不到服务端构建：${ssrEntry}（先 npm run build:ssr 或 npm run build）`,
      2,
    )
  }
  let mod
  try {
    mod = await import(pathToFileURL(ssrEntry).href)
  } catch (error) {
    throw new CliError('SSR_BUNDLE_LOAD_FAILED', `加载服务端构建失败：${error.message}`, 2)
  }
  if (typeof mod.renderRequest !== 'function') {
    throw new CliError('SSR_BUNDLE_INVALID', '服务端构建没有导出 renderRequest', 2)
  }
  let rendered
  try {
    rendered = await mod.renderRequest(jobInput, {
      buildId: assets.buildId,
      fileLayer,
      defaultClock: shanghaiClock(),
    })
  } catch (error) {
    const code = error && typeof error.code === 'string' ? error.code : 'RENDER_FAILED'
    const exitCode = code === 'ROUTE_MISMATCH' || code === 'RENDER_FAILED' ? 2 : 1
    throw new CliError(code, error instanceof Error ? error.message : String(error), exitCode, {
      jobIndex: error?.jobIndex ?? undefined,
      route: error?.route ?? undefined,
    })
  }

  const results = rendered.map((result) => {
    const routeAssets = routeAssetsFor(manifest, result.page, assets.buildId)
    const html = buildHtml(
      result,
      { ...assets, routeStyles: routeAssets.styles, routePreloads: routeAssets.preloads },
      safeJson(result.payload),
    )
    return {
      route: result.route,
      page: result.page,
      routeName: result.routeName,
      clock: result.payload.clock,
      title: result.meta.title,
      description: result.meta.description,
      canonical: result.meta.canonical,
      image: result.meta.image,
      file: fileForRoute(result.route),
      bytes: Buffer.byteLength(html),
      hash: `sha256:${createHash('sha256').update(html).digest('hex')}`,
      html,
    }
  })
  process.stdout.write(
    `${JSON.stringify({ version: 1, ok: true, buildId: assets.buildId, results })}\n`,
  )
}

main().catch((error) => {
  const payload = {
    ok: false,
    error: {
      code: error instanceof CliError ? error.code : 'RENDER_FAILED',
      message: error instanceof Error ? error.message : String(error),
      ...(error instanceof CliError && error.jobIndex !== null ? { jobIndex: error.jobIndex } : {}),
      ...(error instanceof CliError && error.route ? { route: error.route } : {}),
    },
  }
  process.stderr.write(`${JSON.stringify(payload)}\n`)
  process.exitCode = error instanceof CliError ? error.exitCode : 2
})
