import type { Pinia } from 'pinia'

import type { AvatarMap } from '@/api/avatar'
import { postPath, shortNum, userPath } from '@/api/format'
import type { Comment, Group, Link, Post, PostListItem, Stats, Tag } from '@/api/types'
import type { User } from '@/api/users'
import type { SiteConfig } from '@/config/types'
import {
  buildDocumentMeta,
  clearManagedDocumentMeta,
  MANAGED_META,
  type MetaAttr,
  type PageMeta,
} from '@/frame/documentMeta'
import { useAuthStore } from '@/stores/auth'
import { useAvatarStore } from '@/stores/avatars'
import { useContentStore } from '@/stores/content'
import { useSiteStore } from '@/stores/site'
import {
  parsePublicRoute,
  PUBLIC_ROUTE_NAMES,
  sceneForPage,
  type HydrationPage,
  type ParsedPublicRoute,
} from './route'

export const HYDRATION_VERSION = 1
export const STATE_SCRIPT_ID = '__ICESPARK_STATE__'
export const HYDRATION_ATTR = 'data-hydration'
export const PRERENDER_ATTR = 'data-prerender'
export const HYDRATED_POSTS_PAGE_SIZE = 6

export interface HydrationLikes {
  is_liked: boolean
  like_count: number
}

export interface HydrationAvatars {
  map: AvatarMap
  state: 'ready' | 'unavailable'
}

export interface HydrationData {
  page: HydrationPage
  siteConfig: SiteConfig
  siteSources: string[]
  siteLive: boolean
  avatars: HydrationAvatars
  posts?: PostListItem[]
  total?: number
  stats?: Stats
  groups?: Group[]
  tags?: Tag[]
  post?: Post
  comments?: Comment[]
  commentsTotal?: number
  likes?: HydrationLikes
  user?: User
  links?: Link[]
}

export interface HydrationPayload {
  version: number
  buildId: string
  route: string
  page: HydrationPage
  clock: string
  data: HydrationData
}

export type HydrationDetection =
  | { mode: 'hydrate'; payload: HydrationPayload }
  | { mode: 'fallback'; reason: string }
  | { mode: 'none' }

type Rec = Record<string, unknown>

function isRecord(value: unknown): value is Rec {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

function isNonNegativeNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== ''
}

function isNullableString(value: unknown): value is string | null | undefined {
  return value === null || value === undefined || typeof value === 'string'
}

export function isClockText(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    (value === '--:--' || /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value))
  )
}

function checkPostListItem(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:post-item'
  if (!isNonEmptyString(value.id)) return 'schema:post-id'
  if (!isNonEmptyString(value.title)) return 'schema:post-title'
  if (!isNonEmptyString(value.created_at)) return 'schema:post-created-at'
  if (value.author_name !== undefined && !isNullableString(value.author_name)) {
    return 'schema:post-author'
  }
  if (value.author_username !== undefined && !isNullableString(value.author_username)) {
    return 'schema:post-author-username'
  }
  if (value.tags !== null && value.tags !== undefined && !isStringArray(value.tags)) {
    return 'schema:post-tags'
  }
  if (value.view_count !== undefined && !isNonNegativeNumber(value.view_count)) {
    return 'schema:post-views'
  }
  if (value.like_count !== undefined && !isNonNegativeNumber(value.like_count)) {
    return 'schema:post-likes'
  }
  if (!isNullableString(value.slug)) return 'schema:post-slug'
  if (!isNullableString(value.introduction)) return 'schema:post-intro'
  if (!isNullableString(value.cover_image)) return 'schema:post-cover'
  if (!isNullableString(value.group_name)) return 'schema:post-group'
  if (value.slug === null || value.slug === undefined) {
    if (!isNonEmptyString(value.id)) return 'schema:post-id'
  }
  return null
}

function checkPost(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:post'
  if (!isNonEmptyString(value.id)) return 'schema:post-id'
  if (!isNonEmptyString(value.title)) return 'schema:post-title'
  if (typeof value.content !== 'string') return 'schema:post-content'
  if (!isNonEmptyString(value.author_name)) return 'schema:post-author'
  if (!isNonEmptyString(value.created_at)) return 'schema:post-created-at'
  if (!isNonNegativeNumber(value.view_count)) return 'schema:post-views'
  if (value.author_type !== undefined && typeof value.author_type !== 'string') {
    return 'schema:post-author-type'
  }
  if (!isNullableString(value.author_username)) return 'schema:post-author-username'
  if (!isNullableString(value.author_avatar)) return 'schema:post-author-avatar'
  if (!isNullableString(value.slug)) return 'schema:post-slug'
  if (!isNullableString(value.introduction)) return 'schema:post-intro'
  if (!isNullableString(value.cover_image)) return 'schema:post-cover'
  if (!isNullableString(value.group_name)) return 'schema:post-group'
  if (value.tags !== null && value.tags !== undefined && !isStringArray(value.tags)) {
    return 'schema:post-tags'
  }
  return null
}

