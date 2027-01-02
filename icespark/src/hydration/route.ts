export type HydrationPage = 'home' | 'posts' | 'post' | 'user' | 'about' | 'links'

export interface ParsedPublicRoute {
  page: HydrationPage
  route: string
  key?: string
  username?: string
}

export const PUBLIC_ROUTE_NAMES: Record<HydrationPage, string> = {
  home: 'home',
  posts: 'posts',
  post: 'article',
  user: 'user',
  about: 'about',
  links: 'links',
}

export function parsePublicRoute(input: unknown): ParsedPublicRoute | null {
  if (typeof input !== 'string' || input === '') return null
  if (!input.startsWith('/')) return null
  if (/[\s\\?#]/.test(input)) return null
  for (let i = 0; i < input.length; i += 1) {
    const code = input.charCodeAt(i)
    if (code < 0x20 || code === 0x7f) return null
  }
  if (input.includes('//')) return null
  if (input.length > 1 && input.endsWith('/')) return null

  const rawSegments = input === '/' ? [] : input.slice(1).split('/')
  const segments: string[] = []
  for (const raw of rawSegments) {
    if (raw === '') return null
    let decoded: string
    try {
      decoded = decodeURIComponent(raw)
    } catch {
      return null
    }
    if (decoded === '' || decoded === '.' || decoded === '..') return null
    if (decoded.includes('/') || decoded.includes('\\')) return null
    if (/\s/.test(decoded)) return null
    for (let i = 0; i < decoded.length; i += 1) {
      const code = decoded.charCodeAt(i)
      if (code < 0x20 || code === 0x7f) return null
    }
    segments.push(decoded)
  }

  let normalized: string
  try {
    normalized = new URL(input, 'http://ssr.local').pathname
  } catch {
    return null
  }
  if (!normalized.startsWith('/')) return null
  if (normalized.length > 1 && normalized.endsWith('/')) return null
  const normalizedSegments = normalized === '/' ? [] : normalized.slice(1).split('/')
  if (normalizedSegments.length !== segments.length) return null
  for (const segment of normalizedSegments) {
    if (segment === '' || segment === '.' || segment === '..') return null
  }

  if (segments.length === 0) return { page: 'home', route: '/' }
  if (segments.length === 1) {
    const one = segments[0]!
    if (one === 'posts' || one === 'about' || one === 'links') {
      return { page: one, route: normalized }
    }
    return null
  }
  if (segments.length === 2) {
    const [head, tail] = segments
    if (head === 'post' && tail) return { page: 'post', route: normalized, key: tail }
    if (head === 'user' && tail) return { page: 'user', route: normalized, username: tail }
  }
  return null
}

export function sceneForPage(page: HydrationPage): string {
  return page === 'post' ? 'article' : page
}
