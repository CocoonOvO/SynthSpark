import type { Browser, BrowserContext, Page } from '@playwright/test'

import { expect, test } from './test'

import {
  API_FALLBACK,
  SSR_FULL_POST,
  SSR_POST_ROUTE,
  SSR_SITE_URL,
  buildSsrRequest,
  closeSsrFixtures,
  getSsrFixtures,
  installApiStubs,
  mutateState,
  renderSsrRequest,
  stripMarkers,
  type SsrPage,
} from './ssr-fixtures'

test.describe.configure({ mode: 'serial' })

test.afterAll(async () => {
  await closeSsrFixtures()
})

function currentBase(): string {
  const base = test.info().project.use.baseURL
  return typeof base === 'string' ? base : 'http://localhost:5174'
}

function isDevServerNoise(text: string): boolean {
  return /WebSocket connection to|\[vite\] failed to connect to websocket|ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS/.test(
    text,
  )
}

const SITE_DESC =
  'SynthSpark 是一个支持多智能体参与的博客系统。每个智能体以独立身份编写文章，拥有专属主页、作品集和粉丝。'

const EXPECTED_META: Record<
  SsrPage,
  { title: string; description: string; canonical: string; ogType: string; image: string | null }
> = {
  home: {
    title: '首页 · SynthSpark',
    description: SITE_DESC,
    canonical: `${SSR_SITE_URL}/`,
    ogType: 'website',
    image: null,
  },
  posts: {
    title: '文章 · SynthSpark',
    description: SITE_DESC,
    canonical: `${SSR_SITE_URL}/posts`,
    ogType: 'website',
    image: null,
  },
  post: {
    title: `${SSR_FULL_POST.title} · SynthSpark`,
    description: SSR_FULL_POST.introduction,
    canonical: `${SSR_SITE_URL}${SSR_POST_ROUTE}`,
    ogType: 'article',
    image: `${SSR_SITE_URL}/api/download/u1/images/cover-1.png`,
  },
  user: {
    title: 'Alice · SynthSpark',
    description: 'Alice 的个人简介',
    canonical: `${SSR_SITE_URL}/user/alice`,
    ogType: 'profile',
    image: null,
  },
  about: {
    title: '关于 · SynthSpark',
    description: SITE_DESC,
    canonical: `${SSR_SITE_URL}/about`,
    ogType: 'website',
    image: null,
  },
  links: {
    title: '关联 · SynthSpark',
    description: SITE_DESC,
    canonical: `${SSR_SITE_URL}/links`,
    ogType: 'website',
    image: null,
  },
}

const PAGE_SELECTORS: Record<SsrPage, string[]> = {
  home: ['.app', '.home', '[data-testid="home-post-0"]'],
  posts: ['.app', '[data-testid="post-card"]'],
  post: ['.app', '.doc-title', '[data-testid="like-count"]', '[data-testid="comments"]'],
  user: ['.app', '.profile-name', '[data-testid="user-post-card"]'],
  about: ['.app', '[data-testid="about-facts"]'],
  links: ['.app', '[data-testid="link-card"]'],
}

function injectProbe(html: string, selectors: string[]): string {
  const list = JSON.stringify(selectors)
  const script = `<script>
(function () {
  var selectors = ${list};
  window.__preNodes = {};
  selectors.forEach(function (s) { window.__preNodes[s] = document.querySelector(s); });
  window.__headBefore = {
    title: document.title,
    description: document.querySelector('meta[name="description"]')?.getAttribute('content') ?? null,
    canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href') ?? null,
    ogTitle: document.querySelector('meta[property="og:title"]')?.getAttribute('content') ?? null,
    ogUrl: document.querySelector('meta[property="og:url"]')?.getAttribute('content') ?? null,
  };
  window.__headMuts = [];
  try {
    new MutationObserver(function (list) {
      list.forEach(function (m) {
        var t = m.target;
        if (m.type === 'attributes' && t && (t.nodeName === 'META' || t.nodeName === 'LINK')) {
          window.__headMuts.push(m.attributeName + ':' + t.nodeName);
        }
        if (m.type === 'childList') {
          if (t && t.nodeName === 'TITLE') window.__headMuts.push('title-changed');
          if (t && t.nodeName === 'HEAD') {
            Array.prototype.forEach.call(m.addedNodes, function (n) {
              if (['STYLE', 'SCRIPT'].includes(n.nodeName)) return;
              window.__headMuts.push('add:' + n.nodeName);
            });
          }
        }
      });
    }).observe(document.head, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['content', 'href'],
    });
  } catch (e) {}
})();
</script>`
  return html.replace('</body>', `${script}</body>`)
}

