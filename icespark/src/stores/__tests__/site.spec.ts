import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { DEFAULT_SITE_CONFIG } from '@/config/defaults'
import type { SiteConfig } from '@/config/types'
import { useSiteStore } from '@/stores/site'

const mocks = vi.hoisted(() => ({ loadSiteConfig: vi.fn() }))

vi.mock('@/config/site', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/config/site')>()
  return { ...actual, loadSiteConfig: mocks.loadSiteConfig }
})

function result(name: string, live = true) {
  const config: SiteConfig = {
    ...DEFAULT_SITE_CONFIG,
    site: { ...DEFAULT_SITE_CONFIG.site, name },
  }
  return { config, sources: live ? ['后台配置'] : ['内置默认'], live }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('site store load', () => {
  it('并发调用共用一次在飞请求；完成后再调用直接返回缓存', async () => {
    const gate = deferred<ReturnType<typeof result>>()
    mocks.loadSiteConfig.mockImplementation(() => gate.promise)
    const store = useSiteStore()

    const first = store.load()
    const second = store.load()
    await Promise.resolve()
    expect(mocks.loadSiteConfig).toHaveBeenCalledTimes(1)

    gate.resolve(result('并发站点'))
    await Promise.all([first, second])
    expect(store.config.site.name).toBe('并发站点')
    expect(store.loaded).toBe(true)
    expect(store.live).toBe(true)

    await store.load()
    expect(mocks.loadSiteConfig).toHaveBeenCalledTimes(1)
  })

  it('force 绕过已加载缓存重新拉取并更新配置', async () => {
    mocks.loadSiteConfig
      .mockResolvedValueOnce(result('第一版'))
      .mockResolvedValueOnce(result('第二版'))
    const store = useSiteStore()

    await store.load()
    expect(store.config.site.name).toBe('第一版')

    await store.load(true)
    expect(mocks.loadSiteConfig).toHaveBeenCalledTimes(2)
    expect(store.config.site.name).toBe('第二版')
  })

  it('force 刷新失败（后台层未命中）时保留上一次已生效的配置', async () => {
    mocks.loadSiteConfig
      .mockResolvedValueOnce(result('后台配置', true))
      .mockResolvedValueOnce(result('退回了默认', false))
    const store = useSiteStore()

    await store.load()
    await store.load(true)

    expect(store.config.site.name).toBe('后台配置')
    expect(store.live).toBe(true)
    expect(store.loaded).toBe(true)
  })

  it('首次加载后台层未命中时仍应用文件/默认层并标记 loaded', async () => {
    mocks.loadSiteConfig.mockResolvedValueOnce(result('本地文件', false))
    const store = useSiteStore()

    await store.load()

    expect(store.config.site.name).toBe('本地文件')
    expect(store.live).toBe(false)
    expect(store.sources).toEqual(['内置默认'])
    expect(store.loaded).toBe(true)
  })
})
