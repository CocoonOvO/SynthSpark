import { expect, test, type Page } from './test'

import { booted } from './helpers'
import { stubTaskBoard } from './task-board-fixtures'

/**
 * **逐页的纯鼠标门** —— 硬要求「单独用鼠标能完成全部交互」的覆盖面补齐。
 *
 * 既有两道 parity 门守的是**外壳**那一层（软键、音效询问、底栏几何）；
 * 页面里的鼠标路径散在各自的 spec 里，但多数只是「点了一下」，**没有一处证明
 * 「这一整段旅程里一次键盘都没按过」**。这一份补的就是这个：每个用例装一个 keydown 记录器，
 * 全程只用 `page.mouse` / `page.click()` / `hover()`，最后断言记录器**是空的**。
 *
 * 为什么这条要求值得机器守：鼠标路径与键盘路径走的是**两套入口**（原生 click 事件 vs 手柄层
 * 派发的 `PadAction`），历史上真出过「键盘能做、鼠标不能」和反过来的偏差；而且鼠标路径
 * 还会踩到「划过共享焦点（静音）」「点不可聚焦空白处焦点回外壳」这类只有鼠标才触发的分支。
 *
 * 与 `parity-keyboard.spec.ts` 对称：那边断言「鼠标一次都没动过」。
 * 需要数据的地方一律打桩（不依赖真账号、不依赖库里有数据）。
 */

/** 装记录器：任何 keydown 都会被记下（捕获阶段，比组件监听早） */
/** 打桩成已登录的超管（与 parity-pages-keyboard.spec.ts 同一写法） */
/** 公开用户页的桩：按用户名给作者，按 author_id 给一篇已发布文章 */
async function stubAuthorPage(page: Page): Promise<void> {
  const post = {
    id: 'p-1',
    slug: 'user-post-1',
    title: '作者的文章',
    introduction: '摘要',
    cover_image: null,
    status: 'published',
    author_id: 'u-1',
    author_name: '测试作者',
    author_username: 'e2e_writer',
    author_avatar: null,
    author_type: 'user',
    tags: [],
    group_id: 'g-1',
    group_name: '技术',
    view_count: 3,
    like_count: 1,
    content: '# 正文\n\n内容。',
    created_at: '2026-09-20T10:00:00',
    updated_at: '2026-09-20T10:00:00',
    published_at: '2026-09-20T10:00:00',
  }
  await page.route(/\/api\/users\/by-username\//, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'u-1',
        username: 'e2e_writer',
        display_name: '测试作者',
        avatar_url: null,
        bio: null,
        user_type: 'user',
        created_at: '2026-09-01T00:00:00',
      }),
    }),
  )
  await page.route(/\/api\/(posts|comments|likes)\//, (route) => {
    const path = new URL(route.request().url()).pathname
    const body = path.startsWith('/api/comments/')
      ? { total: 0, comments: [] }
      : path.startsWith('/api/likes/')
        ? { post_id: 'p-1', like_count: 0, is_liked: false }
        : { items: [post], total: 1 }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body),
    })
  })
}

/** 审计接口桩：两页夹具（offset=0 两条、offset=10 一条，total=12 才算两页） */
async function stubAuditLogs(page: Page): Promise<void> {
  const base = {
    admin_id: 'e2e-admin-id',
    admin_username: 'e2e_boss',
    action: 'update',
    old_value: { site: { name: '旧名' } },
    new_value: { site: { name: '新名' } },
    ip_address: '203.0.113.7',
    user_agent: 'Mozilla/5.0 (e2e-browser)',
    created_at: '2026-09-29 14:11:48',
  }
  await page.route(/\/api\/admin\/site-config\/audit-logs/, (route) => {
    const offset = new URL(route.request().url()).searchParams.get('offset') ?? '0'
    const logs =
      offset === '0'
        ? [{ ...base, id: 7 }, { ...base, id: 6, created_at: '2026-09-28 10:00:00' }]
        : [{ ...base, id: 1, created_at: '2026-09-27 09:00:00' }]
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ logs, total: 12 }),
    })
  })
}

