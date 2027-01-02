import { describe, expect, it } from 'vitest'

import { DEFAULT_SITE_CONFIG } from '@/config/defaults'
import {
  isValidSeoSiteUrl,
  SEO_ENABLED_MESSAGE,
  SEO_SEGMENT_MESSAGE,
  SEO_SITE_URL_MESSAGE,
  SEO_SITE_URL_TYPE_MESSAGE,
  validateSeo,
} from '@/config/seo'
import { deepMerge } from '@/config/site'

describe('SEO 段默认值与三级合并', () => {
  it('默认关闭 SEO，站点地址为空', () => {
    expect(DEFAULT_SITE_CONFIG.seo).toEqual({ enabled: false, siteUrl: '' })
  })

  it('旧配置没有 seo 段时自动补默认值', () => {
    const merged = deepMerge(DEFAULT_SITE_CONFIG, {
      site: { name: '旧站点' },
      home: { title: '旧首页' },
    })
    expect(merged.seo).toEqual({ enabled: false, siteUrl: '' })
    expect(merged.site.name).toBe('旧站点')
    expect(merged.home.title).toBe('旧首页')
  })

  it('覆盖层只给 seo 的部分字段时保留另一项的默认值', () => {
    const enabledOnly = deepMerge(DEFAULT_SITE_CONFIG, { seo: { enabled: true } })
    expect(enabledOnly.seo).toEqual({ enabled: true, siteUrl: '' })

    const urlOnly = deepMerge(DEFAULT_SITE_CONFIG, {
      seo: { siteUrl: 'https://example.com' },
    })
    expect(urlOnly.seo).toEqual({ enabled: false, siteUrl: 'https://example.com' })
  })

  it('覆盖 seo 不修改下层默认配置', () => {
    deepMerge(DEFAULT_SITE_CONFIG, { seo: { enabled: true, siteUrl: 'https://example.com' } })
    expect(DEFAULT_SITE_CONFIG.seo).toEqual({ enabled: false, siteUrl: '' })
  })
})

describe('isValidSeoSiteUrl：只接受空串或 http(s) 绝对地址', () => {
  it.each([
    '',
    '   ',
    'http://example.com',
    'https://example.com',
    'https://example.com/',
    'https://example.com/path?x=1#section',
    'HTTPS://Example.COM',
    'http://localhost:3000',
    'http://127.0.0.1:8002/blog',
  ])('合法：%j', (value) => {
    expect(isValidSeoSiteUrl(value)).toBe(true)
  })

  it.each([
    'example.com',
    'www.example.com',
    'ftp://example.com',
    'mailto:hi@example.com',
    'javascript:alert(1)',
    'https://',
    'http:///path',
    '//example.com',
    'http:/example.com',
    'https://exa mple.com',
    'https://example.com/a b',
  ])('非法：%j', (value) => {
    expect(isValidSeoSiteUrl(value)).toBe(false)
  })
})

describe('validateSeo：保存前的本地校验', () => {
  it('完整合法对象通过，并归一化 siteUrl 首尾空白', () => {
    const result = validateSeo({ enabled: true, siteUrl: '  https://example.com/blog  ' })
    expect(result).toEqual({
      ok: true,
      issues: [],
      value: { enabled: true, siteUrl: 'https://example.com/blog' },
    })
  })

  it('允许留空与缺省字段，按默认补全', () => {
    expect(validateSeo({ enabled: false, siteUrl: '' })).toEqual({
      ok: true,
      issues: [],
      value: { enabled: false, siteUrl: '' },
    })
    expect(validateSeo({})).toEqual({
      ok: true,
      issues: [],
      value: { enabled: false, siteUrl: '' },
    })
    expect(validateSeo({ siteUrl: 'http://example.com' }).value).toEqual({
      enabled: false,
      siteUrl: 'http://example.com',
    })
  })

  it('siteUrl 不是 http(s) 绝对地址时给出字段级错误', () => {
    const result = validateSeo({ enabled: true, siteUrl: 'example.com' })
    expect(result.ok).toBe(false)
    expect(result.value).toBeNull()
    expect(result.issues).toEqual([{ field: 'siteUrl', message: SEO_SITE_URL_MESSAGE }])
  })

  it('siteUrl 不是字符串时报类型错误', () => {
    const result = validateSeo({ enabled: true, siteUrl: 123 })
    expect(result.ok).toBe(false)
    expect(result.issues).toEqual([{ field: 'siteUrl', message: SEO_SITE_URL_TYPE_MESSAGE }])
  })

  it('enabled 不是布尔值时给出字段级错误', () => {
    const result = validateSeo({ enabled: 'true', siteUrl: '' })
    expect(result.ok).toBe(false)
    expect(result.issues).toEqual([{ field: 'enabled', message: SEO_ENABLED_MESSAGE }])
  })

  it('两个字段同时非法时都列出来', () => {
    const result = validateSeo({ enabled: 1, siteUrl: 'ftp://example.com' })
    expect(result.issues.map((issue) => issue.field)).toEqual(['enabled', 'siteUrl'])
  })

  it.each([null, 'oops', 42, ['enabled', true]])('SEO 段不是对象：%j', (raw) => {
    const result = validateSeo(raw)
    expect(result.ok).toBe(false)
    expect(result.value).toBeNull()
    expect(result.issues).toEqual([{ field: 'segment', message: SEO_SEGMENT_MESSAGE }])
  })
})