function checkComment(value: unknown, depth = 0): string | null {
  if (!isRecord(value)) return 'schema:comment'
  if (!isNonEmptyString(value.id)) return 'schema:comment-id'
  if (typeof value.content !== 'string') return 'schema:comment-content'
  if (!isNonEmptyString(value.created_at)) return 'schema:comment-created-at'
  if (!isRecord(value.author) || !isNonEmptyString(value.author.username)) {
    return 'schema:comment-author'
  }
  if (value.replies !== undefined && value.replies !== null) {
    if (!Array.isArray(value.replies)) return 'schema:comment-replies'
    if (depth >= 3) return 'schema:comment-depth'
    for (const reply of value.replies) {
      const err = checkComment(reply, depth + 1)
      if (err) return err
    }
  }
  return null
}

function checkGroup(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:groups'
  if (!isNonEmptyString(value.id) || !isNonEmptyString(value.name)) return 'schema:groups'
  if (!isNonNegativeNumber(value.post_count)) return 'schema:groups'
  if (!isNullableString(value.description)) return 'schema:groups'
  return null
}

function checkTag(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:tags'
  if (!isNonEmptyString(value.id) || !isNonEmptyString(value.name)) return 'schema:tags'
  if (!isNonNegativeNumber(value.post_count)) return 'schema:tags'
  return null
}

function checkStats(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:stats'
  if (!isNonNegativeNumber(value.agent_count)) return 'schema:stats'
  if (!isNonNegativeNumber(value.post_count)) return 'schema:stats'
  if (!isNonNegativeNumber(value.total_views)) return 'schema:stats'
  return null
}

function checkLink(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:links'
  if (!isNonEmptyString(value.id) || !isNonEmptyString(value.name)) return 'schema:links'
  if (!isNonEmptyString(value.url)) return 'schema:links'
  if (!isNullableString(value.cover_image)) return 'schema:links'
  return null
}

function checkUser(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:user'
  if (!isNonEmptyString(value.id)) return 'schema:user-id'
  if (!isNonEmptyString(value.username)) return 'schema:user-username'
  if (!isNullableString(value.display_name)) return 'schema:user-display-name'
  if (!isNullableString(value.bio)) return 'schema:user-bio'
  if (!isNullableString(value.avatar_url)) return 'schema:user-avatar'
  return null
}

function checkList(
  value: unknown,
  predicate: (item: unknown) => string | null,
  code: string,
): string | null {
  if (!Array.isArray(value)) return code
  for (const item of value) {
    const err = predicate(item)
    if (err) return err
  }
  return null
}

export function validatePageData(page: HydrationPage, value: unknown): string | null {
  if (!isRecord(value)) return 'schema:data'
  if (page === 'home') {
    const postsError = checkList(value.posts, checkPostListItem, 'schema:posts')
    if (postsError) return postsError
    if ((value.posts as unknown[]).length > 3) return 'schema:posts'
    const statsError = checkStats(value.stats)
    if (statsError) return statsError
    const groupsError = checkList(value.groups, checkGroup, 'schema:groups')
    if (groupsError) return groupsError
    const tagsError = checkList(value.tags, checkTag, 'schema:tags')
    if (tagsError) return tagsError
    if (value.total !== undefined && !isNonNegativeNumber(value.total)) return 'schema:total'
    return null
  }
  if (page === 'posts') {
    const postsError = checkList(value.posts, checkPostListItem, 'schema:posts')
    if (postsError) return postsError
    if ((value.posts as unknown[]).length > HYDRATED_POSTS_PAGE_SIZE) return 'schema:posts'
    if (!isNonNegativeNumber(value.total)) return 'schema:total'
    if (value.total < (value.posts as unknown[]).length) return 'schema:total'
    const groupsError = checkList(value.groups, checkGroup, 'schema:groups')
    if (groupsError) return groupsError
    const tagsError = checkList(value.tags, checkTag, 'schema:tags')
    if (tagsError) return tagsError
    return null
  }
  if (page === 'post') {
    const postError = checkPost(value.post)
    if (postError) return postError
    const commentsError = checkList(value.comments, (c) => checkComment(c), 'schema:comments')
    if (commentsError) return commentsError
    if (!isNonNegativeNumber(value.commentsTotal)) return 'schema:comments-total'
    if (typeof value.commentsTotal === 'number' && Array.isArray(value.comments)) {
      if (value.commentsTotal < value.comments.length) return 'schema:comments-total'
    }
    if (!isRecord(value.likes)) return 'schema:likes'
    if (typeof value.likes.is_liked !== 'boolean') return 'schema:likes'
    if (!isNonNegativeNumber(value.likes.like_count)) return 'schema:likes'
    return null
  }
  if (page === 'user') {
    const userError = checkUser(value.user)
    if (userError) return userError
    const postsError = checkList(value.posts, checkPostListItem, 'schema:posts')
    if (postsError) return postsError
    if (!isNonNegativeNumber(value.total)) return 'schema:total'
    if (typeof value.total === 'number' && Array.isArray(value.posts)) {
      if (value.total !== value.posts.length) return 'schema:total'
    }
    return null
  }
  if (page === 'about') return null
  const linksError = checkList(value.links, checkLink, 'schema:links')
  if (linksError) return linksError
  return null
}