/** 打桩成已登录的普通作者（能写作、不能进管理页） */
async function author(page: Page): Promise<void> {
  const user = { id: 'e2e-id', username: 'e2e_writer', display_name: '测试作者', is_superuser: false }
  await page.addInitScript((u) => {
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(u))
  }, user)
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ...user, email: null, bio: null, avatar_url: null }),
    }),
  )
}

async function superuser(page: Page): Promise<void> {
  const user = { id: 'e2e-id', username: 'e2e_boss', display_name: '测试超管', is_superuser: true }
  await page.addInitScript((u) => {
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(u))
  }, user)
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ...user, email: null, bio: null, avatar_url: null }),
    }),
  )
}

async function installRecorder(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const store = window as unknown as { __keys: string[] }
    store.__keys = []
    document.addEventListener('keydown', (event) => store.__keys.push(event.key), true)
  })
}

/** 收工断言：这一段旅程里一次键盘都没按过 */
async function expectNoKeys(page: Page): Promise<void> {
  const keys = await page.evaluate(() => (window as unknown as { __keys: string[] }).__keys)
  expect(keys, `纯鼠标旅程里出现了按键：${keys.join(', ')}`).toEqual([])
}

const POSTS = [
  {
    id: 'p-1',
    title: '第一篇文章',
    slug: 'first-post',
    content: '# 第一篇文章\n\n这是一段用来验鼠标路径的正文。',
    introduction: '摘要一',
    cover_image: null,
    status: 'published',
    author_id: 'u-1',
    author_name: '测试作者',
    author_username: 'e2e_writer',
    author_avatar: null,
    author_type: 'user',
    tags: ['像素'],
    group_id: 'g-1',
    group_name: '技术',
    view_count: 3,
    like_count: 0,
    created_at: '2026-09-20T10:00:00',
    updated_at: '2026-09-20T10:00:00',
    published_at: '2026-09-20T10:00:00',
  },
]

const GROUPS = [
  {
    id: 'g-1',
    name: '技术',
    description: null,
    icon: null,
    sort_order: 1,
    post_count: 1,
    created_at: '2026-09-01T10:00:00',
    updated_at: '2026-09-01T10:00:00',
  },
]

/** 首页 / 列表 / 详情要的接口，单条正则内部分派（多条 route 只有最后注册的生效） */
async function stubContent(page: Page): Promise<void> {
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await page.route(/\/api\/(groups|posts|tags|comments|likes)(?:\/|$)/, (route) => {
    const method = route.request().method()
    const path = new URL(route.request().url()).pathname
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
    if (method === 'POST' && path === '/api/comments') {
      const payload = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>
      return json(
        {
          id: 'c-new',
          post_id: 'p-1',
          author: {
            id: 'anon-1',
            username: String(payload.author_name ?? '访客'),
            display_name: String(payload.author_name ?? '访客'),
          },
          content: payload.content,
          parent_id: payload.parent_id ?? null,
          is_deleted: false,
          created_at: '2026-09-21T10:00:00Z',
          updated_at: '2026-09-21T10:00:00Z',
          replies: [],
          reply_count: 0,
          total_reply_count: 0,
        },
        201,
      )
    }
    if (path.startsWith('/api/likes/')) {
      const liked = method === 'POST'
      return json(
        { post_id: 'p-1', like_count: liked ? 1 : 0, is_liked: liked },
        method === 'POST' ? 201 : 200,
      )
    }
    if (method === 'GET') {
      if (path === '/api/groups/') return json(GROUPS)
      if (path === '/api/tags/') return json([])
      if (path === '/api/posts/') return json({ items: POSTS, total: POSTS.length })
      if (path === '/api/posts/my') return json({ items: [], total: 0 })
      if (path.startsWith('/api/posts/slug/')) return json(POSTS[0])
      if (path.startsWith('/api/posts/')) return json(POSTS[0])
      if (path.startsWith('/api/comments/')) return json({ comments: [], total: 0 })
    }
    return route.fallback()
  })
}

