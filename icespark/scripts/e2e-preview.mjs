#!/usr/bin/env node
/**
 * `npm run test:e2e:preview`：构建产物 → 在 `vite preview`（4175 严格端口）上跑 `production.spec.ts`。
 *
 * 为什么单独一个脚本（FE-09）：
 *  - Playwright 1.61.1 的 `webServer` 只能挂在顶层配置，不支持按 project 绑定；
 *    直接 `playwright test --project=preview` 会把 5174 的 dev server 也一并拉起。
 *  - 这里先做 4175 端口前置检查，再跑一次 `npm run build`，然后以「已构建」标记启动
 *    Playwright 的 preview 项目（`playwright.config.ts` 只起 `vite preview`，不再重复构建）。
 *  - 跑完由 Playwright 负责收掉 preview 进程；失败时提示排查 4175 占用的命令。
 */
import { spawnSync } from 'node:child_process'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { isPortInUse, portInUseMessage } from './lib/e2e-port.mjs'

const APP_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const PORT = 4175

function run(command, args, extraEnv = {}) {
  return spawnSync(command, args, {
    cwd: APP_ROOT,
    stdio: 'inherit',
    env: { ...process.env, ...extraEnv },
  })
}

if (await isPortInUse(PORT)) {
  console.error(portInUseMessage(PORT, 'icespark e2e preview（4175）'))
  process.exit(1)
}

console.log('[e2e:preview] 1/2 构建产物（npm run build）…')
const build = run('npm', ['run', 'build'])
if (build.status !== 0) {
  console.error(`FAIL  构建失败（exit ${build.status ?? 1}）`)
  process.exit(build.status ?? 1)
}

console.log('[e2e:preview] 2/2 运行 preview 项目（production.spec.ts，4175 严格端口）…')
const tests = run('npx', ['playwright', 'test', '--project=preview'], {
  ICESPARK_E2E_TARGET: 'preview',
  ICESPARK_E2E_PREBUILT: '1',
})
if (tests.status !== 0) {
  console.error(
    `FAIL  preview e2e 未通过（exit ${tests.status ?? 1}）；若提示 4175 被占：ss -ltnp | grep ':${PORT}'`,
  )
}
process.exit(tests.status ?? 1)