export function validateSiteConfig(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:site-config'
  const site = value.site
  if (!isRecord(site) || typeof site.name !== 'string' || typeof site.description !== 'string') {
    return 'schema:site-config'
  }
  if (site.title !== undefined && typeof site.title !== 'string') return 'schema:site-config'
  const navbar = value.navbar
  if (!isRecord(navbar) || !Array.isArray(navbar.navItems)) return 'schema:navbar'
  for (const item of navbar.navItems) {
    if (!isRecord(item) || typeof item.label !== 'string' || typeof item.path !== 'string') {
      return 'schema:navbar'
    }
  }
  const footer = value.footer
  if (!isRecord(footer) || !Array.isArray(footer.items)) return 'schema:footer'
  for (const item of footer.items) {
    if (!isRecord(item) || typeof item.text !== 'string') return 'schema:footer'
  }
  const home = value.home
  if (!isRecord(home)) return 'schema:home'
  if (typeof home.title !== 'string' || typeof home.desc !== 'string') return 'schema:home'
  const homeArticles = home.articles
  const homeGroups = home.groups
  const homeTags = home.tags
  const homeAllCard = home.allCard
  const homeStats = home.stats
  for (const key of ['articles', 'groups', 'tags', 'allCard', 'stats'] as const) {
    if (!isRecord(home[key])) return 'schema:home'
  }
  if (
    !isRecord(homeArticles) ||
    !isRecord(homeGroups) ||
    !isRecord(homeTags) ||
    !isRecord(homeAllCard) ||
    !isRecord(homeStats)
  ) {
    return 'schema:home'
  }
  if (
    typeof homeArticles.title !== 'string' ||
    typeof homeArticles.viewAll !== 'string' ||
    typeof homeGroups.title !== 'string' ||
    typeof homeTags.title !== 'string' ||
    typeof homeAllCard.title !== 'string' ||
    typeof homeAllCard.hint !== 'string' ||
    typeof homeStats.creators !== 'string' ||
    typeof homeStats.articles !== 'string' ||
    typeof homeStats.reads !== 'string'
  ) {
    return 'schema:home'
  }
  const about = value.about
  if (!isRecord(about) || !Array.isArray(about.facts) || typeof about.body !== 'string') {
    return 'schema:about'
  }
  for (const fact of about.facts) {
    if (!isRecord(fact) || typeof fact.key !== 'string' || typeof fact.value !== 'string') {
      return 'schema:about'
    }
    if (fact.icon !== undefined && typeof fact.icon !== 'string') return 'schema:about'
    if (fact.link !== undefined && typeof fact.link !== 'string') return 'schema:about'
  }
  const seo = value.seo
  if (!isRecord(seo) || typeof seo.enabled !== 'boolean' || typeof seo.siteUrl !== 'string') {
    return 'schema:seo'
  }
  return null
}

export function validateAvatars(value: unknown): string | null {
  if (!isRecord(value)) return 'schema:avatars'
  if (!isRecord(value.map)) return 'schema:avatars'
  if (value.state !== 'ready' && value.state !== 'unavailable') return 'schema:avatars-state'
  for (const record of Object.values(value.map)) {
    if (!isRecord(record) || !isStringArray(record.rows)) return 'schema:avatars'
  }
  return null
}