test('纯鼠标：首页点卡进文章，再点「返回」回到来的那一页', async ({ page }) => {
  await installRecorder(page)
  await stubContent(page)
  await page.goto('/')
  await booted(page)

  await expect(page.locator('[data-testid="home-post-0"]')).toBeVisible()
  await page.hover('[data-testid="home-post-0"]')
  await page.click('[data-testid="home-post-0"]')

  await expect(page).toHaveURL(/\/post\/first-post$/)
  await expect(page.locator('[data-testid="md-body"]')).toBeVisible()

  // 操作条上的「返回」也是鼠标路径（`goBackOrPosts()`：有历史就 back）
  await page.click('[data-testid="action-back"]')
  await expect(page).toHaveURL(/\/$/)

  await expectNoKeys(page)
})

test('纯鼠标：文章页点赞与取消、评论框提交、关封面失败回退都不碰键盘', async ({ page }) => {
  await installRecorder(page)
  await stubContent(page)
  await page.goto('/post/first-post')
  await booted(page)

  // 点赞：点一下变「已点赞」并走真实 POST，再点一下取消（走 DELETE）
  const like = page.locator('[data-testid="action-like"]')
  await page.hover('[data-testid="action-like"]')
  await page.click('[data-testid="action-like"]')
  await expect(like).toContainText('已点赞')
  await expect(page.locator('[data-testid="like-count"]')).toHaveText('1')
  await page.click('[data-testid="action-like"]')
  await expect(like).toContainText('点赞')
  await expect(page.locator('[data-testid="like-count"]')).toHaveText('0')

  // 评论：点操作条聚焦评论框，鼠标填内容 + 匿名称呼并提交，评论出现在列表里、总数更新
  await page.click('[data-testid="action-comment"]')
  await expect(page.locator('[data-testid="comment-content"]')).toBeFocused()
  await page.fill('[data-testid="comment-content"]', '鼠标提交的评论')
  await page.fill('[data-testid="comment-author-name"]', '鼠标访客')
  await page.click('[data-testid="comment-submit"]')
  await expect(page.locator('[data-testid="comment-c-new"]')).toContainText('鼠标提交的评论')
  await expect(page.locator('[data-testid="comment-count"]')).toHaveText('1')

  // 封面为空：不摆空图框（无封面版式），正文照常可读
  await expect(page.locator('.img-frame')).toHaveCount(0)
  await expect(page.locator('[data-testid="md-body"]')).toBeVisible()

  await expectNoKeys(page)
})

test('纯鼠标：搜索页点类型筛选并翻页，再点结果进文章（零键盘）', async ({ page }) => {
  await installRecorder(page)
  const calls: { type: string; offset: string }[] = []
  await page.route(/\/api\/search\//, async (route) => {
    const params = new URL(route.request().url()).searchParams
    const type = params.get('type') ?? 'all'
    const offset = params.get('offset') ?? '0'
    calls.push({ type, offset })
    const json = (body: unknown) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
    if (type === 'comments') {
      return json({
        total: 1,
        comments: [
          {
            id: 'cm-1',
            post_id: 'p-1',
            content: '评论命中',
            author_name: '访客',
            created_at: '2026-09-21T10:00:00Z',
          },
        ],
      })
    }
    if (offset === '20') {
      return json({
        total: 25,
        posts: [{ ...POSTS[0], id: 'p-2', slug: 'second-post', title: '第二页文章' }],
      })
    }
    return json({ total: 25, posts: [{ ...POSTS[0], title: '第一页文章' }] })
  })
  await stubContent(page)

  await page.goto('/search')
  await booted(page)
  await page.fill('[data-testid="search-input"]', '像素')
  await page.click('[data-testid="search-submit"]')
  await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第一页文章')
  await expect(page.locator('[data-testid="search-page-info"]')).toHaveText('PAGE 1 / 2')

  // 点类型芯片：URL 写 type=comments、page 归零，结果换成评论
  await page.click('[data-testid="search-type-comments"]')
  await expect(page).toHaveURL((url) => url.searchParams.get('type') === 'comments')
  await expect(page.locator('[data-testid="search-comment-0"]')).toContainText('评论命中')
  expect(calls[calls.length - 1]).toEqual({ type: 'comments', offset: '0' })

  // 切回文章并点「下一页」：页码写 URL、拿到第二页
  await page.click('[data-testid="search-type-posts"]')
  await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第一页文章')
  await page.click('[data-testid="search-next"]')
  await expect(page).toHaveURL((url) => url.searchParams.get('page') === '2')
  await expect(page.locator('[data-testid="search-post-0"]')).toContainText('第二页文章')
  expect(calls[calls.length - 1]).toEqual({ type: 'posts', offset: '20' })

  // 点结果进文章
  await page.click('[data-testid="search-post-0"]')
  await expect(page).toHaveURL(/\/post\/second-post$/)
  await expect(page.locator('[data-testid="md-body"]')).toBeVisible()

  await expectNoKeys(page)
})

