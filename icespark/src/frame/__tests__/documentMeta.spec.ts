import { describe, expect, it } from 'vitest'

import { DEFAULT_SITE_CONFIG } from '@/config/defaults'
import { deepMerge } from '@/config/site'

import {
  buildDocumentMeta,
  composeTitle,
  joinSiteUrl,
  resolveAbsoluteUrl,
} from '../documentMeta'

describe('浏览器标题拼接（页面名 · 站点名）', () => {
  it('两边都有：用 ` · ` 连接', () => {
    expect(composeTitle('文章详情', 'SynthSpark')).toBe('文章详情 · SynthSpark')
  })

  it('页面名缺失：只留站点名（不留孤零零的分隔符）', () => {
    expect(composeTitle('', 'SynthSpark')).toBe('SynthSpark')
    expect(composeTitle(null, 'SynthSpark')).toBe('SynthSpark')
    expect(composeTitle(undefined, 'SynthSpark')).toBe('SynthSpark')
    expect(composeTitle('   ', 'SynthSpark')).toBe('SynthSpark')
  })

  it('站点名缺失：只留页面名', () => {
    expect(composeTitle('文章详情', '')).toBe('文章详情')
    expect(composeTitle('文章详情', '   ')).toBe('文章详情')
  })

  it('两边都空：给空串（不抛异常、也不留 ` · `）', () => {
    expect(composeTitle('', '')).toBe('')
    expect(composeTitle(null, null as unknown as string)).toBe('')
  })

  it('两边首尾的空白都去掉', () => {
    expect(composeTitle('  文章  ', '  站点  ')).toBe('文章 · 站点')
  })
})

function siteWith(patch: Record<string, unknown>) {
  return deepMerge(DEFAULT_SITE_CONFIG, patch)
}