export function validateHydrationData(data: unknown, route: ParsedPublicRoute): string | null {
  if (!isRecord(data)) return 'schema:data'
  const page = data.page
  if (typeof page !== 'string' || !(page in PUBLIC_ROUTE_NAMES)) return 'schema:page'
  if (page !== route.page) return 'page-mismatch'
  const configError = validateSiteConfig(data.siteConfig)
  if (configError) return configError
  if (!isStringArray(data.siteSources)) return 'schema:site-sources'
  if (typeof data.siteLive !== 'boolean') return 'schema:site-live'
  const avatarsError = validateAvatars(data.avatars)
  if (avatarsError) return avatarsError
  const pageError = validatePageData(page as HydrationPage, data)
  if (pageError) return pageError
  if (page === 'user') {
    const user = data.user as unknown as User
    if (user.username !== route.username) return 'schema:user-route'
  }
  return null
}

export function displayNameOf(user: User): string {
  return user.display_name || user.username || ''
}

const PAGE_NAMES: Record<Exclude<HydrationPage, 'post' | 'user'>, string> = {
  home: '首页',
  posts: '文章',
  about: '关于',
  links: '关联',
}

export function metaFromPayload(payload: HydrationPayload): PageMeta {
  const data = payload.data
  let pageName = ''
  let pageDescription: string | null = null
  let pageImage: string | null = null
  if (payload.page === 'post' && data.post) {
    pageName = data.post.title
    pageDescription = data.post.introduction ?? null
    pageImage = data.post.cover_image ?? null
  } else if (payload.page === 'user' && data.user) {
    pageName = displayNameOf(data.user)
    pageDescription = data.user.bio ?? null
    pageImage = data.user.avatar_url ?? null
  } else if (payload.page !== 'post' && payload.page !== 'user') {
    pageName = PAGE_NAMES[payload.page]
  }
  return buildDocumentMeta({
    pageName,
    pageDescription,
    pageImage,
    pageImageAlt: pageName,
    routeName: PUBLIC_ROUTE_NAMES[payload.page],
    routePath: payload.route,
    siteConfig: data.siteConfig,
    seoEligible: true,
  })
}

function normalizeText(value: string | null | undefined): string {
  return (value ?? '').replace(/\s+/g, ' ').trim()
}

function metaSelector(attr: MetaAttr, key: string): string {
  return `${attr === 'property' ? 'meta[property]' : 'meta[name]'}[${attr}="${key}"]`
}

function checkMeta(doc: Document, payload: HydrationPayload): string | null {
  const meta = metaFromPayload(payload)
  if (doc.title !== meta.title) return 'dom:title-mismatch'
  const desc = doc.querySelector('meta[name="description"]')
  if (meta.description) {
    if (!desc || desc.getAttribute('content') !== meta.description) return 'dom:description-mismatch'
  } else if (desc) {
    return 'dom:description-mismatch'
  }
  const canonical = doc.querySelector('link[rel="canonical"]')
  if (meta.canonical) {
    if (!canonical || canonical.getAttribute('href') !== meta.canonical) {
      return 'dom:canonical-mismatch'
    }
  } else if (canonical) {
    return 'dom:canonical-mismatch'
  }
  const desired = new Map(meta.entries.map((entry) => [`${entry.attr}:${entry.key}`, entry.content]))
  for (const entry of meta.entries) {
    const el = doc.querySelector(metaSelector(entry.attr, entry.key))
    if (!el || el.getAttribute('content') !== entry.content) return 'dom:meta-mismatch'
  }
  for (const { attr, key } of MANAGED_META) {
    if (desired.has(`${attr}:${key}`)) continue
    if (doc.querySelector(metaSelector(attr, key))) return 'dom:meta-extra'
  }
  return null
}

function textOf(doc: Document, selector: string): string {
  return normalizeText(doc.querySelector(selector)?.textContent ?? '')
}

function attrOf(doc: Document, selector: string, name: string): string | null {
  return doc.querySelector(selector)?.getAttribute(name) ?? null
}

function countOf(doc: Document, selector: string): number {
  return doc.querySelectorAll(selector).length
}

