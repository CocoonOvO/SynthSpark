export const PURIFY_TAGS = [
  'a',
  'blockquote',
  'br',
  'code',
  'div',
  'em',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'hr',
  'img',
  'li',
  'ol',
  'p',
  'pre',
  's',
  'strong',
  'table',
  'tbody',
  'td',
  'th',
  'thead',
  'tr',
  'ul',
]

export const PURIFY_ATTR = [
  'href',
  'title',
  'alt',
  'src',
  'class',
  'data-lang',
  'style',
  'start',
]

const ALLOWED_TAGS = new Set(PURIFY_TAGS)
const ALLOWED_ATTRS = new Set(PURIFY_ATTR)
const VOID_TAGS = new Set(['br', 'hr', 'img'])
const DROP_CONTENT_TAGS = new Set(['script', 'style', 'noscript', 'iframe', 'object', 'embed', 'template'])

const NAMED_ENTITIES: Record<string, string> = {
  amp: '&',
  lt: '<',
  gt: '>',
  quot: '"',
  apos: "'",
  nbsp: '\u00a0',
}

function decodeEntities(text: string): string {
  return text.replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z]+);/g, (match, body: string) => {
    if (body.startsWith('#x') || body.startsWith('#X')) {
      const code = Number.parseInt(body.slice(2), 16)
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match
    }
    if (body.startsWith('#')) {
      const code = Number.parseInt(body.slice(1), 10)
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match
    }
    const found = NAMED_ENTITIES[body.toLowerCase()]
    return found ?? match
  })
}

function escapeText(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/\u00a0/g, '&nbsp;')
}

function escapeAttr(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/\u00a0/g, '&nbsp;')
}

function safeUrl(raw: string, allowDataImage: boolean): boolean {
  let value = ''
  for (const ch of decodeEntities(raw)) {
    const code = ch.charCodeAt(0)
    if (code <= 0x1f || code === 0x7f) continue
    value += ch
  }
  value = value.trim()
  if (value === '') return true
  const scheme = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(value)?.[1]?.toLowerCase()
  if (!scheme) return true
  if (scheme === 'http' || scheme === 'https' || scheme === 'mailto' || scheme === 'tel') return true
  if (scheme === 'data' && allowDataImage) {
    return /^data:image\/(?:png|jpe?g|gif|webp);base64,/i.test(value)
  }
  return false
}

function safeClass(value: string): boolean {
  return /^[A-Za-z0-9_\-\s]+$/.test(value)
}

function safeStyle(value: string): string | null {
  const match = /^text-align\s*:\s*(left|center|right)\s*;?$/i.exec(value.trim())
  if (!match) return null
  return `text-align:${match[1]!.toLowerCase()}`
}

function parseAttrs(source: string): Array<{ name: string; value: string | null }> {
  const attrs: Array<{ name: string; value: string | null }> = []
  const re = /([a-zA-Z_:][a-zA-Z0-9_.:-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g
  let match: RegExpExecArray | null
  while ((match = re.exec(source)) !== null) {
    const value = match[2] ?? match[3] ?? match[4] ?? null
    attrs.push({ name: match[1]!.toLowerCase(), value })
  }
  return attrs
}

function serializeTag(
  tag: string,
  attrSource: string,
  closing: boolean,
): { text: string; ok: boolean } {
  if (!ALLOWED_TAGS.has(tag)) return { text: '', ok: false }
  if (closing) return { text: `</${tag}>`, ok: true }
  const attrs = parseAttrs(attrSource)
  const out: string[] = []
  const seen = new Set<string>()
  for (const { name, value } of attrs) {
    if (!ALLOWED_ATTRS.has(name) || seen.has(name)) continue
    if (value === null) continue
    const decoded = decodeEntities(value)
    if (name === 'href' || name === 'src') {
      if (!safeUrl(value, name === 'src' && tag === 'img')) continue
    } else if (name === 'class') {
      if (!safeClass(decoded)) continue
    } else if (name === 'style') {
      const normalized = safeStyle(decoded)
      if (!normalized) continue
      out.push(`style="${escapeAttr(normalized)}"`)
      seen.add(name)
      continue
    } else if (name === 'start') {
      if (!/^\d+$/.test(decoded.trim())) continue
    }
    out.push(`${name}="${escapeAttr(decoded)}"`)
    seen.add(name)
  }
  const attrsText = out.length ? ` ${out.join(' ')}` : ''
  return { text: `<${tag}${attrsText}>`, ok: true }
}

function findTagEnd(raw: string, start: number): number {
  let quote: string | null = null
  for (let i = start; i < raw.length; i += 1) {
    const ch = raw[i]!
    if (quote) {
      if (ch === quote) quote = null
      continue
    }
    if (ch === '"' || ch === "'") {
      quote = ch
      continue
    }
    if (ch === '>') return i
  }
  return -1
}

export function sanitizeMarkdownHtmlServer(raw: string): string {
  if (!raw) return ''
  let out = ''
  const stack: string[] = []
  let i = 0
  while (i < raw.length) {
    const lt = raw.indexOf('<', i)
    if (lt === -1) {
      out += escapeText(decodeEntities(raw.slice(i)))
      break
    }
    if (lt > i) out += escapeText(decodeEntities(raw.slice(i, lt)))
    const end = findTagEnd(raw, lt + 1)
    if (end === -1) {
      out += '&lt;'
      i = lt + 1
      continue
    }
    const inside = raw.slice(lt + 1, end)
    const closing = inside.startsWith('/')
    const body = closing ? inside.slice(1) : inside
    const nameMatch = /^([a-zA-Z][a-zA-Z0-9]*)/.exec(body)
    if (!nameMatch) {
      out += '&lt;'
      i = lt + 1
      continue
    }
    const tag = nameMatch[1]!.toLowerCase()
    const attrSource = body.slice(nameMatch[0].length).replace(/\/\s*$/, '')
    if (closing) {
      const index = stack.lastIndexOf(tag)
      if (index >= 0) {
        while (stack.length > index) {
          const open = stack.pop()!
          out += `</${open}>`
        }
      }
      i = end + 1
      continue
    }
    const serialized = serializeTag(tag, attrSource, false)
    if (!serialized.ok && DROP_CONTENT_TAGS.has(tag)) {
      const closeRe = new RegExp(`</${tag}\\s*>`, 'i')
      const rest = raw.slice(end + 1)
      const closeMatch = closeRe.exec(rest)
      i = closeMatch ? end + 1 + closeMatch.index + closeMatch[0].length : raw.length
      continue
    }
    if (serialized.ok) {
      out += serialized.text
      if (!VOID_TAGS.has(tag)) stack.push(tag)
    }
    i = end + 1
  }
  while (stack.length) out += `</${stack.pop()!}>`
  return out
}
