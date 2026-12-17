export interface CachedResource<T> {
  load(force?: boolean): Promise<T>
  peek(): T | undefined
  set(value: T): void
  invalidate(): void
}

export function createCachedResource<T>(fetcher: () => Promise<T>): CachedResource<T> {
  let value: T | undefined
  let loaded = false
  let inFlight: Promise<T> | null = null

  async function load(force = false): Promise<T> {
    if (inFlight) return inFlight
    if (loaded && !force) return value as T
    const task = (async () => {
      try {
        const result = await fetcher()
        value = result
        loaded = true
        return result
      } finally {
        inFlight = null
      }
    })()
    inFlight = task
    return task
  }

  return {
    load,
    peek: () => (loaded ? value : undefined),
    set(next: T) {
      value = next
      loaded = true
    },
    invalidate() {
      loaded = false
    },
  }
}
