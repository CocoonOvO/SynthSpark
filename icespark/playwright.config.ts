import { defineConfig, devices, type Project } from '@playwright/test'

/**
 * FE-09 把 e2e 拆成三种显式跑法（Playwright 1.61.1 **不支持 project 级 webServer**：
 * 类型里 `webServer` 只存在于顶层 `TestConfig`，`TestProject` 没有这个字段 ——
 * 所以这里按「本次要跑哪个 project」决定顶层 `webServer` 起哪几个服务）：
 *
 *  - `npm run test:e2e:dev`（= `playwright test --project=chromium`）：只起 dev（5174），
 *    不构建、不碰 4175；默认 dev 套件全部打桩/固定夹具，不依赖后端 8002；
 *  - `npm run test:e2e:preview`（scripts/e2e-preview.mjs）：先查 4175 端口 → 构建 →
 *    只起 `vite preview`（4175）跑 `production.spec.ts`；
 *  - `npm run test:e2e:integration`（scripts/e2e-integration.mjs）：真实后端 8002 +
 *    真实账号 + 点阵头像服务，跑 `real-login.spec.ts` 与 `avatar-service.spec.ts`；
 *  - 裸 `npx playwright test`：保持旧口径 —— chromium + preview（dev 5174 + 构建并起 4175），
 *    不包含需要真实后端的 integration 项目。
 */

/** 从 CLI 参数里取 `--project=...` / `--project ...`（可能重复出现） */
function selectedProjects(argv: string[]): string[] {
  const names: string[] = []
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i] ?? ''
    if (arg.startsWith('--project=')) names.push(arg.slice('--project='.length))
    else if (arg === '--project' && argv[i + 1]) {
      names.push(argv[i + 1]!)
      i += 1
    }
  }
  return names
}

const explicitProjects = selectedProjects(process.argv.slice(2))
const integrationRequested =
  explicitProjects.includes('integration') || process.env.ICESPARK_E2E_TARGET === 'integration'

const target =
  process.env.ICESPARK_E2E_TARGET ??
  (explicitProjects.length === 0
    ? 'all'
    : explicitProjects.every((name) => name === 'chromium')
      ? 'dev'
      : explicitProjects.every((name) => name === 'preview')
        ? 'preview'
        : explicitProjects.every((name) => name === 'integration')
          ? 'integration'
          : 'all')

const prebuilt = process.env.ICESPARK_E2E_PREBUILT === '1'
/** 真实后端/真实写链路：默认 dev 套件不收集，只有显式 integration 跑法才挂进来 */
const INTEGRATION_SPECS = /(?:real-login|avatar-service)\.spec\.ts/

const devServer = {
  command: 'npm run dev',
  url: 'http://localhost:5174',
  reuseExistingServer: !process.env.CI,
  timeout: 120_000,
}

const previewServe = 'node scripts/e2e-port.mjs 4175 && npx vite preview --port 4175 --strictPort'
const previewServer = {
  /**
   * 产物服务：先做 4175 端口前置检查（被占时直接给出 `ss` 排查命令，不白构建），
   * 再按需构建；`reuseExistingServer: false` —— 复用旧预览会拿旧产物给出假 PASS。
   * `test:e2e:preview` 已经构建过，用 `ICESPARK_E2E_PREBUILT=1` 跳过这里的重复构建。
   */
  command: prebuilt
    ? previewServe
    : `node scripts/e2e-port.mjs 4175 && npm run build && npx vite preview --port 4175 --strictPort`,
  url: 'http://localhost:4175',
  reuseExistingServer: false,
  timeout: 240_000,
}

const webServer =
  target === 'dev' || target === 'integration'
    ? [devServer]
    : target === 'preview'
      ? [previewServer]
      : [devServer, previewServer]

const projects: Project[] = [
  {
    // dev 服务器上的全套用例（除 production 与真实后端集成 spec）：开发期跑得最快、迭代最舒服
    name: 'chromium',
    testIgnore: [/production\.spec\.ts/, /seo-ssr-cli\.spec\.ts/, INTEGRATION_SPECS],
    use: { ...devices['Desktop Chrome'] },
  },
  {
    /**
     * **打包产物**项目：只有 `production.spec.ts` 一个 spec，跑在 `vite preview`（4175）上。
     *
     * 为什么必须单独有一道门：dev 服务器与打包产物是两套东西 ——
     * 路由的 SPA 回退、hash 文件名、按路由切分的懒加载 chunk、字体与静态资源的路径，
     * 全都只在产物里才成立。P1 收尾做过一次**人工**产物验证（架构 §14.6），
     * 之后两年（轮）没人再做过：dev 全绿不等于能上线。
     */
    name: 'preview',
    testMatch: /(?:production|seo-ssr|seo-ssr-cli)\.spec\.ts/,
    use: { ...devices['Desktop Chrome'], baseURL: 'http://localhost:4175' },
  },
]

if (integrationRequested) {
  projects.push({
    // 真实后端 / 真实写链路（显式集成）：不靠 test.skip 掩盖，缺少前置条件由脚本/用例明确失败
    name: 'integration',
    testMatch: INTEGRATION_SPECS,
    use: { ...devices['Desktop Chrome'] },
  })
}

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: 'list',
  use: {
    // dev 端口 5174（项目统一端口）：5173 留给旧前端/样机
    baseURL: 'http://localhost:5174',
    trace: 'on-first-retry',
  },
  projects,
  webServer,
})
