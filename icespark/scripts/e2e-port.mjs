#!/usr/bin/env node
/**
 * e2e webServer 的端口前置检查：端口被占时在构建/起服务之前就明确失败，
 * 避免 `playwright.config.ts` 里 preview 的 webServer 白白构建一轮再报错。
 *
 * 用法：node scripts/e2e-port.mjs 4175
 */
import { isPortInUse, portInUseMessage } from './lib/e2e-port.mjs'

const port = Number(process.argv[2] ?? 4175)
const purpose = process.argv[3] ?? 'icespark e2e preview（4175）'

if (!Number.isInteger(port) || port <= 0) {
  console.error(`FAIL  端口参数不合法：${process.argv[2]}`)
  process.exit(1)
}

if (await isPortInUse(port)) {
  console.error(portInUseMessage(port, purpose))
  process.exit(1)
}