test('纯鼠标：列表页点芯片筛选、点「清除」回无筛选、点卡进文章', async ({ page }) => {
  await installRecorder(page)
  await stubContent(page)
  await page.goto('/posts')
  await booted(page)

  // 点分组芯片即筛选（URL 是唯一真相）。芯片的 testid 用的是**分组名**（见 `frowGroups`）
  await page.hover('[data-testid="group-技术"]')
  await page.click('[data-testid="group-技术"]')
  await expect(page).toHaveURL(/group=/)
  await expect(page.locator('[data-testid="group-技术"]')).toHaveClass(/on/)

  // 「✕ 清除」也是鼠标路径（这颗按钮点完会把自己卸载掉 —— 焦点兜底见 §32.2）
  await page.click('[data-testid="filter-clear"]')
  await expect(page).not.toHaveURL(/group=/)

  // 点卡片进文章：鼠标与键盘要到同一个落点
  await page.click('[data-testid="post-card"]')
  await expect(page).toHaveURL(/\/post\/first-post$/)
  await expect(page.locator('[data-testid="md-body"]')).toBeVisible()

  await expectNoKeys(page)
})

test('纯鼠标：关联页点卡片进站内页（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  // 关联页是唯一一处「卡片 = 链接」的页面：站内路径走前端路由，绝对链接开新标签页。
  // 这里只放站内路径（`/posts` 是标签页之一的路径 → `switchTab`），好在同一页里验完。
  await page.route(/\/api\/links\//, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'l-1',
          name: '去文章页',
          url: '/posts',
          cover_image: null,
          sort_order: 1,
          created_at: '2026-09-20T10:00:00',
          updated_at: '2026-09-20T10:00:00',
        },
      ]),
    }),
  )

  await page.goto('/links')
  await booted(page)
  await expect(page.locator('[data-testid="link-card"]')).toHaveCount(1)

  await page.hover('[data-testid="link-card"]')
  await expect(page.locator('[data-testid="link-card"]')).toHaveClass(/is-focused/)
  await page.click('[data-testid="link-card"]')
  await expect(page).toHaveURL(/\/posts$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'posts')

  await expectNoKeys(page)
})

test('纯鼠标：管理页读一条、改一条（编辑 → 保存）全程零键盘', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    // 音效询问标记必须写：它是**首次手势**触发的模态，不写就会被 Playwright 的第一下点击撞上，
    // 那一下被弹窗吃掉 → 卡片按钮其实没点到（这个坑本条用例真踩过）
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
    const user = { id: 'e2e-id', username: 'e2e_boss', display_name: '测试超管', is_superuser: true }
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(user))
  })
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'e2e-id',
        username: 'e2e_boss',
        display_name: '测试超管',
        is_superuser: true,
      }),
    }),
  )
  const writes: string[] = []
  await page.route(/\/api\/links\//, async (route) => {
    const method = route.request().method()
    const link = {
      id: 'l-1',
      name: '示例站点',
      url: 'https://example.com/',
      cover_image: null,
      sort_order: 1,
      created_at: '2026-09-20T10:00:00',
      updated_at: '2026-09-20T10:00:00',
    }
    if (method === 'GET') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([link]),
      })
    }
    writes.push(method)
    return route.fulfill({
      status: method === 'POST' ? 201 : 200,
      contentType: 'application/json',
      body: JSON.stringify(link),
    })
  })

  await page.goto('/admin/links')
  await booted(page)
  await expect(page.locator('[data-testid="admin-link-card"]')).toHaveCount(1)

  // 点「编辑」→ 表单被现值填满；改一个字段；点「保存修改」→ PUT
  await page.click('[data-testid="link-edit"]')
  await expect(page.locator('[data-testid="link-name"]')).toHaveValue('示例站点')
  await page.fill('[data-testid="link-name"]', '示例站点 v2')
  await page.click('[data-testid="link-save"]')
  await expect(page.locator('[data-testid="link-form-note"]')).toContainText('已保存')
  expect(writes).toEqual(['PUT'])

  await expectNoKeys(page)
})

