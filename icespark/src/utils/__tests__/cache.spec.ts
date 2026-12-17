import { describe, expect, it, vi } from 'vitest'

import { createCachedResource } from '@/utils/cache'

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('createCachedResource', () => {
  it('首次加载后命中缓存，不再请求', async () => {
    const fetcher = vi.fn(async () => ['a'])
    const resource = createCachedResource(fetcher)

    expect(resource.peek()).toBeUndefined()
    await expect(resource.load()).resolves.toEqual(['a'])
    await expect(resource.load()).resolves.toEqual(['a'])
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(resource.peek()).toEqual(['a'])
  })

  it('并发加载共用同一个在飞请求', async () => {
    const gate = deferred<string[]>()
    const fetcher = vi.fn(() => gate.promise)
    const resource = createCachedResource(fetcher)

    const first = resource.load()
    const second = resource.load()
    const forced = resource.load(true)
    expect(fetcher).toHaveBeenCalledTimes(1)

    gate.resolve(['x'])
    await Promise.all([first, second, forced])
    expect(resource.peek()).toEqual(['x'])
  })

  it('force 绕过缓存重新拉取', async () => {
    const fetcher = vi.fn(async () => [`v${fetcher.mock.calls.length}`])
    const resource = createCachedResource(fetcher)

    await resource.load()
    await resource.load(true)
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(resource.peek()).toEqual(['v2'])
  })

  it('失败不写入缓存，下一次调用会重试', async () => {
    const fetcher = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce('ok')
    const resource = createCachedResource(fetcher)

    await expect(resource.load()).rejects.toThrow('boom')
    expect(resource.peek()).toBeUndefined()

    await expect(resource.load()).resolves.toBe('ok')
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('已有缓存时 force 刷新失败：抛错但保留旧值，下次 force 可重试', async () => {
    const fetcher = vi
      .fn<() => Promise<string>>()
      .mockResolvedValueOnce('old')
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce('new')
    const resource = createCachedResource(fetcher)

    await resource.load()
    await expect(resource.load(true)).rejects.toThrow('boom')
    expect(resource.peek()).toBe('old')
    await expect(resource.load(true)).resolves.toBe('new')
    expect(resource.peek()).toBe('new')
  })

  it('set 直接写入缓存；invalidate 后重新拉取', async () => {
    const fetcher = vi.fn(async () => ['from-fetch'])
    const resource = createCachedResource(fetcher)

    resource.set(['local'])
    await expect(resource.load()).resolves.toEqual(['local'])
    expect(fetcher).not.toHaveBeenCalled()

    resource.invalidate()
    expect(resource.peek()).toBeUndefined()
    await expect(resource.load()).resolves.toEqual(['from-fetch'])
    expect(fetcher).toHaveBeenCalledTimes(1)
  })
})