describe('buildDocumentMeta：标题 / 描述 / canonical / OG / Twitter 同一来源', () => {
  const withUrl = siteWith({ seo: { enabled: true, siteUrl: 'https://example.com/' } })

  it('文章页：标题取文章名、描述取 introduction、canonical/og:image 用 siteUrl 拼绝对地址', () => {
    const meta = buildDocumentMeta({
      pageName: '文章标题',
      pageDescription: '文章简介',
      pageImage: '/api/download/u/images/cover.png',
      routeName: 'article',
      routePath: '/post/%E6%96%87%E7%AB%A0',
      siteConfig: withUrl,
      seoEligible: true,
    })
    expect(meta.title).toBe('文章标题 · SynthSpark')
    expect(meta.description).toBe('文章简介')
    expect(meta.canonical).toBe('https://example.com/post/%E6%96%87%E7%AB%A0')
    expect(meta.og).toMatchObject({
      title: '文章标题 · SynthSpark',
      description: '文章简介',
      type: 'article',
      url: 'https://example.com/post/%E6%96%87%E7%AB%A0',
      siteName: 'SynthSpark',
      image: 'https://example.com/api/download/u/images/cover.png',
    })
    expect(meta.twitter.card).toBe('summary_large_image')
    expect(meta.twitter.image).toBe('https://example.com/api/download/u/images/cover.png')
    expect(meta.entries).toContainEqual({
      attr: 'property',
      key: 'og:url',
      content: 'https://example.com/post/%E6%96%87%E7%AB%A0',
    })
    expect(meta.entries).toContainEqual({
      attr: 'name',
      key: 'twitter:card',
      content: 'summary_large_image',
    })
  })

  it('用户页：og:type=profile，头像相对地址转绝对；描述为空回退站点描述', () => {
    const meta = buildDocumentMeta({
      pageName: 'Alice',
      pageDescription: '   ',
      pageImage: '/api/download/u/avatar.png',
      routeName: 'user',
      routePath: '/user/alice',
      siteConfig: withUrl,
      seoEligible: true,
    })
    expect(meta.title).toBe('Alice · SynthSpark')
    expect(meta.description).toBe(DEFAULT_SITE_CONFIG.site.description)
    expect(meta.og.type).toBe('profile')
    expect(meta.image).toBe('https://example.com/api/download/u/avatar.png')
  })

  it('首页 / 列表 / 关于 / 关联：描述取站点描述，og:type=website，无图时 twitter:card=summary', () => {
    for (const routeName of ['home', 'posts', 'about', 'links']) {
      const meta = buildDocumentMeta({
        pageName: routeName,
        routeName,
        routePath: '/',
        siteConfig: withUrl,
        seoEligible: true,
      })
      expect(meta.description).toBe(DEFAULT_SITE_CONFIG.site.description)
      expect(meta.og.type).toBe('website')
      expect(meta.twitter.card).toBe('summary')
      expect(meta.canonical).toBe('https://example.com/')
      expect(meta.image).toBeNull()
      expect(meta.entries.some((e) => e.key === 'og:image')).toBe(false)
    }
  })

  it('siteUrl 为空：不输出 canonical / og:url / 相对图 og:image / twitter:image，不造假 URL', () => {
    const meta = buildDocumentMeta({
      pageName: '文章标题',
      pageDescription: '简介',
      pageImage: '/api/download/u/images/cover.png',
      routeName: 'article',
      routePath: '/post/x',
      siteConfig: siteWith({ seo: { enabled: true, siteUrl: '' } }),
      seoEligible: true,
    })
    expect(meta.canonical).toBeNull()
    expect(meta.og.url).toBeNull()
    expect(meta.image).toBeNull()
    expect(meta.twitter.image).toBeNull()
    expect(meta.entries.some((e) => e.key === 'og:url')).toBe(false)
    expect(meta.entries.some((e) => e.key === 'og:image')).toBe(false)
    expect(meta.entries.some((e) => e.key === 'twitter:image')).toBe(false)
    expect(meta.entries).toContainEqual({ attr: 'property', key: 'og:title', content: '文章标题 · SynthSpark' })
    expect(meta.entries).toContainEqual({ attr: 'property', key: 'og:type', content: 'article' })
  })

  it('siteUrl 非法（非 http(s)）按空处理；已绝对 http(s) 的封面图在不依赖 siteUrl 时仍可用', () => {
    const bad = buildDocumentMeta({
      pageName: '标题',
      routeName: 'article',
      routePath: '/post/x',
      siteConfig: siteWith({ seo: { enabled: true, siteUrl: 'example.com' } }),
      seoEligible: true,
    })
    expect(bad.canonical).toBeNull()
    const absoluteImage = buildDocumentMeta({
      pageName: '标题',
      pageImage: 'https://cdn.example.com/cover.png',
      routeName: 'article',
      routePath: '/post/x',
      siteConfig: siteWith({ seo: { enabled: true, siteUrl: '' } }),
      seoEligible: true,
    })
    expect(absoluteImage.image).toBe('https://cdn.example.com/cover.png')
  })

  it('非公开页面 / 带查询串（seoEligible=false）：只保留 description，不输出 canonical/OG', () => {
    const meta = buildDocumentMeta({
      pageName: '搜索',
      routeName: 'search',
      routePath: '/search',
      siteConfig: withUrl,
      seoEligible: false,
    })
    expect(meta.canonical).toBeNull()
    expect(meta.entries).toEqual([
      { attr: 'name', key: 'description', content: DEFAULT_SITE_CONFIG.site.description },
    ])
  })

  it('描述为空且站点描述也为空：不产生 description 条目', () => {
    const meta = buildDocumentMeta({
      pageName: '标题',
      routeName: 'about',
      routePath: '/about',
      siteConfig: siteWith({ site: { description: '  ' } }),
      seoEligible: true,
    })
    expect(meta.description).toBe('')
    expect(meta.entries.some((e) => e.key === 'description')).toBe(false)
  })

  it('joinSiteUrl / resolveAbsoluteUrl 的拼接规则', () => {
    expect(joinSiteUrl('https://example.com/', '/post/x')).toBe('https://example.com/post/x')
    expect(joinSiteUrl('https://example.com/blog', '/')).toBe('https://example.com/blog/')
    expect(joinSiteUrl('', '/post/x')).toBeNull()
    expect(resolveAbsoluteUrl('/a.png', 'https://example.com')).toBe('https://example.com/a.png')
    expect(resolveAbsoluteUrl('a.png', 'https://example.com/blog')).toBe('https://example.com/blog/a.png')
    expect(resolveAbsoluteUrl('/a.png', '')).toBeNull()
    expect(resolveAbsoluteUrl('javascript:alert(1)', 'https://example.com')).toBeNull()
  })
})

/*
 * `applyDocumentMeta()` 那半（真的往 `<head>` 里写标题与 meta）**不在这里测**：
 * 本仓库的 vitest 环境是 `node`（`vitest.config.ts` 里写明"将来要测组件再换 jsdom"），
 * 没有 DOM 就给不了真实文档。它的行为由 e2e 的 `document-title.spec.ts` 在真浏览器里守：
 * 逐页断言 `<title>` 的形状、文章页断言标题跟着文章走、并断言 `<meta description>` 等于配置值。
 */
