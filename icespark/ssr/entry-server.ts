import { createPinia } from 'pinia'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

import App from '../src/App.vue'
import { ACTIVE_PALETTE } from '../src/styles/tokens'
import { createAppRouter, setAppRouter } from '../src/router'
import { resetPageMetaOverrides, type PageMeta } from '../src/frame/documentMeta'
import { resetPadListeners } from '../src/input/pad'
import { resetInputState } from '../src/input/scopes'
import { prepareSsrJobs, SsrJobError } from '../src/hydration/job'
import {
  applyHydrationToStores,
  metaFromPayload,
  setServerPayload,
  type HydrationPayload,
} from '../src/hydration/state'
import { PUBLIC_ROUTE_NAMES, type HydrationPage } from '../src/hydration/route'
import { bindNavRouter } from '../src/scene/nav'
import { mountScenePresenter, resetPresenterState } from '../src/scene/presenter'
import { setSuperuserTabs } from '../src/scene/tabs'
import { resetTransitionState } from '../src/scene/transition'

export interface SsrRenderOptions {
  buildId: string
  fileLayer?: unknown
  defaultClock?: string
}

export interface SsrRenderResult {
  route: string
  page: HydrationPage
  routeName: string
  appHtml: string
  payload: HydrationPayload
  meta: PageMeta
  theme: string
}

function resetSsrState(): void {
  resetPresenterState()
  resetTransitionState()
  resetInputState()
  resetPageMetaOverrides()
  resetPadListeners()
  setSuperuserTabs(false)
}

async function renderPayload(payload: HydrationPayload): Promise<SsrRenderResult> {
  resetSsrState()
  const router = createAppRouter({ memory: true })
  setAppRouter(router)
  bindNavRouter(router)
  const presenter = mountScenePresenter(router)
  try {
    await router.push(payload.route)
    await router.isReady()
    const routeName = String(router.currentRoute.value.name ?? '')
    const expected = PUBLIC_ROUTE_NAMES[payload.page]
    if (routeName !== expected) {
      throw new SsrJobError(
        'ROUTE_MISMATCH',
        `路由 ${payload.route} 命中 ${routeName || '(空)'}，期望 ${expected}`,
        { route: payload.route },
      )
    }
    const app = createSSRApp(App)
    const pinia = createPinia()
    app.use(pinia)
    applyHydrationToStores(pinia, payload)
    setServerPayload(payload)
    app.use(router)
    const appHtml = await renderToString(app)
    return {
      route: payload.route,
      page: payload.page,
      routeName,
      appHtml,
      payload,
      meta: metaFromPayload(payload),
      theme: ACTIVE_PALETTE,
    }
  } finally {
    presenter.dispose()
    setServerPayload(null)
    setAppRouter(null)
    resetSsrState()
  }
}

export async function renderRequest(
  raw: unknown,
  options: SsrRenderOptions,
): Promise<SsrRenderResult[]> {
  const payloads = prepareSsrJobs(raw, {
    buildId: options.buildId,
    fileLayer: options.fileLayer,
    defaultClock: options.defaultClock,
  })
  const results: SsrRenderResult[] = []
  for (const payload of payloads) results.push(await renderPayload(payload))
  return results
}

export { SsrJobError }
