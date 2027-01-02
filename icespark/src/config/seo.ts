import type { SeoConfig } from './types'

export type SeoIssueField = 'segment' | 'enabled' | 'siteUrl'

export interface SeoValidationIssue {
  field: SeoIssueField
  message: string
}

export interface SeoValidationResult {
  ok: boolean
  issues: SeoValidationIssue[]
  value: SeoConfig | null
}

export const SEO_SEGMENT_MESSAGE =
  'SEO 段必须是一个 JSON 对象，例如 { "enabled": false, "siteUrl": "" }。'
export const SEO_ENABLED_MESSAGE = 'SEO 开关必须是布尔值（true / false）。'
export const SEO_SITE_URL_TYPE_MESSAGE = '站点地址必须是文本（字符串），或留空。'
export const SEO_SITE_URL_MESSAGE =
  '站点地址要以 http:// 或 https:// 开头的完整地址（例如 https://example.com），或留空。'

export function isValidSeoSiteUrl(value: string): boolean {
  const trimmed = value.trim()
  if (trimmed === '') return true
  if (/\s/.test(trimmed)) return false
  if (!/^https?:\/\/[^\s/?#]+/i.test(trimmed)) return false
  try {
    const url = new URL(trimmed)
    return (url.protocol === 'http:' || url.protocol === 'https:') && url.hostname !== ''
  } catch {
    return false
  }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function validateSeo(raw: unknown): SeoValidationResult {
  if (!isPlainObject(raw)) {
    return {
      ok: false,
      issues: [{ field: 'segment', message: SEO_SEGMENT_MESSAGE }],
      value: null,
    }
  }

  const issues: SeoValidationIssue[] = []
  let enabled = false
  const rawEnabled = raw.enabled
  if (rawEnabled === undefined) {
    enabled = false
  } else if (typeof rawEnabled === 'boolean') {
    enabled = rawEnabled
  } else {
    issues.push({ field: 'enabled', message: SEO_ENABLED_MESSAGE })
  }

  let siteUrl = ''
  const rawSiteUrl = raw.siteUrl
  if (rawSiteUrl === undefined) {
    siteUrl = ''
  } else if (typeof rawSiteUrl !== 'string') {
    issues.push({ field: 'siteUrl', message: SEO_SITE_URL_TYPE_MESSAGE })
  } else if (!isValidSeoSiteUrl(rawSiteUrl)) {
    issues.push({ field: 'siteUrl', message: SEO_SITE_URL_MESSAGE })
  } else {
    siteUrl = rawSiteUrl.trim()
  }

  return {
    ok: issues.length === 0,
    issues,
    value: issues.length === 0 ? { enabled, siteUrl } : null,
  }
}
