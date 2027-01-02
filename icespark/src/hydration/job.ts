import { DEFAULT_SITE_CONFIG } from '@/config/defaults'
import { deepMerge } from '@/config/site'
import type { SiteConfig } from '@/config/types'

import { parsePublicRoute, type HydrationPage } from './route'
import {
  HYDRATION_VERSION,
  isClockText,
  validateAvatars,
  validateHydrationData,
  validatePageData,
  validateSiteConfig,
  type HydrationAvatars,
  type HydrationData,
  type HydrationPayload,
} from './state'

export class SsrJobError extends Error {
  code: string
  jobIndex: number | null
  route: string | null

  constructor(code: string, message: string, extra: { jobIndex?: number; route?: string } = {}) {
    super(message)
    this.name = 'SsrJobError'
    this.code = code
    this.jobIndex = extra.jobIndex ?? null
    this.route = extra.route ?? null
  }
}

export interface SsrPrepareOptions {
  buildId: string
  fileLayer?: unknown
  defaultClock?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function sortTags(value: unknown): unknown {
  if (!Array.isArray(value)) return value
  if (!value.every((item) => isRecord(item) && typeof item.post_count === 'number')) return value
  return [...value].sort(
    (a, b) => (b as { post_count: number }).post_count - (a as { post_count: number }).post_count,
  )
}

function normalizePageData(
  page: HydrationPage,
  rawData: unknown,
  route: string,
  index: number,
): Record<string, unknown> {
  if (page === 'about') return {}
  if (!isRecord(rawData)) {
    throw new SsrJobError('INVALID_DATA', 'job.data 必须是对象', { jobIndex: index, route })
  }
  if (page === 'home') {
    const posts = Array.isArray(rawData.posts) ? rawData.posts.slice(0, 3) : rawData.posts
    return {
      posts,
      total: rawData.total ?? (Array.isArray(posts) ? posts.length : 0),
      stats: rawData.stats,
      groups: rawData.groups,
      tags: sortTags(rawData.tags),
    }
  }
  if (page === 'posts') {
    const posts = Array.isArray(rawData.posts) ? rawData.posts.slice(0, 6) : rawData.posts
    return {
      posts,
      total: rawData.total ?? (Array.isArray(posts) ? posts.length : 0),
      groups: rawData.groups,
      tags: sortTags(rawData.tags),
    }
  }
  if (page === 'post') {
    return {
      post: rawData.post,
      comments: rawData.comments,
      commentsTotal:
        rawData.commentsTotal ??
        (Array.isArray(rawData.comments) ? rawData.comments.length : undefined),
      likes: rawData.likes,
    }
  }
  if (page === 'user') {
    return {
      user: rawData.user,
      posts: rawData.posts,
      total: rawData.total ?? (Array.isArray(rawData.posts) ? rawData.posts.length : undefined),
    }
  }
  return { links: rawData.links }
}

function normalizeAvatars(value: unknown, index: number | null, route: string | null): HydrationAvatars {
  if (value === undefined || value === null) return { map: {}, state: 'unavailable' }
  if (!isRecord(value)) {
    throw new SsrJobError('INVALID_AVATARS', 'avatars 必须是对象或 null', {
      jobIndex: index ?? undefined,
      route: route ?? undefined,
    })
  }
  const map = value.map === undefined ? {} : value.map
  const state = value.state === 'unavailable' ? 'unavailable' : 'ready'
  const normalized: HydrationAvatars = {
    map: (isRecord(map) ? map : {}) as HydrationAvatars['map'],
    state,
  }
  const error = validateAvatars(normalized)
  if (error) {
    throw new SsrJobError('INVALID_AVATARS', `avatars 校验失败：${error}`, {
      jobIndex: index ?? undefined,
      route: route ?? undefined,
    })
  }
  return normalized
}

export function mergeSsrSiteConfig(
  fileLayer: unknown,
  apiLayer: unknown,
): { siteConfig: SiteConfig; siteSources: string[]; siteLive: boolean } {
  let siteConfig: SiteConfig = DEFAULT_SITE_CONFIG
  const siteSources: string[] = []
  if (isRecord(fileLayer)) {
    siteConfig = deepMerge(siteConfig, fileLayer)
    siteSources.push('本地文件 site.config.json')
  }
  let siteLive = false
  if (apiLayer !== undefined && apiLayer !== null) {
    if (!isRecord(apiLayer)) {
      throw new SsrJobError('INVALID_SITE_CONFIG', 'siteConfig 必须是对象或 null')
    }
    siteConfig = deepMerge(siteConfig, apiLayer)
    siteSources.push('后台配置')
    siteLive = true
  }
  const error = validateSiteConfig(siteConfig)
  if (error) {
    throw new SsrJobError('INVALID_SITE_CONFIG', `合并后的站点配置不合法：${error}`)
  }
  return { siteConfig, siteSources, siteLive }
}

export function prepareSsrJobs(raw: unknown, options: SsrPrepareOptions): HydrationPayload[] {
  if (!isRecord(raw)) throw new SsrJobError('INVALID_REQUEST', '作业 JSON 顶层必须是对象')
  if (raw.version !== HYDRATION_VERSION) {
    throw new SsrJobError(
      'UNSUPPORTED_VERSION',
      `不支持的作业版本：${String(raw.version)}（当前只支持 ${HYDRATION_VERSION}）`,
    )
  }
  if (typeof options.buildId !== 'string' || options.buildId.trim() === '') {
    throw new SsrJobError('MISSING_BUILD_ID', '缺少入口构建号（请先 npm run build 并检查 dist/index.html）')
  }
  if (!Array.isArray(raw.jobs) || raw.jobs.length === 0) {
    throw new SsrJobError('EMPTY_JOBS', 'jobs 必须是非空数组')
  }

  const { siteConfig, siteSources, siteLive } = mergeSsrSiteConfig(options.fileLayer, raw.siteConfig)
  const avatars = normalizeAvatars(raw.avatars, null, null)
  const fallbackClock = options.defaultClock ?? '--:--'
  if (!isClockText(fallbackClock)) {
    throw new SsrJobError('INVALID_CLOCK', `默认 clock 不合法：${fallbackClock}`)
  }

  const payloads: HydrationPayload[] = []
  raw.jobs.forEach((job, index) => {
    if (!isRecord(job)) throw new SsrJobError('INVALID_JOB', `jobs[${index}] 必须是对象`, { jobIndex: index })
    const routeInput = job.route
    const parsed = parsePublicRoute(routeInput)
    if (!parsed) {
      throw new SsrJobError(
        'INVALID_ROUTE',
        `不支持的预渲染路由：${String(routeInput)}（只允许 /、/posts、/post/:key、/user/:username、/about、/links，且不能带查询串）`,
        { jobIndex: index, route: typeof routeInput === 'string' ? routeInput : undefined },
      )
    }
    const clock = job.clock ?? fallbackClock
    if (!isClockText(clock)) {
      throw new SsrJobError('INVALID_CLOCK', `jobs[${index}].clock 必须是 HH:MM 或 --:--`, {
        jobIndex: index,
        route: parsed.route,
      })
    }
    const pageData = normalizePageData(parsed.page, job.data, parsed.route, index)
    const data: HydrationData = {
      page: parsed.page,
      siteConfig,
      siteSources: [...siteSources],
      siteLive,
      avatars,
      ...pageData,
    }
    const pageError = validatePageData(parsed.page, data)
    if (pageError) {
      throw new SsrJobError('INVALID_DATA', `jobs[${index}].data 校验失败：${pageError}`, {
        jobIndex: index,
        route: parsed.route,
      })
    }
    const dataError = validateHydrationData(data, parsed)
    if (dataError) {
      throw new SsrJobError('INVALID_DATA', `jobs[${index}].data 校验失败：${dataError}`, {
        jobIndex: index,
        route: parsed.route,
      })
    }
    payloads.push({
      version: HYDRATION_VERSION,
      buildId: options.buildId,
      route: parsed.route,
      page: parsed.page,
      clock,
      data,
    })
  })
  return payloads
}
