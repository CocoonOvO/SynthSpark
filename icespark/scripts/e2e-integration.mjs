#!/usr/bin/env node
/**
 * `npm run test:e2e:integration`：真实后端集成套件（显式运行，不再混在默认 dev 套件里靠 skip 掩盖）。
 *
 * 覆盖：
 *  - `e2e/real-login.spec.ts`：真实账号登录 / 刷新校验 / 登出 / 真实令牌写点阵头像；
 *  - `e2e/avatar-service.spec.ts`：点阵头像服务本身的公开读、鉴权与 skill.md。
 *
 * 前置条件（缺一就明确失败并给出操作提示，不静默跳过）：
 *  1. 真实后端 8002 可达（`curl -sf http://localhost:8002/api/site-config`）；
 *  2. 真实测试账号：`ICESPARK_E2E_USER` / `ICESPARK_E2E_PW`，或本机 `e2e/.credentials.local.json`；
 *  3. 点阵头像服务已启用：后端带 `ICESPARK_AVATAR_ENABLED=true` 启动。
 */
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const APP_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const BACKEND = process.env.ICESPARK_E2E_BACKEND ?? 'http://localhost:8002'

function fail(lines) {
  console.error(['FAIL  集成 e2e 前置条件未满足：', ...lines.map((line) => `      ${line}`)].join('\n'))
  process.exit(1)
}

function hasCredentials() {
  if (process.env.ICESPARK_E2E_USER && process.env.ICESPARK_E2E_PW) return true
  try {
    const raw = readFileSync(resolve(APP_ROOT, 'e2e/.credentials.local.json'), 'utf8')
    const parsed = JSON.parse(raw)
    return Boolean(parsed.user && parsed.pw)
  } catch {
    return false
  }
}

if (!hasCredentials()) {
  fail([
    '缺少真实测试账号：请设置 ICESPARK_E2E_USER / ICESPARK_E2E_PW，或创建 e2e/.credentials.local.json（已 gitignore）。',
    '（账号来自测试库，见 AGENTS.md §6.1；本脚本不会替你猜口令。）',
  ])
}

try {
  const response = await fetch(`${BACKEND}/api/site-config`, { signal: AbortSignal.timeout(4000) })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
} catch (error) {
  fail([
    `真实后端不可达（${BACKEND}/api/site-config：${error instanceof Error ? error.message : String(error)}）。`,
    '先启动后端 8002（见 AGENTS.md §3 的命令），再重跑 npm run test:e2e:integration。',
  ])
}

try {
  const avatar = await fetch(`${BACKEND}/api/services/avatar/`, { signal: AbortSignal.timeout(4000) })
  if (avatar.status === 404) throw new Error('HTTP 404')
  if (!avatar.ok) throw new Error(`HTTP ${avatar.status}`)
} catch (error) {
  fail([
    `点阵头像服务不可用（${BACKEND}/api/services/avatar/：${error instanceof Error ? error.message : String(error)}）。`,
    '集成套件含真实令牌写点阵头像链路：请用 ICESPARK_AVATAR_ENABLED=true 重启后端后再跑。',
  ])
}

console.log('[e2e:integration] 运行真实后端集成项目（real-login + avatar-service）…')
const tests = spawnSync('npx', ['playwright', 'test', '--project=integration'], {
  cwd: APP_ROOT,
  stdio: 'inherit',
  env: { ...process.env, ICESPARK_E2E_TARGET: 'integration' },
})
if (tests.status !== 0) {
  console.error(`FAIL  集成 e2e 未通过（exit ${tests.status ?? 1}）`)
}
process.exit(tests.status ?? 1)