test('纯鼠标：站点设置页点段换页、点进字段改一处、点保存（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await superuser(page)

  const puts: Record<string, unknown>[] = []
  await page.route('**/api/admin/site-config', (route) => {
    if (route.request().method() === 'PUT') {
      puts.push(JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>)
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true }),
      })
    }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        site: { name: '鼠标站点', title: '', description: '', icp: '', defaultTheme: 'icespark', logo: '' },
        navbar: { logo: '', navItems: [] },
        footer: { copyright: '', slogan: '', links: [] },
        home: { title: '旧横幅', desc: '' },
        about: { body: '' },
      }),
    })
  })

  await page.goto('/admin/site')
  await booted(page)
  await expect(page.locator('[data-testid="admin-site-ready"]')).toBeVisible()

  // 点段直接换页（键盘那边要先 ↓ 再 ENTER，这里是鼠标直达）
  await page.click('[data-testid="admin-site-segment"][data-segment="home"]')
  await expect(page.locator('[data-testid="admin-site-segment-panel"]')).toHaveAttribute(
    'data-segment',
    'home',
  )

  // `fill()` 直接写值、不发按键事件 —— 这条旅程要的是「点击就能走完」
  const field = page.locator('[data-field="home.title"] input')
  await expect(field).toHaveValue('旧横幅')
  await field.click()
  await field.fill('鼠标横幅')
  await page.click('[data-testid="admin-site-save"]')

  await expect(page.locator('[data-testid="admin-site-saved"]')).toBeVisible()
  await expect.poll(() => puts.length).toBe(1)
  const body = puts[0] as { home?: { title?: string }; site?: { name?: string } }
  expect(body.home?.title).toBe('鼠标横幅')
  expect(body.site?.name, '没动过的段原样带回去').toBe('鼠标站点')

  await expectNoKeys(page)
})

test('纯鼠标：写作页点两格写字 + 点「存草稿」（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await author(page)

  const writes: { method: string; body: string }[] = []
  await page.route(/\/api\/(posts|groups|tags)\//, (route) => {
    const method = route.request().method()
    const pathname = new URL(route.request().url()).pathname
    if (method !== 'GET') writes.push({ method, body: route.request().postData() ?? '' })
    const body =
      pathname === '/api/groups/' || pathname === '/api/tags/'
        ? []
        : {
            id: 'p-e2e-new',
            slug: 'e2e-new',
            title: '鼠标写的标题',
            content: '鼠标写的正文',
            status: 'draft',
            created_at: '2026-09-20T10:00:00',
            updated_at: '2026-09-20T10:00:00',
            published_at: null,
          }
    return route.fulfill({
      status: method === 'POST' ? 201 : 200,
      contentType: 'application/json',
      body: JSON.stringify(body),
    })
  })

  await page.goto('/write')
  await booted(page)

  // 点进标题、点进正文，再点「存草稿」——键盘那边走 Tab 与 Ctrl/⌘+S，这里全程只有点击
  await page.click('[data-testid="write-title"]')
  await page.fill('[data-testid="write-title"]', '鼠标写的标题')
  await page.click('[data-testid="write-content"]')
  await page.fill('[data-testid="write-content"]', '# 鼠标写的正文')
  await page.click('[data-testid="write-save"]')

  await expect.poll(() => writes.length, { message: '存草稿应当真发一次写请求' }).toBe(1)
  const sent = JSON.parse(writes[0]!.body) as { title?: string; content?: string; status?: string }
  expect(sent.title).toBe('鼠标写的标题')
  expect(sent.content).toContain('鼠标写的正文')
  expect(sent.status).toBe('draft')
  await expect(page.locator('[data-testid="write-status"]')).toContainText('已保存')

  await expectNoKeys(page)
})