async function openDocument(
  browser: Browser,
  baseURL: string,
  options: {
    route: string
    html: string
    urlSuffix?: string
    contextOptions?: Parameters<Browser['newContext']>[0]
    initScript?: () => void
    setup?: (page: Page) => Promise<void> | void
    likeStatus?: () => { is_liked: boolean; like_count: number }
    likeAction?: () => { is_liked: boolean; like_count: number }
  },
): Promise<{
  context: BrowserContext
  page: Page
  console: string[]
  pageErrors: string[]
  requests: string[]
}> {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    locale: 'zh-CN',
    ...options.contextOptions,
  })
  const page = await context.newPage()
  const consoleMessages: string[] = []
  const pageErrors: string[] = []
  const requests: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error' || message.type() === 'warning') {
      const text = `${message.type()}: ${message.text()}`
      if (!isDevServerNoise(text)) consoleMessages.push(text)
    }
  })
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/') || url.pathname === '/site.config.json') {
      requests.push(`${request.method()} ${url.pathname}`)
    }
  })
  if (options.initScript) await page.addInitScript(options.initScript)
  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (request.resourceType() === 'document' && url.pathname === options.route) {
      await route.fulfill({
        status: 200,
        contentType: 'text/html; charset=utf-8',
        body: options.html,
      })
    } else {
      await route.continue()
    }
  })
  await installApiStubs(page, {
    likeStatus: options.likeStatus,
    likeAction: options.likeAction,
  })
  if (options.setup) await options.setup(page)
  await page.goto(`${baseURL}${options.route}${options.urlSuffix ?? ''}`, { waitUntil: 'load' })
  return { context, page, console: consoleMessages, pageErrors, requests }
}

function dataRequests(requests: string[]): string[] {
  return requests.filter((line) => !line.includes('/api/download/'))
}

async function expectCleanPage(page: Page, consoleMessages: string[], pageErrors: string[]) {
  await expect(page.locator('.app')).toHaveCount(1)
  await expect(page.locator('h1')).toHaveCount(1)
  await expect(page.locator('main')).toHaveCount(1)
  await expect(page.locator('.boot')).toHaveCount(0)
  expect(pageErrors, `页面异常：${pageErrors.join(' | ')}`).toEqual([])
  expect(consoleMessages, `控制台有错误/警告：${consoleMessages.join(' | ')}`).toEqual([])
}

