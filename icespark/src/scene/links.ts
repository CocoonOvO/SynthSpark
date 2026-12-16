export type LinkTarget =
  | { kind: 'external'; url: string }
  | { kind: 'service'; url: string }
  | { kind: 'route'; path: string }

export function classifyLink(rawUrl: string, origin: string): LinkTarget {
  let base: URL
  try {
    base = new URL(origin)
  } catch {
    return { kind: 'external', url: rawUrl }
  }
  let parsed: URL
  try {
    parsed = new URL(rawUrl, base)
  } catch {
    return { kind: 'external', url: rawUrl }
  }
  if (parsed.origin !== base.origin) return { kind: 'external', url: rawUrl }
  if (parsed.pathname === '/api' || parsed.pathname.startsWith('/api/')) {
    return { kind: 'service', url: rawUrl }
  }
  return { kind: 'route', path: parsed.pathname + parsed.search + parsed.hash }
}