test('纯鼠标：404 皮肤点「文章列表」离开这一页（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })

  await page.goto('/nope-404')
  await booted(page)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'error')

  // 404 皮肤的四项里，三项是**真链接**（href 就是目标），另加一项「返回上一页」是动词
  const toPosts = page.getByRole('link', { name: '文章列表' })
  await expect(toPosts).toHaveAttribute('href', '/posts')
  await toPosts.click()

  await expect(page).toHaveURL(/\/posts$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'posts')

  await expectNoKeys(page)
})

test('纯鼠标：审计页点翻页按钮来去（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await superuser(page)
  await stubAuditLogs(page)

  await page.goto('/admin/audit')
  await booted(page)
  await expect(page.locator('[data-testid="audit-position"]')).toHaveText('第 1 / 2 页')

  // 鼠标侧只有翻页这一件事可做（列表是只读的），点「下一页 / 上一页」来去
  await page.click('[data-testid="audit-next"]')
  await expect(page.locator('[data-testid="audit-position"]')).toHaveText('第 2 / 2 页')
  await page.click('[data-testid="audit-prev"]')
  await expect(page.locator('[data-testid="audit-position"]')).toHaveText('第 1 / 2 页')

  await expectNoKeys(page)
})

test('纯鼠标：任务板点分类、点开表单并发布（零键盘）', async ({ page }) => {
  await installRecorder(page)
  const state = await stubTaskBoard(page, { role: 'superuser' })
  await page.goto('/tasks')
  await booted(page)

  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await page.click('[data-testid="tasks-cat-periodic"]')
  await expect(page.locator('[data-testid="schedule-card"]')).toHaveCount(2)
  await page.click('[data-testid="tasks-cat-tasks"]')
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)

  await page.click('[data-testid="tasks-new"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toBeVisible()
  await page.fill('[data-testid="task-form-title"]', '鼠标发布任务')
  await page.fill('[data-testid="task-form-description"]', '只点鼠标也能发布')
  await page.check('[data-testid="task-tag"][data-tag="像素"]')
  await page.click('[data-testid="task-form-submit"]')
  await expect(page.locator('[data-testid="task-form-dialog"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="task-card"]')).toHaveCount(4)
  await expect(page.locator('[data-testid="task-card"] h2').first()).toHaveText('鼠标发布任务')
  expect(state.writes).toHaveLength(1)

  await page.locator('[data-testid="task-card"]').first().click()
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toBeVisible()
  await page.click('[data-testid="task-detail-close"]')
  await expect(page.locator('[data-testid="task-detail-dialog"]')).toHaveCount(0)

  await page.locator('[data-testid="task-card"]').first().locator('[data-testid="task-cancel"]').click()
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toBeVisible()
  await page.click('[data-testid="task-confirm-cancel"]')
  await expect(page.locator('[data-testid="task-confirm-dialog"]')).toHaveCount(0)

  await expectNoKeys(page)
})