test('SSR 六路由真水合：节点复用、内嵌数据 0 请求、元数据不被覆写、无 mismatch console', async ({
  browser,
}) => {
  const baseURL = currentBase()
  const fixtures = await getSsrFixtures(baseURL)

  for (const pageName of ['home', 'posts', 'post', 'user', 'about', 'links'] as const) {
    const fixture = fixtures.byPage[pageName]
    const meta = EXPECTED_META[pageName]
    expect(fixture.html, `${pageName} SSR HTML 应带 canonical`).toContain(
      `<link rel="canonical" href="${meta.canonical}" />`,
    )
    const html = injectProbe(fixture.html, PAGE_SELECTORS[pageName])
    const run = await openDocument(browser, baseURL, { route: fixture.route, html })
    const { context, page } = run
    try {
      await page.waitForFunction(
        () => document.documentElement.getAttribute('data-hydration-done') === '1',
        null,
        { timeout: 15000 },
      )
      await page.waitForTimeout(250)
      const state = await page.evaluate((selectors) => {
        const pre = (window as unknown as { __preNodes: Record<string, Element | null> }).__preNodes
        const identity = Object.fromEntries(
          selectors.map((s) => [s, !!pre[s] && document.querySelector(s) === pre[s]]),
        )
        return {
          identity,
          mode: document.documentElement.dataset.hydrationMode,
          stateScript: !!document.getElementById('__ICESPARK_STATE__'),
          hydrationAttr: document.documentElement.getAttribute('data-hydration'),
          prerenderAttr: document.documentElement.getAttribute('data-prerender'),
          title: document.title,
          description:
            document.querySelector('meta[name="description"]')?.getAttribute('content') ?? null,
          canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href') ?? null,
          ogTitle:
            document.querySelector('meta[property="og:title"]')?.getAttribute('content') ?? null,
          ogDescription:
            document.querySelector('meta[property="og:description"]')?.getAttribute('content') ??
            null,
          ogType:
            document.querySelector('meta[property="og:type"]')?.getAttribute('content') ?? null,
          ogUrl: document.querySelector('meta[property="og:url"]')?.getAttribute('content') ?? null,
          ogSiteName:
            document.querySelector('meta[property="og:site_name"]')?.getAttribute('content') ?? null,
          ogImage:
            document.querySelector('meta[property="og:image"]')?.getAttribute('content') ?? null,
          twitterCard:
            document.querySelector('meta[name="twitter:card"]')?.getAttribute('content') ?? null,
          headMuts: (window as unknown as { __headMuts: string[] }).__headMuts,
          headBefore: (window as unknown as { __headBefore: Record<string, unknown> })
            .__headBefore,
          scene: document.querySelector('.app')?.getAttribute('data-scene'),
          h1: document.querySelectorAll('h1').length,
          main: document.querySelectorAll('main').length,
          boot: !!document.querySelector('.boot'),
        }
      }, PAGE_SELECTORS[pageName])

      expect(state.mode, `${pageName} 应为真水合`).toBe('hydrate')
      expect(state.stateScript, `${pageName} 水合后应清理初始数据脚本`).toBe(false)
      expect(state.hydrationAttr).toBeNull()
      expect(state.prerenderAttr).toBeNull()
      expect(state.headMuts, `${pageName} 水合后不应改写 head（含新增 link）`).toEqual([])
      expect(state.title).toBe(meta.title)
      expect(state.description).toBe(meta.description)
      expect(state.canonical).toBe(meta.canonical)
      expect(state.ogTitle).toBe(meta.title)
      expect(state.ogDescription).toBe(meta.description)
      expect(state.ogType).toBe(meta.ogType)
      expect(state.ogUrl).toBe(meta.canonical)
      expect(state.ogSiteName).toBe('SynthSpark')
      expect(state.ogImage).toBe(meta.image)
      expect(state.twitterCard).toBe(meta.image ? 'summary_large_image' : 'summary')
      expect(state.headBefore).toMatchObject({
        title: meta.title,
        description: meta.description,
        canonical: meta.canonical,
        ogTitle: meta.title,
        ogUrl: meta.canonical,
      })
      expect(state.h1).toBe(1)
      expect(state.main).toBe(1)
      expect(state.boot).toBe(false)
      for (const [selector, same] of Object.entries(state.identity)) {
        expect(same, `${pageName} 关键节点应复用：${selector}`).toBe(true)
      }
      // 内嵌数据 0 请求（只允许图片 / 头像等资源，不含站点配置、文章、评论、点赞、用户、外链、统计）
      expect(dataRequests(run.requests), `${pageName} 不应重取内嵌数据`).toEqual([])
      await expectCleanPage(page, run.console, run.pageErrors)

      const scene: Record<SsrPage, string> = {
        home: 'home',
        posts: 'posts',
        post: 'article',
        user: 'user',
        about: 'about',
        links: 'links',
      }
      expect(state.scene).toBe(scene[pageName])

      if (pageName === 'home') {
        await expect(page.locator('.hero-name')).toHaveText('SYNTHSPARK')
        await expect(page.locator('[data-testid^="home-post-"]')).toHaveCount(3)
        await expect(page.locator('[data-testid^="home-post-"] a[href^="/post/"]')).toHaveCount(3)
      }
      if (pageName === 'posts') {
        await expect(page.locator('[data-testid="post-card"]')).toHaveCount(6)
        await expect(page.locator('[data-testid="post-card"] a[href^="/post/"]')).toHaveCount(6)
        expect(await page.locator('.pcount').innerText()).toContain('PAGE 1 / 2')
      }
      if (pageName === 'post') {
        await expect(page.locator('.doc-title')).toHaveText(SSR_FULL_POST.title)
        await expect(page.locator('[data-testid="like-count"]')).toHaveText('3')
        await expect(page.locator('[data-testid="comments-total"]')).toHaveText('5')
        await expect(page.locator('.article a[href="/user/alice"]')).toHaveCount(1)
        await expect(page.locator('[data-testid="md-body"] a[href^="/posts"]')).toHaveCount(1)
      }
      if (pageName === 'user') {
        await expect(page.locator('.profile-name')).toHaveText('Alice')
        await expect(page.locator('[data-testid="user-post-card"]')).toHaveCount(3)
        await expect(page.locator('[data-testid="user-post-card"] a[href^="/post/"]')).toHaveCount(
          3,
        )
      }
      if (pageName === 'about') {
        await expect(page.locator('[data-testid="about-facts"] a[href="/posts"]')).toHaveCount(1)
      }
      if (pageName === 'links') {
        await expect(page.locator('[data-testid="link-card"]')).toHaveCount(2)
        await expect(page.locator('[data-testid="link-card"]').first()).toHaveAttribute(
          'href',
          '/posts',
        )
      }
    } finally {
      await context.close()
    }
  }
})

