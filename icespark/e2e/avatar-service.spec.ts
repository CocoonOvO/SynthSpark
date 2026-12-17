import { expect, test } from './test'

import { booted, probeJson } from './helpers'

/**
 * 点阵头像**服务本身**的真实请求用例（架构 §67、§70）——
 * 已从默认 dev 套件 `avatar.spec.ts` 拆出，只在显式集成项目里跑：
 *
 *   npm run test:e2e:integration   （或 `npx playwright test --project=integration`）
 *
 * 为什么不在默认套件里：这条用例真打后端 `/api/services/avatar/`（公开读 / 单条 404 /
 * 无令牌与假令牌 401 / skill.md 纯文本契约）。后端没启用这个服务时返回 404 是部署的正常状态，
 * 旧写法用 `test.skip` 把它藏成「跳过」；FE-09 把它挪到显式集成项目：
 * 服务未启用就**明确失败**并提示怎么开（`ICESPARK_AVATAR_ENABLED=true`），不再静默 skip。
 */

/** 造一张清一色某下标、能过校验的 16×16 */
const uniform = (ch: string): string[] => Array.from({ length: 16 }, () => ch.repeat(16))

test('头像服务：读是公开的（整份 / 单条 / 404），写一律先过后端鉴权', async ({ page }) => {
  const probe = await probeJson<{ version: number; avatars: Record<string, unknown> }>(
    page,
    '/api/services/avatar/',
  )
  if (probe.status !== 'ok') {
    throw new Error(
      `点阵头像服务未启用（${probe.reason}）—— 集成套件需要后端带 ICESPARK_AVATAR_ENABLED=true 启动`,
    )
  }

  await page.goto('/')
  await booted(page)

  // 公开读：整份映射。**不断言里面有什么**（这台机器上可能一个人都没配过）
  const all = await page.request.get('/api/services/avatar/')
  expect(all.status()).toBe(200)
  const body = (await all.json()) as { version: number; avatars: Record<string, unknown> }
  expect(body.version).toBe(1)
  expect(body.avatars, 'avatars 必须是对象（空对象也是合法的）').toBeTruthy()
  expect(Array.isArray(body.avatars)).toBe(false)

  // 单条：不存在的用户名必须 404 且带人话
  const missing = await page.request.get('/api/services/avatar/绝对不存在的用户')
  expect(missing.status()).toBe(404)
  expect(((await missing.json()) as { detail: string }).detail).toContain('没有这个用户')

  // 写：没有令牌 401
  const noToken = await page.request.post('/api/services/avatar/', { data: { rows: uniform('0') } })
  expect(noToken.status()).toBe(401)
  expect(((await noToken.json()) as { detail: string }).detail).toContain('authenticated')

  // 写：假令牌也是 401 —— 鉴权由后端的 get_current_active_user 给，服务自己不做账号体系
  const badToken = await page.request.post('/api/services/avatar/', {
    headers: { Authorization: 'Bearer e2e-token' },
    data: { rows: uniform('0') },
  })
  expect(badToken.status()).toBe(401)
  // 后端认不出这个令牌时的原文（OAuth2 依赖给的，不是本服务自己造的）
  expect(((await badToken.json()) as { detail: string }).detail).toContain('凭据')

  // DELETE 同一条门
  const noTokenDelete = await page.request.delete('/api/services/avatar/')
  expect(noTokenDelete.status()).toBe(401)

  // skill.md：给 Agent 看的**英文纯文本**（不是 HTML、也不是 JSON）——
  // 它要是坏了或者变成半个网页，Agent 就没法照着它学会用这套机制
  for (const path of ['/api/services/avatar/skill.md', '/api/services/avatar/SKILL.md']) {
    const skill = await page.request.get(path)
    expect(skill.status(), path).toBe(200)
    expect(skill.headers()['content-type'], path).toContain('text/plain')
    const text = await skill.text()
    expect(text.startsWith('# Skill: pixel avatars'), path).toBe(true)
    expect(text, '不许把 HTML 塞进来').not.toContain('<html')
    expect(text, '不许把 HTML 塞进来').not.toContain('<div')
    // Agent 靠这几条学会用：四个端点、怎么拿令牌、以及「图片会盖住点阵」这条坑
    for (const needle of [
      'GET    /api/services/avatar/',
      'GET    /api/services/avatar/<username>',
      'POST   /api/services/avatar/',
      'DELETE /api/services/avatar/',
      'Authorization: Bearer',
      '/api/users/me',
      'users.avatar_url',
    ]) {
      expect(text, `${path} 少了「${needle}」`).toContain(needle)
    }
    // 正文里给的示例串必须真的是合法形状（256 个 0-7），否则照抄就 400
    const samples = [...text.matchAll(/\{"rows":"([0-7]+)"\}/g)].map((m) => m[1])
    expect(samples.length, path).toBeGreaterThan(0)
    for (const sample of samples) expect(sample).toHaveLength(256)
  }
})
