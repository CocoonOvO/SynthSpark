import { test as base, expect } from '@playwright/test'

import { stubFixtureApi } from './fixtures'

/**
 * 默认 dev/mock 套件的统一入口（FE-09）：在 `@playwright/test` 之上挂一个 **auto fixture**，
 * 给每个用例预先铺一层固定夹具（站点配置 / 统计 / 点阵头像 / 文章 / 评论 / 点赞 / 分组 / 标签 /
 * 外链 / 用户 / 管理端配置）。
 *
 * 为什么放在夹具层而不是逐个 spec 手写：
 *  - 默认 dev 套件必须**不依赖活后端 8002**；每个 spec 总要调 `booted()` 与外壳，外壳启动就会读
 *    `/api/site-config`、`/api/stats/summary`、`/api/services/avatar/`。逐文件补桩容易漏，
 *    漏掉的请求会去敲真实后端（无后端时在 Vite 代理里刷 500，有后端时结果又随库数据漂移）。
 *  - Playwright 的同 URL route 规则是「**后注册的先匹配**」：夹具层先注册，用例自己的
 *    `page.route()` / `beforeEach` 后注册，所以各 spec 想验证的 4xx/5xx/空态/竞态
 *    会自然覆盖这层默认桩，不会改变既有断言语义。
 *  - 真实后端集成项目（`integration`）不铺这层夹具：那是显式要打真后端的。
 */
export const test = base.extend<{ fixtureApi: void }>({
  fixtureApi: [
    async ({ page }, use, testInfo) => {
      if (testInfo.project.name !== 'integration') {
        await stubFixtureApi(page)
      }
      await use()
    },
    { auto: true },
  ],
})

export { expect }
export type { Page, Route } from '@playwright/test'