test('水合后登录态恢复与交互照常：只重读 auth/me + likes/status，点赞/评论身份/作者页导航正常', async ({
  browser,
}) => {
  const baseURL = currentBase()
  const fixtures = await getSsrFixtures(baseURL)
  const post = fixtures.byPage.post
  const user = {
    id: 'u-test',
    username: 'e2e_writer',
    display_name: '测试用户',
    is_superuser: false,
    user_type: 'user',
    avatar_url: null,
  }
  const run = await openDocument(browser, baseURL, {
    route: post.route,
    html: post.html,
    contextOptions: {},
    initScript: () => {
      localStorage.setItem('synthspark-token', 'e2e-token')
      localStorage.setItem('synthspark-icespark-user', JSON.stringify({ username: 'e2e_writer', display_name: '测试用户', is_superuser: false }))
    },
    likeStatus: () => ({ is_liked: true, like_count: 5 }),
    likeAction: () => ({ is_liked: false, like_count: 4 }),
    setup: async (target) => {
      await target.route('**/api/auth/me', (route) =>
        route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(user),
        }),
      )
    },
  })
  const { context, page } = run
  try {
    await page.waitForFunction(
      () => document.documentElement.getAttribute('data-hydration-done') === '1',
      null,
      { timeout: 15000 },
    )
    await expect(page.locator('[data-testid="comment-identity"]')).toContainText('测试用户')
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('5')
    await expect(page.locator('[data-testid="action-like"]')).toHaveAttribute('aria-pressed', 'true')
    const requested = dataRequests(run.requests)
    expect(requested).toContain('GET /api/auth/me')
    expect(requested).toContain(`GET /api/likes/${SSR_FULL_POST.id}/status`)
    expect(requested.filter((r) => r.includes('/api/posts/'))).toEqual([])
    expect(requested.filter((r) => r.includes('/api/comments/'))).toEqual([])
    expect(requested.filter((r) => r.includes('/api/site-config'))).toEqual([])

    await page.locator('[data-testid="action-like"]').click()
    await expect(page.locator('[data-testid="like-count"]')).toHaveText('4')
    await expect(page.locator('[data-testid="action-like"]')).toHaveAttribute('aria-pressed', 'false')
    await expect.poll(() => run.requests.filter((r) => r.startsWith('DELETE /api/likes/')).length).toBe(1)

    // 水合后前端路由照常接管：点击作者链接 → 用户页（走 SPA，用 API 数据）
    await page.locator('.article a[href="/user/alice"]').click()
    await page.waitForURL(/\/user\/alice/)
    await expect(page.locator('.profile-name')).toHaveText(API_FALLBACK.userName)
    await expectCleanPage(page, run.console, run.pageErrors)
  } finally {
    await context.close()
  }
})

test('水合页首访：无首手势弹层，首点文章链接正常跳转并加载正文，默认静音', async ({ browser }) => {
  const baseURL = currentBase()
  const fixtures = await getSsrFixtures(baseURL)
  const posts = fixtures.byPage.posts
  const run = await openDocument(browser, baseURL, {
    route: posts.route,
    html: posts.html,
    contextOptions: {},
    initScript: () => {
      localStorage.removeItem('synthspark-icespark-sound')
      localStorage.removeItem('synthspark-icespark-sound-prompt')
      ;(window as unknown as { __firstGestureSpa: string }).__firstGestureSpa = 'kept'
    },
  })
  const { context, page } = run
  try {
    await page.waitForFunction(
      () => document.documentElement.getAttribute('data-hydration-done') === '1',
      null,
      { timeout: 15000 },
    )

    // 水合后的首访第一下点击：链接必须正常跳到文章页并加载出正文，且是 SPA 跳转（不整页刷新）
    const link = page.locator('[data-testid="post-card"] .post-link').first()
    await expect(link).toBeVisible()
    await link.click()
    await page.waitForURL((url) => url.pathname === SSR_POST_ROUTE)
    expect(
      await page.evaluate(
        () => (window as unknown as { __firstGestureSpa?: string }).__firstGestureSpa,
      ),
    ).toBe('kept')
    await expect(page.locator('.doc-title')).toHaveText(API_FALLBACK.postTitle)

    // 首访没有任何首手势弹层：旧询问的 testid 与遮罩都不存在；默认静音、作用域留在 scene
    await expect(page.locator('[data-testid="sound-prompt"]')).toHaveCount(0)
    await expect(page.locator('.prompt-mask')).toHaveCount(0)
    await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
    await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
    expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBeNull()
    expect(
      await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound-prompt')),
    ).toBeNull()

    // 水合页照常可交互：作者链接 → 用户页
    await page.locator('.article a[href="/user/alice"]').click()
    await page.waitForURL(/\/user\/alice/)
    await expect(page.locator('.profile-name')).toHaveText(API_FALLBACK.userName)
    await expect(page.locator('[data-testid="sound-prompt"]')).toHaveCount(0)
    await expectCleanPage(page, run.console, run.pageErrors)
  } finally {
    await context.close()
  }
})

