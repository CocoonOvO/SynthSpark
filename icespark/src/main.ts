import { createApp, createSSRApp, nextTick } from 'vue'
import { createPinia } from 'pinia'

import App from '@/App.vue'
import { appRouter } from '@/router'
import { bindNavRouter } from '@/scene/nav'
import { ROOT_SELECTOR, mountScenePresenter } from '@/scene/presenter'
import { useAuthStore } from '@/stores/auth'
import { useSiteStore } from '@/stores/site'
import { ACTIVE_PALETTE } from '@/styles/tokens'
import {
  STATE_SCRIPT_ID,
  activateHydration,
  applyHydrationToStores,
  cleanupHydratedDom,
  detectHydration,
  prepareFallbackDom,
  resetHydration,
  type HydrationPayload,
} from '@/hydration/state'

import '@/styles/tokens.generated.css'
import '@/styles/pixel.css'
import '@/styles/crt.css'
import '@/styles/scrollbar.css'

document.documentElement.dataset.theme = ACTIVE_PALETTE

function bootSpa(): void {
  const app = createApp(App)
  const router = appRouter()
  const pinia = createPinia()

  app.use(pinia)
  app.use(router)
  bindNavRouter(router)

  mountScenePresenter(router)

  app.mount(ROOT_SELECTOR)

  void useSiteStore(pinia).load()
}

function forcedHydrationFailure(): boolean {
  return (
    typeof window !== 'undefined' &&
    (window as unknown as { __ICESPARK_TEST_HYDRATE_THROW__?: unknown })
      .__ICESPARK_TEST_HYDRATE_THROW__ === true
  )
}

async function bootHydration(payload: HydrationPayload): Promise<void> {
  const root = document.documentElement
  const startedAt = performance.now()
  root.dataset.hydrationMode = 'hydrate'
  activateHydration(payload)
  performance.mark('hydration:start')
  let app: ReturnType<typeof createSSRApp> | null = null
  let presenter: { dispose: () => void } | null = null
  try {
    if (forcedHydrationFailure()) throw new Error('forced hydration exception (test hook)')
    app = createSSRApp(App)
    const router = appRouter()
    const pinia = createPinia()

    app.use(pinia)
    applyHydrationToStores(pinia, payload)
    app.use(router)
    bindNavRouter(router)
    presenter = mountScenePresenter(router)

    await router.isReady()
    app.mount(ROOT_SELECTOR)
    await nextTick()
    performance.mark('hydration:end')
    root.dataset.hydrationDone = '1'
    root.dataset.hydrationCostMs = (performance.now() - startedAt).toFixed(1)
    cleanupHydratedDom()

    const auth = useAuthStore(pinia)
    auth.restoreFromStorage()
    auth.bootstrapAuth(String(router.currentRoute.value.meta.scene ?? ''))
  } catch (error) {
    presenter?.dispose()
    try {
      app?.unmount()
    } catch {
      /* 卸载失败也继续清理 */
    }
    resetHydration()
    prepareFallbackDom('hydrate-exception')
    void error
    bootSpa()
  }
}

const detection = detectHydration()

if (detection.mode === 'hydrate') {
  void bootHydration(detection.payload)
} else if (detection.mode === 'fallback') {
  prepareFallbackDom(detection.reason)
  bootSpa()
} else {
  document.documentElement.dataset.hydrationMode = 'spa'
  document.getElementById(STATE_SCRIPT_ID)?.remove()
  bootSpa()
}