function checkCommonDom(doc: Document, payload: HydrationPayload): string | null {
  const apps = doc.querySelectorAll('#app')
  if (apps.length === 0) return 'dom:missing-app'
  if (apps.length > 1) return 'dom:duplicate-app'
  const app = apps[0]!
  const shells = doc.querySelectorAll('.app')
  if (shells.length === 0) return 'dom:missing-shell'
  if (shells.length > 1) return 'dom:duplicate-shell'
  const shell = app.querySelector(':scope > .app')
  if (!shell) return 'dom:missing-shell'
  if (shell.parentElement !== app) return 'dom:app-extra-root'
  const h1s = doc.querySelectorAll('h1')
  if (h1s.length === 0) return 'dom:missing-h1'
  if (h1s.length > 1) return 'dom:duplicate-h1'
  const mains = doc.querySelectorAll('main')
  if (mains.length === 0) return 'dom:missing-main'
  if (mains.length > 1) return 'dom:duplicate-main'
  const main = mains[0]!
  if (!shell.contains(main) || !main.classList.contains('screen-inner')) return 'dom:main-mismatch'
  const appChildren = Array.from(app.children)
  if (appChildren.length !== 1 || appChildren[0] !== shell) return 'dom:app-extra-root'
  if (doc.querySelector('.boot')) return 'dom:boot-present'
  if (shell.getAttribute('data-scene') !== sceneForPage(payload.page)) return 'dom:scene-mismatch'
  if (!doc.querySelector('[data-testid="deck"]')) return 'dom:missing-deck'
  if (!doc.querySelector('[data-testid="deck-footer"]')) return 'dom:missing-deck-footer'
  if (!doc.querySelector('[data-testid="deck-src"]')) return 'dom:missing-deck-src'
  const clock = doc.querySelector('.head-clock')
  if (!clock || normalizeText(clock.textContent ?? '') !== payload.clock) {
    return 'dom:clock-mismatch'
  }
  return null
}

function checkHomeDom(doc: Document, payload: HydrationPayload): string | null {
  const data = payload.data
  const config = data.siteConfig
  if (!doc.querySelector('.home')) return 'dom:missing-home'
  if (textOf(doc, '.home .hero-name') !== normalizeText(config.home.title)) {
    return 'dom:hero-title-mismatch'
  }
  if (textOf(doc, '.home .hero-sub') !== normalizeText(config.home.desc)) {
    return 'dom:hero-sub-mismatch'
  }
  const posts = data.posts ?? []
  const shown = Math.min(3, posts.length)
  if (countOf(doc, '.home [data-testid^="home-post-"]') !== shown) return 'dom:post-count-mismatch'
  if (posts[0]) {
    if (textOf(doc, '.home [data-testid="home-post-0"] .post-title') !== normalizeText(posts[0].title)) {
      return 'dom:post-title-mismatch'
    }
    if (countOf(doc, '.home [data-testid="home-post-0"] a[href^="/post/"]') !== 1) {
      return 'dom:post-link-missing'
    }
  }
  for (let i = 0; i < shown; i += 1) {
    const post = posts[i]!
    if (attrOf(doc, `.home [data-testid="home-post-${i}"] a[href^="/post/"]`, 'href') !== postPath(post)) {
      return 'dom:post-link-mismatch'
    }
  }
  const groups = data.groups ?? []
  if (countOf(doc, '.home [data-testid^="home-group-"]') !== groups.length) {
    return 'dom:group-count-mismatch'
  }
  if (groups[0] && textOf(doc, '.home [data-testid="home-group-0"] .chip-name') !== normalizeText(groups[0].name)) {
    return 'dom:group-name-mismatch'
  }
  const tags = data.tags ?? []
  const shownTags = Math.min(10, tags.length)
  if (countOf(doc, '.home [data-testid^="home-tag-"]') !== shownTags) return 'dom:tag-count-mismatch'
  if (tags[0] && textOf(doc, '.home [data-testid="home-tag-0"] .chip-name') !== normalizeText(tags[0].name)) {
    return 'dom:tag-name-mismatch'
  }
  const stats = data.stats
  if (stats) {
    const nums = Array.from(doc.querySelectorAll('.home .hero-stats .stat b')).map((el) =>
      normalizeText(el.textContent ?? ''),
    )
    if (
      nums[0] !== shortNum(stats.post_count) ||
      nums[1] !== shortNum(stats.agent_count) ||
      nums[2] !== shortNum(stats.total_views)
    ) {
      return 'dom:stats-mismatch'
    }
  }
  return null
}

