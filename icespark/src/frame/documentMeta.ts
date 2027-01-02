import { onUnmounted, ref, watchEffect } from 'vue'

import { isValidSeoSiteUrl } from '@/config/seo'
import type { SiteConfig } from '@/config/types'

/**
 * **浏览器标题、页面描述与 SEO 元信息**（`<title>` / description / canonical / OG / Twitter）。
 *
 * 口径（用户 2026-10-01 裁决，2027-01-02 SEO 轮扩展）：
 * - 标题拼成 **`页面名 · 站点名`**，两段都来自**配置**而不是写死 ——
 *   站点名读三级合并后的 `site.name`（后台可改），页面名默认取路由 `meta.title`
 *   （`router/routes.ts` 里那张表），文章 / 用户主页用 `usePageTitle()` 覆盖。
 * - 页面描述按路由取：文章用 introduction、用户主页用 bio、其余用 `site.description`；
 *   空值回退到 `site.description`。文章 / 用户页用 `usePageDescription()` 覆盖。
 * - canonical 与 OG/Twitter URL 用 `seo.siteUrl` 生成绝对地址；`siteUrl` 为空或非法时
 *   **不输出 canonical / og:url / 相对图的 og:image**，不造假 URL。
 * - 前端 SPA 与 SSR 渲染器共用 `buildDocumentMeta()`，保证水合前后/预渲染与 SPA 同源。
 *
 * 为什么要有独立文件：App.vue 只管「把算好的值写进 `<head>`」，
 * 拼接规则在这里，可以单独跑单测（`src/frame/__tests__/documentMeta.spec.ts`）。
 */

export const PUBLIC_META_ROUTES = ['home', 'posts', 'article', 'user', 'about', 'links'] as const

export function composeTitle(pageName: string | null | undefined, siteName: string): string {
  const page = (pageName ?? '').trim()
  const site = (siteName ?? '').trim()
  if (page && site) return `${page} · ${site}`
  return page || site
}

export type MetaAttr = 'name' | 'property'

export interface MetaEntry {
  attr: MetaAttr
  key: string
  content: string
}

export interface PageMetaInput {
  pageName: string | null | undefined
  pageDescription?: string | null
  pageImage?: string | null
  pageImageAlt?: string | null
  routeName: string
  routePath: string
  siteConfig: SiteConfig
  seoEligible?: boolean
}

export interface PageMeta {
  title: string
  description: string
  canonical: string | null
  og: {
    title: string
    description: string
    type: string
    url: string | null
    siteName: string
    image: string | null
    imageAlt: string
  }
  twitter: {
    card: 'summary_large_image' | 'summary'
    title: string
    description: string
    image: string | null
  }
  image: string | null
  entries: MetaEntry[]
}

export const MANAGED_META: ReadonlyArray<{ attr: MetaAttr; key: string }> = [
  { attr: 'name', key: 'description' },
  { attr: 'property', key: 'og:title' },
  { attr: 'property', key: 'og:description' },
  { attr: 'property', key: 'og:type' },
  { attr: 'property', key: 'og:url' },
  { attr: 'property', key: 'og:site_name' },
  { attr: 'property', key: 'og:image' },
  { attr: 'property', key: 'og:image:alt' },
  { attr: 'name', key: 'twitter:card' },
  { attr: 'name', key: 'twitter:title' },
  { attr: 'name', key: 'twitter:description' },
  { attr: 'name', key: 'twitter:image' },
]

function trimText(value: string | null | undefined): string {
  return (value ?? '').trim()
}

function validSiteBase(siteUrl: string | null | undefined): string {
  const raw = trimText(siteUrl)
  if (!raw || !isValidSeoSiteUrl(raw)) return ''
  return raw.replace(/\/+$/, '')
}

export function joinSiteUrl(siteUrl: string | null | undefined, routePath: string): string | null {
  const base = validSiteBase(siteUrl)
  if (!base) return null
  const path = routePath.startsWith('/') ? routePath : `/${routePath}`
  return `${base}${path}`
}

export function resolveAbsoluteUrl(
  value: string | null | undefined,
  siteUrl: string | null | undefined,
): string | null {
  const raw = trimText(value)
  if (!raw) return null
  if (/^https?:\/\//i.test(raw)) {
    try {
      const url = new URL(raw)
      return url.protocol === 'http:' || url.protocol === 'https:' ? url.toString() : null
    } catch {
      return null
    }
  }
  const base = validSiteBase(siteUrl)
  if (!base) return null
  try {
    const resolved = new URL(raw, `${base}/`)
    if (resolved.protocol !== 'http:' && resolved.protocol !== 'https:') return null
    return resolved.toString()
  } catch {
    return null
  }
}

function ogTypeOf(routeName: string): string {
  if (routeName === 'article') return 'article'
  if (routeName === 'user') return 'profile'
  return 'website'
}