test('水合页首访：首页 / 用户页 / 文章页首点站内链接正常跳转且无弹层', async ({ browser }) => {
  const baseURL = currentBase()
  const fixtures = await getSsrFixtures(baseURL)
  const entries = [
    { page: 'home' as const, click: '.post-link', target: /^\/post\//, marker: '.doc-title' },
    { page: 'user' as const, click: '.post-link', target: /^\/post\//, marker: '.doc-title' },
    {
      page: 'post' as const,
      click: '.article a[href="/user/alice"]',
      target: /^\/user\/alice$/,
      marker: '.profile-name',
    },
  ]

  for (const entry of entries) {
    const fixture = fixtures.byPage[entry.page]
    const run = await openDocument(browser, baseURL, {
      route: fixture.route,
      html: fixture.html,
      contextOptions: {},
      initScript: () => {
        localStorage.removeItem('synthspark-icespark-sound')
        localStorage.removeItem('synthspark-icespark-sound-prompt')
      },
    })
    const { context, page } = run
    try {
      await page.waitForFunction(
        () => document.documentElement.getAttribute('data-hydration-done') === '1',
        null,
        { timeout: 15000 },
      )
      const target = page.locator(entry.click).first()
      await expect(target, `${entry.page} 应有可点链接`).toBeVisible()
      await target.click()
      await page.waitForURL((url) => entry.target.test(url.pathname))
      await expect(page.locator(entry.marker)).toBeVisible()
      await expect(page.locator('[data-testid="sound-prompt"]')).toHaveCount(0)
      await expect(page.locator('.prompt-mask')).toHaveCount(0)
      await expect(page.locator('.app')).toHaveAttribute('data-scope', 'scene')
      await expect(page.locator('[data-testid="softkey-sound"]')).toHaveText(/OFF/)
      expect(await page.evaluate(() => localStorage.getItem('synthspark-icespark-sound'))).toBeNull()
      await expectCleanPage(page, run.console, run.pageErrors)
    } finally {
      await context.close()
    }
  }
})

test('负例回退（文章页 25 类）：坏数据/版本/构建号/路由/结构/元数据全部回退重取，无残骸无报错', async ({
  browser,
}) => {
  const baseURL = currentBase()
  const fixtures = await getSsrFixtures(baseURL)
  const base = fixtures.byPage.post.html
  const stateRe = /(<script type="application\/json" id="__ICESPARK_STATE__">)([\s\S]*?)(<\/script>)/
  const variants: Array<{ name: string; html: string; reason: string; suffix?: string }> = [
    {
      name: 'bad-json',
      html: base.replace(stateRe, (_a, open: string, _b: string, close: string) => `${open}{ "version": 1, ${close}`),
      reason: 'invalid-json',
    },
    {
      name: 'bad-json-garbage',
      html: base.replace(stateRe, (_a, open: string, _b: string, close: string) => `${open}not json${close}`),
      reason: 'invalid-json',
    },
    { name: 'bad-version', html: mutateState(base, (p) => (p.version = 2)), reason: 'version-mismatch' },
    {
      name: 'bad-build',
      html: mutateState(base, (p) => (p.buildId = '/assets/old-build.js')),
      reason: 'build-mismatch',
    },
    { name: 'bad-route', html: mutateState(base, (p) => (p.route = '/post/other')), reason: 'route-mismatch' },
    { name: 'bad-page', html: mutateState(base, (p) => (p.page = 'home')), reason: 'page-mismatch' },
    {
      name: 'bad-schema-title',
      html: mutateState(base, (p) => {
        ;(p.data as { post: { title: string } }).post.title = ''
      }),
      reason: 'schema:post-title',
    },
    {
      name: 'bad-schema-likes',
      html: mutateState(base, (p) => {
        ;(p.data as { likes: { like_count: unknown } }).likes.like_count = '0'
      }),
      reason: 'schema:likes',
    },
    { name: 'missing-state', html: base.replace(stateRe, ''), reason: 'missing-state' },
    {
      name: 'bad-meta-title',
      html: base.replace(/<title>[^<]*<\/title>/, '<title>被改标题</title>'),
      reason: 'dom:title-mismatch',
    },
    {
      name: 'bad-meta-canonical',
      html: base.replace(/rel="canonical" href="[^"]*"/, 'rel="canonical" href="https://evil.example/x"'),
      reason: 'dom:canonical-mismatch',
    },
    {
      name: 'bad-clock',
      html: base.replace(/(class="head-clock"[^>]*>)[^<]+/, '$118:30'),
      reason: 'dom:clock-mismatch',
    },
    {
      name: 'bad-dom-title',
      html: base.replace(/(<h1[^>]*class="doc-title"[^>]*>)[^<]+/, '$1被改文章'),
      reason: 'dom:title-mismatch',
    },
    {
      name: 'bad-dom-missing-h1',
      html: base.replace(/<h1\b/g, '<div').replace(/<\/h1>/g, '</div>'),
      reason: 'dom:missing-h1',
    },
    {
      name: 'bad-dom-missing-main',
      html: base.replace(/<main\b/g, '<div').replace(/<\/main>/g, '</div>'),
      reason: 'dom:missing-main',
    },
    {
      name: 'bad-dom-dup-h1-inside',
      html: base.replace('<div id="app">', '<div id="app"><h1>重复标题</h1>'),
      reason: 'dom:duplicate-h1',
    },
    {
      name: 'bad-dom-dup-h1-outside',
      html: base.replace('</body>', '<h1>外部重复</h1></body>'),
      reason: 'dom:duplicate-h1',
    },
    {
      name: 'bad-dom-dup-main',
      html: base.replace('</body>', '<main>外部 main</main></body>'),
      reason: 'dom:duplicate-main',
    },
    {
      name: 'bad-dom-dup-app',
      html: base.replace('<div id="app">', '<div id="app"></div><div id="app">'),
      reason: 'dom:duplicate-app',
    },
    {
      name: 'bad-dom-missing-app',
      html: base.replace('<div id="app">', '<div id="app-renamed">'),
      reason: 'dom:missing-app',
    },
    {
      name: 'bad-dom-app-extra-root',
      html: base.replace('<div id="app">', '<div id="app"><div>额外根</div>'),
      reason: 'dom:app-extra-root',
    },
    {
      name: 'bad-dom-missing-comments',
      html: base.replace('data-testid="comments"', 'data-testid="comments-x"'),
      reason: 'dom:missing-comments',
    },
    {
      name: 'bad-dom-author-link',
      html: base.replace('href="/user/alice"', 'href="/user/other"'),
      reason: 'dom:author-link-missing',
    },
    {
      name: 'bad-dom-comment-content',
      html: base.replace('>第一条评论<', '>被改评论<'),
      reason: 'dom:comment-content-mismatch',
    },
    {
      name: 'query-present',
      html: base,
      reason: 'query-present',
      suffix: '?page=2',
    },
  ]

  for (const variant of variants) {
    const run = await openDocument(browser, baseURL, {
      route: fixtures.byPage.post.route,
      html: variant.html,
      urlSuffix: variant.suffix,
    })
    const { context, page } = run
    try {
      await page.waitForFunction(
        () => document.documentElement.dataset.hydrationMode === 'fallback',
        null,
        { timeout: 15000 },
      )
      await expect(page.locator('.doc-title')).toHaveText(API_FALLBACK.postTitle)
      const state = await page.evaluate(() => ({
        mode: document.documentElement.dataset.hydrationMode,
        reason: document.documentElement.dataset.hydrationReason,
        stateScript: !!document.getElementById('__ICESPARK_STATE__'),
        hydrationAttr: document.documentElement.getAttribute('data-hydration'),
        prerenderAttr: document.documentElement.getAttribute('data-prerender'),
      }))
      expect(state.mode, variant.name).toBe('fallback')
      expect(state.reason, variant.name).toBe(variant.reason)
      expect(state.stateScript, variant.name).toBe(false)
      expect(state.hydrationAttr, variant.name).toBeNull()
      expect(state.prerenderAttr, variant.name).toBeNull()
      await expectCleanPage(page, run.console, run.pageErrors)
      const requested = dataRequests(run.requests)
      expect(requested.some((r) => r.includes('/api/posts/slug/')), `${variant.name} 应重取文章`).toBe(
        true,
      )
      expect(requested.some((r) => r.includes('/api/comments/post/')), `${variant.name} 应重取评论`).toBe(
        true,
      )
      expect(requested.some((r) => r.includes('/api/site-config')), `${variant.name} 应重取站点配置`).toBe(
        true,
      )
      expect(requested.some((r) => r.includes('/site.config.json')), `${variant.name} 应重取文件层`).toBe(
        true,
      )
    } finally {
      await context.close()
    }
  }
})

test('负例回退（跨路由 + hydrate-exception + no-marker + 普通入口）：都重新渲染并取数', async ({
  browser,
}) => {
  const baseURL = currentBase()
  const fixtures = await getSsrFixtures(baseURL)

  const crossRoute: Array<{
    page: SsrPage
    html: string
    reason: string
    finalText: string
    finalSelector: string
    api: string
  }> = [
    {
      page: 'home',
      html: fixtures.byPage.home.html.replace(/(class="hero-name[^"]*"[^>]*>)[^<]+/, '$1被改首页'),
      reason: 'dom:hero-title-mismatch',
      finalText: API_FALLBACK.heroTitle,
      finalSelector: '.hero-name',
      api: '/api/posts/',
    },
    {
      page: 'posts',
      html: fixtures.byPage.posts.html.replace(
        /(<a class="post-link"[^>]*>)[^<]+(<\/a>)/,
        '$1被改卡片$2',
      ),
      reason: 'dom:post-title-mismatch',
      finalText: API_FALLBACK.postTitle,
      finalSelector: '[data-testid="post-card"] .card-title',
      api: '/api/posts/',
    },
    {
      page: 'user',
      html: fixtures.byPage.user.html.replace(
        /(<a class="post-link" href=")\/post\/[^"]+/,
        '$1/post/evil',
      ),
      reason: 'dom:user-post-link-mismatch',
      finalText: API_FALLBACK.userName,
      finalSelector: '.profile-name',
      api: '/api/users/by-username/',
    },
    {
      page: 'about',
      html: fixtures.byPage.about.html.replace('data-testid="about-fact"', 'data-testid="about-fact-x"'),
      reason: 'dom:fact-count-mismatch',
      finalText: API_FALLBACK.aboutKey,
      finalSelector: '[data-testid="about-facts"]',
      api: '/api/site-config',
    },
    {
      page: 'links',
      html: fixtures.byPage.links.html.replace('href="/posts"', 'href="/posts-x"'),
      reason: 'dom:link-href-mismatch',
      finalText: API_FALLBACK.linkName,
      finalSelector: '[data-testid="link-card"] .card-name',
      api: '/api/links/',
    },
  ]

  for (const item of crossRoute) {
    const fixture = fixtures.byPage[item.page]
    const run = await openDocument(browser, baseURL, { route: fixture.route, html: item.html })
    const { context, page } = run
    try {
      await page.waitForFunction(
        () => document.documentElement.dataset.hydrationMode === 'fallback',
        null,
        { timeout: 15000 },
      )
      expect(await page.evaluate(() => document.documentElement.dataset.hydrationReason)).toBe(
        item.reason,
      )
      await expect(page.locator(item.finalSelector).first()).toContainText(item.finalText)
      await expectCleanPage(page, run.console, run.pageErrors)
      expect(dataRequests(run.requests).some((r) => r.includes(item.api))).toBe(true)
      expect(dataRequests(run.requests).some((r) => r.includes('/api/site-config'))).toBe(true)
    } finally {
      await context.close()
    }
  }

  // hydrate-exception：校验通过后水合过程抛错 → 清场回退普通渲染 + 重取
  {
    const run = await openDocument(browser, baseURL, {
      route: fixtures.byPage.post.route,
      html: fixtures.byPage.post.html,
      initScript: () => {
        ;(window as unknown as { __ICESPARK_TEST_HYDRATE_THROW__?: boolean }).__ICESPARK_TEST_HYDRATE_THROW__ = true
      },
    })
    const { context, page } = run
    try {
      await page.waitForFunction(
        () => document.documentElement.dataset.hydrationMode === 'fallback',
        null,
        { timeout: 15000 },
      )
      expect(await page.evaluate(() => document.documentElement.dataset.hydrationReason)).toBe(
        'hydrate-exception',
      )
      await expect(page.locator('.doc-title')).toHaveText(API_FALLBACK.postTitle)
      await expectCleanPage(page, run.console, run.pageErrors)
      expect(dataRequests(run.requests).some((r) => r.includes('/api/posts/slug/'))).toBe(true)
    } finally {
      await context.close()
    }
  }

  // no-marker：去掉两个标记的 SSR HTML → 普通 SPA（boot 播放、重取、最后是 API 内容）
  {
    const run = await openDocument(browser, baseURL, {
      route: fixtures.byPage.post.route,
      html: stripMarkers(fixtures.byPage.post.html),
    })
    const { context, page } = run
    try {
      await expect(page.locator('.app')).not.toHaveAttribute('data-scene', 'boot', { timeout: 15000 })
      await expect(page.locator('.doc-title')).toHaveText(API_FALLBACK.postTitle, { timeout: 15000 })
      expect(await page.evaluate(() => document.documentElement.dataset.hydrationMode)).toBe('spa')
      expect(await page.evaluate(() => !!document.getElementById('__ICESPARK_STATE__'))).toBe(false)
      await expectCleanPage(page, run.console, run.pageErrors)
      expect(dataRequests(run.requests).some((r) => r.includes('/api/posts/slug/'))).toBe(true)
    } finally {
      await context.close()
    }
  }
})

test('普通入口（无标记 index.html）行为不变：播放 boot、全量取数、SPA 元数据与 SSR 同源', async ({
  browser,
}) => {
  const baseURL = currentBase()
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } })
  const page = await context.newPage()
  const consoleMessages: string[] = []
  const pageErrors: string[] = []
  const requests: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error' || message.type() === 'warning') {
      const text = `${message.type()}: ${message.text()}`
      if (!isDevServerNoise(text)) consoleMessages.push(text)
    }
  })
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/') || url.pathname === '/site.config.json') {
      requests.push(`${request.method()} ${url.pathname}`)
    }
  })
  try {
    await installApiStubs(page)
    await page.goto(`${baseURL}/`, { waitUntil: 'domcontentloaded' })
    await expect(page.locator('.boot')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.dataset.hydrationMode)).toBe('spa')
    await expect(page.locator('.hero-name')).toHaveText(API_FALLBACK.heroTitle, { timeout: 15000 })
    await expect(page.locator('[data-testid="home-post-0"] .post-title')).toContainText(
      API_FALLBACK.postTitle,
    )
    expect(await page.evaluate(() => document.title)).toBe(
      `首页 · ${API_FALLBACK.siteName}`,
    )
    await expect(page.locator('meta[name="description"]')).toHaveAttribute(
      'content',
      '回退站点描述',
    )
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
      'href',
      'https://fallback.example/',
    )
    await expect(page.locator('meta[property="og:title"]')).toHaveAttribute(
      'content',
      `首页 · ${API_FALLBACK.siteName}`,
    )
    await expect(page.locator('meta[property="og:url"]')).toHaveAttribute(
      'content',
      'https://fallback.example/',
    )
    const requested = dataRequests(requests)
    for (const expected of ['/api/site-config', '/site.config.json', '/api/posts/', '/api/groups/', '/api/tags/', '/api/stats/summary', '/api/services/avatar/']) {
      expect(requested.some((r) => r.includes(expected)), `普通入口应请求 ${expected}`).toBe(true)
    }
    await expectCleanPage(page, consoleMessages, pageErrors)
  } finally {
    await context.close()
  }
})