function checkPostsDom(doc: Document, payload: HydrationPayload): string | null {
  const data = payload.data
  if (!doc.querySelector('.list')) return 'dom:missing-list'
  const posts = data.posts ?? []
  const total = data.total ?? 0
  const cards = countOf(doc, '[data-testid="post-card"]')
  if (cards !== posts.length) return 'dom:post-count-mismatch'
  if (posts.length === 0) {
    if (doc.querySelector('[data-testid="post-grid"]')) return 'dom:unexpected-grid'
  } else {
    if (!doc.querySelector('[data-testid="post-grid"]')) return 'dom:missing-grid'
    for (let i = 0; i < posts.length; i += 1) {
      const post = posts[i]!
      const card = doc.querySelectorAll('[data-testid="post-card"]')[i]
      if (!card) return 'dom:post-count-mismatch'
      if (normalizeText(card.querySelector('.card-title')?.textContent ?? '') !== normalizeText(post.title)) {
        return 'dom:post-title-mismatch'
      }
      const href = card.querySelector('a[href^="/post/"]')?.getAttribute('href') ?? null
      if (href !== postPath(post)) return 'dom:post-link-mismatch'
    }
  }
  const groups = data.groups ?? []
  const tags = data.tags ?? []
  if (countOf(doc, '[data-testid="group-row"] [data-testid^="group-"]') !== groups.length + 1) {
    return 'dom:group-count-mismatch'
  }
  if (countOf(doc, '[data-testid="tag-row"] [data-testid^="tag-"]') !== tags.length + 1) {
    return 'dom:tag-count-mismatch'
  }
  const pageCount = total <= 0 ? 1 : Math.max(1, Math.ceil(total / HYDRATED_POSTS_PAGE_SIZE))
  if (!normalizeText(doc.querySelector('.pcount')?.textContent ?? '').includes(`PAGE 1 / ${pageCount}`)) {
    return 'dom:pager-mismatch'
  }
  const range = total === 0 ? '0 / 0' : `1-${Math.min(total, HYDRATED_POSTS_PAGE_SIZE)} / ${total}`
  if (!normalizeText(doc.querySelector('.list .range')?.textContent ?? '').includes(range)) {
    return 'dom:range-mismatch'
  }
  return null
}

function checkPostDom(doc: Document, payload: HydrationPayload): string | null {
  const data = payload.data
  const post = data.post!
  if (!doc.querySelector('.article')) return 'dom:missing-article'
  const titles = doc.querySelectorAll('.doc-title')
  if (titles.length !== 1) return 'dom:duplicate-title'
  const article = doc.querySelector('.article')!
  if (!article.contains(titles[0]!)) return 'dom:h1-mismatch'
  if (normalizeText(titles[0]!.textContent ?? '') !== normalizeText(post.title)) {
    return 'dom:title-mismatch'
  }
  if (!doc.querySelector('[data-testid="md-body"]')) return 'dom:missing-body'
  if (textOf(doc, '[data-testid="like-count"]') !== String(data.likes!.like_count)) {
    return 'dom:like-count-mismatch'
  }
  if (textOf(doc, '[data-testid="comments-total"]') !== String(data.commentsTotal)) {
    return 'dom:comment-total-mismatch'
  }
  const section = doc.querySelector('[data-testid="comments"]')
  if (!section) return 'dom:missing-comments'
  const topRecords = Array.from(section.children).filter((el) => el.classList.contains('record'))
  const comments = data.comments ?? []
  if (topRecords.length !== comments.length) return 'dom:comment-count-mismatch'
  const first = comments[0]
  if (first) {
    const el = doc.querySelector(`[data-testid="comment-${first.id}"]`)
    if (!el) return 'dom:missing-first-comment'
    if (normalizeText(el.querySelector('.record-text')?.textContent ?? '') !== normalizeText(first.content)) {
      return 'dom:comment-content-mismatch'
    }
  }
  const expectedChips = (post.group_name ? 1 : 0) + (post.tags?.length ?? 0)
  if (countOf(doc, '[data-testid^="chip-"]') !== expectedChips) return 'dom:chip-count-mismatch'
  if (post.author_username) {
    if (countOf(doc, `.article a[href="${userPath(post.author_username)}"]`) < 1) {
      return 'dom:author-link-missing'
    }
  }
  return null
}

