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
    if (input.charCodeAt(i) < 0x20) return null
  }
  if (input.includes('//')) return null

  let normalized: string
  try {
    normalized = new URL(input, 'http://ssr.local').pathname
  } catch {
    return null
  }
  if (!normalized.startsWith('/')) return null
  if (normalized.length > 1 && normalized.endsWith('/')) return null
  if (/%(?:2f|5c)/i.test(normalized)) return null

  const rawSegments = normalized === '/' ? [] : normalized.slice(1).split('/')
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
    segments.push(decoded)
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
