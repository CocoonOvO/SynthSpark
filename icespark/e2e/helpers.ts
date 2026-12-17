import { expect, type Page } from '@playwright/test'

/**
 * 等开机自检播完（`data-scene` 从 `boot` 变成当前路由的场景）。
 *
 * 为什么需要它：生产版保留了样机的开机动画 —— 自检期间底栏点亮 BOOT、屏幕上是
 * `BootScreen`，而它按样机口径**消费掉任意按键**（按任意键跳过自检）。
 * 于是「加载后立刻按键」的用例会先被自检吃掉一次，交互就会少一拍。
 *
 * 用 `expect(...).not.toHaveAttribute(...)` 而不是 `waitForTimeout`：
 * 前者是可重试断言（自检通常 1.5s 播完），不写死延时，也不受机器快慢影响。
 */
export async function booted(page: Page): Promise<void> {
  await expect(page.locator('.app')).not.toHaveAttribute('data-scene', 'boot')
  /**
   * 顺手等**转场锁释放**（`scene/transition.ts` 的 `lockInput()` → `.app[data-locked]`）。
   *
   * 为什么必须等：锁窗口比场景切换多活 50~70ms（实测，见架构 §46），这期间内核**按设计**
   * 把非 `start` 的按键全部丢掉（`dispatchPadAction` 里 `inputLocked && action !== 'start'`）。
   * 于是「`booted()` 之后立刻按键」的用例会**偶发**丢键 —— 症状是断言超时（例如
   * `toHaveURL(/page=2/)` 永远等不到），单跑绿、整套并行时红，很难查。
   * 把这一步并进公共前置，比在每条用例里各加一个 `waitForTimeout` 可靠得多。
   */
  await expect(page.locator('.app')).toHaveAttribute('data-locked', 'false')
}

/** 探针失败：请求异常 / 超时 / 5xx / 响应体坏掉 —— 属于环境异常，调用方必须失败而不是 skip */
export class ProbeFailure extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ProbeFailure'
  }
}

/**
 * 探针结果（FE-09 收口口径）：
 *  - `ok`：拿到并解析出了数据；
 *  - `empty`：**明确无数据 / 服务关闭**（HTTP 4xx，如 404 没有这个资源）——
 *    调用方可以按明确预期 skip 或转成带操作提示的失败；报告里必须带上 `reason`；
 *  - 其余情况（5xx / 超时 / 网络错误 / 非法 JSON）**直接抛 `ProbeFailure`**，不能当成
 *    「没有数据」静默 skip —— 那会把后端抖动伪装成覆盖率下降。
 *
 * 默认 dev/mock 套件已全面改用 `e2e/fixtures.ts` 的固定夹具，不再依赖探针；
 * 这个函数留给显式集成套件做前置探测（`e2e/avatar-service.spec.ts`）。
 */
export type ProbeOutcome<T> =
  | { status: 'ok'; data: T; reason: 'OK' }
  | { status: 'empty'; data: null; reason: string }

export async function probeJson<T>(
  page: Page,
  url: string,
  attempts = 3,
): Promise<ProbeOutcome<T>> {
  let last = '还没试'
  for (let i = 0; i < attempts; i += 1) {
    if (i > 0) await page.waitForTimeout(250 * i)
    let response
    try {
      response = await page.request.get(url, { timeout: 8000 })
    } catch (error) {
      last = error instanceof Error ? error.message : String(error)
      continue
    }

    if (response.status() >= 400 && response.status() < 500) {
      // 4xx = 明确「没有这个资源 / 服务未启用」：可预期，不重试，返回 empty 让调用方决定
      return { status: 'empty', data: null, reason: `HTTP ${response.status()}（明确无数据或服务未启用）` }
    }
    if (!response.ok()) {
      last = `HTTP ${response.status()}`
      continue
    }
    try {
      return { status: 'ok', data: (await response.json()) as T, reason: 'OK' }
    } catch (error) {
      last = `响应体不是合法 JSON：${error instanceof Error ? error.message : String(error)}`
    }
  }
  throw new ProbeFailure(
    `探针请求失败（${url}）：${attempts} 次都没问到（最后一次：${last}）—— 这属于环境异常，不能当成「没有数据」跳过`,
  )
}