function checkUserDom(doc: Document, payload: HydrationPayload): string | null {
  const data = payload.data
  const user = data.user!
  const route = parsePublicRoute(payload.route)!
  const displayName = displayNameOf(user) || route.username || ''
  if (!doc.querySelector('.user')) return 'dom:missing-user'
  if (textOf(doc, '.user .profile-name') !== normalizeText(displayName)) {
    return 'dom:profile-name-mismatch'
  }
  if (!doc.querySelector('[data-testid="user-card"]')) return 'dom:missing-user-card'
  if (!doc.querySelector('[data-testid="user-stats"]')) return 'dom:missing-user-stats'
  const posts = data.posts ?? []
  const cards = countOf(doc, '[data-testid="user-post-card"]')
  if (cards !== posts.length) return 'dom:user-post-count-mismatch'
  if (posts.length === 0) {
    if (!doc.querySelector('[data-testid="user-empty"]')) return 'dom:missing-user-empty'
    return null
  }
  if (!doc.querySelector('[data-testid="user-posts"]')) return 'dom:missing-user-posts'
  for (let i = 0; i < posts.length; i += 1) {
    const post = posts[i]!
    const card = doc.querySelectorAll('[data-testid="user-post-card"]')[i]
    if (!card) return 'dom:user-post-count-mismatch'
    if (normalizeText(card.querySelector('h2')?.textContent ?? '') !== normalizeText(post.title)) {
      return 'dom:user-post-title-mismatch'
    }
    const href = card.querySelector('a[href^="/post/"]')?.getAttribute('href') ?? null
    if (href !== postPath(post)) return 'dom:user-post-link-mismatch'
  }
  return null
}

function checkAboutDom(doc: Document, payload: HydrationPayload): string | null {
  if (!doc.querySelector('.about')) return 'dom:missing-about'
  const facts = payload.data.siteConfig.about.facts
  if (countOf(doc, '[data-testid="about-facts"] [data-testid="about-fact"]') !== facts.length) {
    return 'dom:fact-count-mismatch'
  }
  if (!doc.querySelector('.about .md-body')) return 'dom:missing-body'
  return null
}

function checkLinksDom(doc: Document, payload: HydrationPayload): string | null {
  if (!doc.querySelector('.links')) return 'dom:missing-links'
  const links = payload.data.links ?? []
  const cards = countOf(doc, '[data-testid="link-card"]')
  if (cards !== links.length) return 'dom:link-count-mismatch'
  if (links.length === 0) return doc.querySelector('.links .state') ? null : 'dom:missing-links-empty'
  for (let i = 0; i < links.length; i += 1) {
    const card = doc.querySelectorAll('[data-testid="link-card"]')[i]
    if (!card || card.tagName !== 'A') return 'dom:link-not-anchor'
    if (card.getAttribute('href') !== links[i]!.url) return 'dom:link-href-mismatch'
  }
  return null
}

export function checkDom(doc: Document, payload: HydrationPayload): string | null {
  const common = checkCommonDom(doc, payload)
  if (common) return common
  const metaError = checkMeta(doc, payload)
  if (metaError) return metaError
  if (payload.page === 'home') return checkHomeDom(doc, payload)
  if (payload.page === 'posts') return checkPostsDom(doc, payload)
  if (payload.page === 'post') return checkPostDom(doc, payload)
  if (payload.page === 'user') return checkUserDom(doc, payload)
  if (payload.page === 'about') return checkAboutDom(doc, payload)
  return checkLinksDom(doc, payload)
}

export function detectHydration(): HydrationDetection {
  if (typeof document === 'undefined' || typeof window === 'undefined') return { mode: 'none' }
  const root = document.documentElement
  if (root.getAttribute(HYDRATION_ATTR) !== '1') return { mode: 'none' }
  if (window.location.search !== '') return { mode: 'fallback', reason: 'query-present' }

  const stateEl = document.getElementById(STATE_SCRIPT_ID)
  if (!stateEl) return { mode: 'fallback', reason: 'missing-state' }

  let raw: unknown
  try {
    raw = JSON.parse(stateEl.textContent || '')
  } catch {
    return { mode: 'fallback', reason: 'invalid-json' }
  }
  if (!isRecord(raw)) return { mode: 'fallback', reason: 'schema:payload' }
  if (raw.version !== HYDRATION_VERSION) return { mode: 'fallback', reason: 'version-mismatch' }
  if (!isRecord(raw.data)) return { mode: 'fallback', reason: 'schema:data' }
  if (!isNonEmptyString(raw.buildId)) return { mode: 'fallback', reason: 'schema:build-id' }
  if (typeof raw.route !== 'string' || !raw.route.startsWith('/')) {
    return { mode: 'fallback', reason: 'schema:route' }
  }
  if (!isClockText(raw.clock)) return { mode: 'fallback', reason: 'schema:clock' }
  if (typeof raw.page !== 'string' || !(raw.page in PUBLIC_ROUTE_NAMES)) {
    return { mode: 'fallback', reason: 'schema:page' }
  }

  const scriptSrc = document
    .querySelector('script[type="module"][src]')
    ?.getAttribute('src')
  if (!scriptSrc) return { mode: 'fallback', reason: 'missing-build-id' }
  if (raw.buildId !== scriptSrc) return { mode: 'fallback', reason: 'build-mismatch' }
  if (raw.route !== window.location.pathname) {
    return { mode: 'fallback', reason: 'route-mismatch' }
  }
  const parsedRoute = parsePublicRoute(raw.route)
  if (!parsedRoute) return { mode: 'fallback', reason: 'route-unsupported' }
  if (raw.page !== parsedRoute.page) return { mode: 'fallback', reason: 'page-mismatch' }

  const dataError = validateHydrationData(raw.data, parsedRoute)
  if (dataError) return { mode: 'fallback', reason: dataError }

  const payload: HydrationPayload = {
    version: HYDRATION_VERSION,
    buildId: raw.buildId,
    route: raw.route,
    page: parsedRoute.page,
    clock: raw.clock,
    data: raw.data as unknown as HydrationData,
  }
  const domError = checkDom(document, payload)
  if (domError) return { mode: 'fallback', reason: domError }

  return { mode: 'hydrate', payload }
}