test('纯鼠标：个人设置页点进昵称格改写、点「保存」（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  const user = {
    id: 'e2e-id',
    username: 'e2e_boss',
    display_name: '测试超管',
    is_superuser: true,
    email: 'boss@example.com',
    bio: null,
    avatar_url: null,
  }
  await page.addInitScript((u) => {
    localStorage.setItem('synthspark-token', 'e2e-token')
    localStorage.setItem('synthspark-icespark-user', JSON.stringify(u))
  }, user)
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(user) }),
  )
  const writes: { method: string; body: Record<string, unknown> | null }[] = []
  await page.route(/\/api\/(users|upload)\//, (route) => {
    const method = route.request().method()
    const path = new URL(route.request().url()).pathname
    if (method === 'GET' && path === '/api/users/me') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(user) })
    }
    const raw = route.request().postData()
    writes.push({ method, body: raw ? (JSON.parse(raw) as Record<string, unknown>) : null })
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ...user, display_name: '鼠标改的昵称' }),
    })
  })

  await page.goto('/profile')
  await booted(page)

  const name = page.locator('[data-testid="profile-display-name"]')
  await expect(name).toHaveValue('测试超管')
  await name.click()
  await name.fill('鼠标改的昵称')
  await page.click('[data-testid="profile-save"]')

  await expect.poll(() => writes.length, { message: '保存应当真发一次写请求' }).toBeGreaterThan(0)
  expect(writes[0]?.body, '请求体里应当是鼠标写进去的新昵称').toMatchObject({
    display_name: '鼠标改的昵称',
  })

  await expectNoKeys(page)
})

test('纯鼠标：公开用户页点作者的文章卡进详情（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  await stubAuthorPage(page)

  await page.goto('/user/e2e_writer')
  await booted(page)
  await expect(page.locator('[data-testid="user-card"]')).toBeVisible()
  await expect(page.locator('[data-testid="user-post-card"]')).toHaveCount(1)

  await page.click('[data-testid="user-post-card"]')
  await expect(page).toHaveURL(/\/post\/user-post-1$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'article')

  await expectNoKeys(page)
})

test('纯鼠标：关于页点条目链接跳站内页（零键盘）', async ({ page }) => {
  await installRecorder(page)
  await page.addInitScript(() => {
    localStorage.setItem('synthspark-icespark-sound-prompt', '1')
  })
  // 条目可带图标与链接（用户裁决 2026-10-04），这里给三条：普通条目 / 站内链接 / 绝对链接。
  // 站内那条必须是**页内切换**：`<a href="/posts">` 的默认行为是整页刷新，会丢掉过渡与音效，
  // 也让这条旅程名不副实（下面用一个落在 window 上的记号来证明没刷新）。
  await page.route('**/api/site-config', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        about: {
          facts: [
            { key: '站点', value: '没有链接的条目' },
            { key: '文章', value: '去文章页', icon: '◆', link: '/posts' },
            { key: '外链', value: '站外入口', link: 'https://example.com/' },
          ],
        },
      }),
    }),
  )

  await page.goto('/about')
  await booted(page)

  // 没链接的那条是 `div`（不假造链接），带链接的两条是真 `<a href>` —— 语义 DOM 的要求
  await expect(page.locator('[data-testid="about-fact"]')).toHaveCount(3)
  await expect(page.locator('div[data-testid="about-fact"]')).toHaveCount(1)
  await expect(page.locator('a[data-testid="about-fact"]')).toHaveCount(2)

  const internal = page.locator('a[data-testid="about-fact"][href="/posts"]')
  const external = page.locator('a[data-testid="about-fact"][href="https://example.com/"]')
  // 站内链接不新开标签页；绝对链接新开且带 `noopener`
  await expect(internal).not.toHaveAttribute('target', '_blank')
  await expect(external).toHaveAttribute('target', '_blank')
  await expect(external).toHaveAttribute('rel', 'noopener')

  // 图标真的上了屏（1–2 个字符的像素标记）
  await expect(page.locator('[data-testid="about-fact-icon"]')).toHaveText('◆')

  // 落一个"这一趟没有整页刷新"的记号：整页刷新会把它清掉
  await page.evaluate(() => {
    ;(window as unknown as { __sameDocument: boolean }).__sameDocument = true
  })
  await page.click('a[data-testid="about-fact"][href="/posts"]')
  await expect(page).toHaveURL(/\/posts$/)
  await expect(page.locator('.app')).toHaveAttribute('data-scene', 'posts')
  expect(
    await page.evaluate(() => (window as unknown as { __sameDocument?: boolean }).__sameDocument),
    '站内条目链接把整页刷新了：页内切换才是全站口径',
  ).toBe(true)

  await expectNoKeys(page)
})