export function buildDocumentMeta(input: PageMetaInput): PageMeta {
  const site = input.siteConfig.site
  const siteName = trimText(site?.name) || trimText(site?.title)
  const title = composeTitle(input.pageName, site?.name ?? '')
  const description = trimText(input.pageDescription) || trimText(site?.description)
  const eligible =
    input.seoEligible ?? (PUBLIC_META_ROUTES as readonly string[]).includes(input.routeName)
  const canonical = eligible ? joinSiteUrl(input.siteConfig.seo?.siteUrl, input.routePath) : null
  const image = eligible
    ? resolveAbsoluteUrl(input.pageImage, input.siteConfig.seo?.siteUrl)
    : null
  const imageAlt = trimText(input.pageImageAlt) || trimText(input.pageName) || title
  const ogType = ogTypeOf(input.routeName)

  const og = {
    title,
    description,
    type: ogType,
    url: canonical,
    siteName,
    image,
    imageAlt,
  }
  const twitter = {
    card: (image ? 'summary_large_image' : 'summary') as 'summary_large_image' | 'summary',
    title,
    description,
    image,
  }

  const entries: MetaEntry[] = []
  if (description) entries.push({ attr: 'name', key: 'description', content: description })
  if (eligible) {
    if (og.title) entries.push({ attr: 'property', key: 'og:title', content: og.title })
    if (og.description) {
      entries.push({ attr: 'property', key: 'og:description', content: og.description })
    }
    entries.push({ attr: 'property', key: 'og:type', content: og.type })
    if (og.url) entries.push({ attr: 'property', key: 'og:url', content: og.url })
    if (og.siteName) entries.push({ attr: 'property', key: 'og:site_name', content: og.siteName })
    if (og.image) entries.push({ attr: 'property', key: 'og:image', content: og.image })
    if (og.image) {
      entries.push({ attr: 'property', key: 'og:image:alt', content: og.imageAlt })
    }
    entries.push({ attr: 'name', key: 'twitter:card', content: twitter.card })
    if (twitter.title) {
      entries.push({ attr: 'name', key: 'twitter:title', content: twitter.title })
    }
    if (twitter.description) {
      entries.push({ attr: 'name', key: 'twitter:description', content: twitter.description })
    }
    if (twitter.image) {
      entries.push({ attr: 'name', key: 'twitter:image', content: twitter.image })
    }
  }

  return { title, description, canonical, og, twitter, image, entries }
}

const overrideTitle = ref<string | null>(null)
const overrideDescription = ref<string | null>(null)
const overrideImage = ref<string | null>(null)

export function pageTitleOverride(): string | null {
  return overrideTitle.value
}

export function pageDescriptionOverride(): string | null {
  return overrideDescription.value
}

export function pageImageOverride(): string | null {
  return overrideImage.value
}

export function resetPageMetaOverrides(): void {
  overrideTitle.value = null
  overrideDescription.value = null
  overrideImage.value = null
}

export function usePageTitle(source: () => string | null | undefined): void {
  watchEffect(() => {
    const name = source()
    overrideTitle.value = name && name.trim() !== '' ? name : null
  })
  onUnmounted(() => {
    overrideTitle.value = null
  })
}

export function usePageDescription(source: () => string | null | undefined): void {
  watchEffect(() => {
    const text = source()
    overrideDescription.value = text && text.trim() !== '' ? text : null
  })
  onUnmounted(() => {
    overrideDescription.value = null
  })
}

export function usePageImage(source: () => string | null | undefined): void {
  watchEffect(() => {
    const image = source()
    overrideImage.value = image && image.trim() !== '' ? image : null
  })
  onUnmounted(() => {
    overrideImage.value = null
  })
}

function metaSelector(attr: MetaAttr, key: string): string {
  return `${attr === 'property' ? 'meta[property]' : 'meta[name]'}[${attr}="${key}"]`
}

export function applyDocumentMeta(doc: Document, meta: PageMeta): void {
  if (doc.title !== meta.title) doc.title = meta.title

  const desired = new Map(meta.entries.map((entry) => [`${entry.attr}:${entry.key}`, entry.content]))
  for (const { attr, key } of MANAGED_META) {
    const content = desired.get(`${attr}:${key}`)
    const existing = doc.querySelector(metaSelector(attr, key))
    if (content === undefined) {
      existing?.remove()
      continue
    }
    if (existing) {
      if (existing.getAttribute('content') !== content) existing.setAttribute('content', content)
      continue
    }
    const created = doc.createElement('meta')
    created.setAttribute(attr, key)
    created.setAttribute('content', content)
    doc.head.appendChild(created)
  }

  const link = doc.querySelector('link[rel="canonical"]')
  if (meta.canonical) {
    if (link) {
      if (link.getAttribute('href') !== meta.canonical) link.setAttribute('href', meta.canonical)
    } else {
      const created = doc.createElement('link')
      created.setAttribute('rel', 'canonical')
      created.setAttribute('href', meta.canonical)
      doc.head.appendChild(created)
    }
  } else {
    link?.remove()
  }
}

export function clearManagedDocumentMeta(doc: Document): void {
  for (const { attr, key } of MANAGED_META) {
    doc.querySelector(metaSelector(attr, key))?.remove()
  }
  doc.querySelector('link[rel="canonical"]')?.remove()
}