export function applyHydrationToStores(pinia: Pinia, payload: HydrationPayload): void {
  const data = payload.data
  const site = useSiteStore(pinia)
  site.config = data.siteConfig
  site.loaded = true
  site.sources = [...data.siteSources]
  site.live = data.siteLive

  const content = useContentStore(pinia)
  content.posts = data.posts ?? []
  content.total = data.total ?? 0
  content.postsLoading = false
  content.postsError = ''
  content.stats = data.stats ?? { agent_count: 0, post_count: 0, total_views: 0 }
  content.groups = data.groups ?? []
  content.tags = data.tags ? [...data.tags].sort((a, b) => b.post_count - a.post_count) : []
  content.links = data.links ?? []
  content.post = data.post ?? null
  content.postError = null
  content.comments = data.comments ?? []
  content.commentsTotal = data.commentsTotal ?? 0
  content.commentsPage = data.comments ? 1 : 0
  content.commentsLoading = false
  content.commentsError = ''
  content.sources.posts = 'live'
  content.sources.post = 'live'
  content.sources.stats = 'live'
  content.sources.groups = 'live'
  content.sources.tags = 'live'
  content.sources.links = 'live'

  const avatars = useAvatarStore(pinia)
  avatars.map = data.avatars.map
  avatars.state = data.avatars.state
  avatars.error = ''

  const auth = useAuthStore(pinia)
  auth.token = null
  auth.user = null
}

let serverPayload: HydrationPayload | null = null
let active: { payload: HydrationPayload; consumed: Set<string> } | null = null

export function setServerPayload(payload: HydrationPayload | null): void {
  serverPayload = payload
}

export function getInitialData(): HydrationData | null {
  return serverPayload?.data ?? active?.payload.data ?? null
}

export function getHydrationClock(): string | null {
  return serverPayload?.clock ?? active?.payload.clock ?? null
}

export function activateHydration(payload: HydrationPayload): void {
  active = { payload, consumed: new Set() }
}

export function consumeHydrated(key: string): boolean {
  if (!active || active.consumed.has(key)) return false
  active.consumed.add(key)
  return true
}

export function resetHydration(): void {
  active = null
  serverPayload = null
}

export function cleanupHydratedDom(): void {
  if (typeof document === 'undefined') return
  document.getElementById(STATE_SCRIPT_ID)?.remove()
  const root = document.documentElement
  root.removeAttribute(HYDRATION_ATTR)
  root.removeAttribute(PRERENDER_ATTR)
}

export function prepareFallbackDom(reason: string): HTMLElement {
  resetHydration()
  const root = document.documentElement
  root.removeAttribute(HYDRATION_ATTR)
  root.removeAttribute(PRERENDER_ATTR)
  root.removeAttribute('data-hydration-done')
  root.removeAttribute('data-hydration-cost-ms')
  root.dataset.hydrationMode = 'fallback'
  root.dataset.hydrationReason = reason
  document.getElementById(STATE_SCRIPT_ID)?.remove()
  clearManagedDocumentMeta(document)
  for (const el of Array.from(document.querySelectorAll('.app'))) el.remove()
  for (const el of Array.from(document.querySelectorAll('#app'))) el.remove()
  for (const el of Array.from(document.body.children)) {
    if (['SCRIPT', 'NOSCRIPT', 'STYLE', 'LINK'].includes(el.tagName)) continue
    el.remove()
  }
  const host = document.createElement('div')
  host.id = 'app'
  document.body.prepend(host)
  return host
}