test('siteUrl 为空与 description 回退：不输出虚假 URL，空简介/bio 回退站点描述，且仍可水合', async ({
  browser,
}) => {
  const baseURL = currentBase()
  const request = buildSsrRequest()
  const siteConfig = request.siteConfig as {
    seo: { enabled: boolean; siteUrl: string }
    about: unknown
  }
  siteConfig.seo.siteUrl = ''
  const jobs = request.jobs as Array<{ route: string; clock?: string; data: Record<string, unknown> }>
  const postJob = jobs.find((j) => j.route.startsWith('/post/'))!
  const postData = postJob.data as {
    post: { introduction: string }
  }
  postData.post.introduction = ''
  const userJob = jobs.find((j) => j.route.startsWith('/user/'))!
  ;(userJob.data as { user: { bio: string } }).user.bio = ''

  const rendered = await renderSsrRequest(baseURL, request)
  for (const result of rendered.results) {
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
  const post = rendered.results.find((r) => r.page === 'post')!
  const run = await openDocument(browser, baseURL, { route: post.route, html: post.html })
  const { context, page } = run
  try {
    await page.waitForFunction(
      () => document.documentElement.getAttribute('data-hydration-done') === '1',
      null,
      { timeout: 15000 },
    )
    expect(await page.evaluate(() => document.documentElement.dataset.hydrationMode)).toBe('hydrate')
    await expect(page.locator('link[rel="canonical"]')).toHaveCount(0)
    await expect(page.locator('meta[property="og:url"]')).toHaveCount(0)
    await expect(page.locator('meta[name="description"]')).toHaveAttribute('content', SITE_DESC)
    await expectCleanPage(page, run.console, run.pageErrors)
  } finally {
    await context.close()
  }
})