/**
 * 按一个键，但**先等转场锁释放**（§46 的锁 → §47 的真凶）。
 *
 * 为什么需要它：转场锁比导航本身多活 50~70ms，这期间内核**按设计**把非 `start` 的按键
 * 全部丢掉（`dispatchPadAction` 里 `inputLocked && action !== 'start'`）。浏览器里用户
 * 这么按是被允许的（就是会被丢掉），但**用例里这么按就是随机红** ——
 * 症状是 `expect(page).toHaveURL(...)` 永远等不到，单跑绿、整套并行红。
 * 实测到的两次：`booted()` 之后立刻 `PageDown`（已并入 `booted`）、
 * 跳页回车之后立刻 `PageUp`（本函数的用例）。
 *
 * 用法：**「这次按键必须生效」**的地方用它；要验「锁定期内按键会被丢掉」就别用
 * （`transition-lock.spec.ts` 正是那种用例，它故意直接用 `page.keyboard.press`）。
 */
export async function press(page: Page, key: string): Promise<void> {
  await expect(page.locator('.app')).toHaveAttribute('data-locked', 'false')
  /**
   * 还要等**焦点回到外壳内**（§61 的第二个真凶）。
   *
   * 内核的键盘监听挂在 `.app` 上，而键盘事件只沿**当前焦点的祖先链**冒泡 ——
   * 焦点掉到 `body` 时按键谁也收不到。触发时机很具体：某个持有焦点的节点被卸载
   * （跳页框提交后关闭、点「清除」把焦点所在的芯片换掉…），浏览器那一刻把焦点交给
   * `body`，而输入层的 `focusout` 兜底要**下一个 tick** 才把焦点收回外壳。
   * 测试在这两个 tick 之间按键，就会「按了毫无反应」——实测就是这么红的：
   * `list-paging` 的「跳页回车之后键盘还活着」「点清除之后键盘还活着」两条，
   * 加锁等待也压不住，因为它的根因不是锁而是焦点。
   */
  await expect
    .poll(
      () => page.evaluate(() => document.activeElement?.closest('.app') !== null),
      { message: '按键前焦点必须落在外壳内（否则内核根本收不到这个键）' },
    )
    .toBe(true)
  await page.keyboard.press(key)
}

/**
 * 可选服务未启用时的那条 404，不算页面故障。
 *
 * 点阵头像是**默认关闭**的后端内置服务（`/api/services/avatar/`，架构 §70）。
 * 前端每次进站都会拉一次整份映射 —— 后端没开这个服务时必然 404，而这是**部署的正常状态**
 * （前端会静默退到「图片头像 → 名字哈希」，个人页给一句人话）。
 *
 * 但它会污染「零报错 / 零失败请求」这类门：
 *   · 浏览器把它记成 `console.error("Failed to load resource: … 404")`，
 *   · `page.on('response')` 也会看到一条 404。
 * 所以这里统一给一个判据，各处门引它一次，而不是每个 spec 各写一遍正则
 * （那种复制品迟早会漂移，也会让"新加一个可选服务"变成改十处）。
 *
 * 判据用**请求 URL**（`message.location().url` 指向那条 404），不解析文案 ——
 * 浏览器给的中文/英文文案不保证稳定。
 */
export const OPTIONAL_SERVICE_URL = /\/api\/services\/avatar\/?(?:[?#]|$)/

/** 这个 URL（或带这个 URL 的 console 位置）是不是可选服务的探针请求 */
export function isOptionalServiceNoise(url: string | undefined): boolean {
  return typeof url === 'string' && OPTIONAL_SERVICE_URL.test(url)
}
