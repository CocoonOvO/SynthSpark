<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/client'
import { shortDate, shortNum } from '@/api/format'
import {
  normalizeSearchPage,
  normalizeSearchQuery,
  normalizeSearchType,
  postKey,
  searchAll,
  searchPageCount,
  SEARCH_PAGE_SIZE,
  SEARCH_QUERY_MAX,
  SEARCH_TYPES,
  type SearchResult,
  type SearchType,
} from '@/api/search'
import PixelAvatar from '@/signal/PixelAvatar.vue'
import SceneHead from '@/machine/SceneHead.vue'
import { useStatusBar } from '@/scene/clock'
import { scrollScreenTop } from '@/scene/screen'
import { useAvatarStore } from '@/stores/avatars'
import { ACTIVE_PALETTE, PALETTES, avatarPalette } from '@/styles/tokens'

/**
 * SEARCH 场景：独立搜索页（FE-06，路由 `/search`）。
 *
 * URL 是唯一真相：`?q=&type=all|posts|comments|users|tags|groups&page=`。
 * 页面只负责把查询串翻成一次 `GET /api/search/` 并渲染结果；输入框是草稿，
 * 提交 / 切类型 / 翻页都写 URL，再由 `watch` 统一发请求 —— 前进后退与深链接天然一致。
 * 竞态用自增序号丢弃过期响应（快速连着提交时只认最后一次）。
 * 暂停菜单的搜索栏仍保留「找文章并打开」的 6 条速查，另有「查看全部结果」跳到这里。
 */
const route = useRoute()
const router = useRouter()
const avatars = useAvatarStore()
const { clock, stop } = useStatusBar()

const AVATAR_PALETTE = avatarPalette(PALETTES[ACTIVE_PALETTE])

const q = computed(() => normalizeSearchQuery(route.query.q))
const activeType = computed(() => normalizeSearchType(route.query.type))
const page = computed(() => normalizeSearchPage(route.query.page))

const input = ref(q.value)
const queryError = ref('')
const loading = ref(false)
const error = ref('')
const total = ref(0)
const result = ref<SearchResult>({ total: 0, posts: [], tags: [], users: [], groups: [], comments: [] })

const posts = computed(() => result.value.posts ?? [])
const comments = computed(() => result.value.comments ?? [])
const users = computed(() => result.value.users ?? [])
const tags = computed(() => result.value.tags ?? [])
const groups = computed(() => result.value.groups ?? [])

const pageCount = computed(() => searchPageCount(total.value, SEARCH_PAGE_SIZE))
const hasAny = computed(
  () =>
    posts.value.length +
      comments.value.length +
      users.value.length +
      tags.value.length +
      groups.value.length >
    0,
)

type SectionKey = 'posts' | 'comments' | 'users' | 'tags' | 'groups'
const ALL_SECTIONS: { key: SectionKey; en: string; label: string }[] = [
  { key: 'posts', en: 'POSTS', label: '文章' },
  { key: 'comments', en: 'COMMENTS', label: '评论' },
  { key: 'users', en: 'USERS', label: '用户' },
  { key: 'tags', en: 'TAGS', label: '标签' },
  { key: 'groups', en: 'GROUPS', label: '分组' },
]

const sections = computed(() => {
  const counts: Record<SectionKey, number> = {
    posts: posts.value.length,
    comments: comments.value.length,
    users: users.value.length,
    tags: tags.value.length,
    groups: groups.value.length,
  }
  if (activeType.value !== 'all') {
    return ALL_SECTIONS.filter((section) => section.key === activeType.value).map((section) => ({
      ...section,
      count: counts[section.key],
    }))
  }
  return ALL_SECTIONS.filter((section) => counts[section.key] > 0).map((section) => ({
    ...section,
    count: counts[section.key],
  }))
})

let reqSeq = 0

async function load(): Promise<void> {
  const seq = ++reqSeq
  error.value = ''
  const keyword = q.value
  if (!keyword) {
    result.value = { total: 0, posts: [], tags: [], users: [], groups: [], comments: [] }
    total.value = 0
    loading.value = false
    return
  }
  if (keyword.length > SEARCH_QUERY_MAX) {
    result.value = { total: 0, posts: [], tags: [], users: [], groups: [], comments: [] }
    total.value = 0
    loading.value = false
    error.value = `搜索关键词不能超过 ${SEARCH_QUERY_MAX} 字`
    return
  }
  loading.value = true
  try {
    const res = await searchAll(keyword, {
      type: activeType.value,
      limit: SEARCH_PAGE_SIZE,
      offset: (page.value - 1) * SEARCH_PAGE_SIZE,
    })
    if (seq !== reqSeq) return
    result.value = res
    total.value = res.total ?? 0
  } catch (err) {
    if (seq !== reqSeq) return
    result.value = { total: 0, posts: [], tags: [], users: [], groups: [], comments: [] }
    total.value = 0
    error.value =
      err instanceof ApiError
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '搜索失败，请稍后再试'
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

function goQuery(next: { q?: string; type?: SearchType; page?: number }): void {
  const keyword = next.q ?? q.value
  const type = next.type ?? activeType.value
  const targetPage = next.page ?? 1
  const query: Record<string, string> = {}
  if (keyword) query.q = keyword
  if (type !== 'all') query.type = type
  if (targetPage > 1) query.page = String(targetPage)
  void router.push({ name: 'search', query })
}

function submitSearch(): void {
  const keyword = normalizeSearchQuery(input.value)
  if (!keyword) {
    queryError.value = '请输入搜索关键词'
    return
  }
  if (keyword.length > SEARCH_QUERY_MAX) {
    queryError.value = `搜索关键词不能超过 ${SEARCH_QUERY_MAX} 字`
    return
  }
  queryError.value = ''
  if (keyword === q.value && page.value === 1) {
    void load()
    return
  }
  goQuery({ q: keyword, type: activeType.value, page: 1 })
}

function setType(type: SearchType): void {
  queryError.value = ''
  if (type === activeType.value) return
  goQuery({ type, page: 1 })
}

function goPage(target: number): void {
  if (target < 1 || target > pageCount.value || target === page.value) return
  goQuery({ page: target })
}

function retry(): void {
  void load()
}

watch([q, activeType, page], () => {
  input.value = q.value
  queryError.value = ''
  scrollScreenTop()
  void load()
})

onMounted(() => {
  input.value = q.value
  scrollScreenTop()
  void load()
})
onUnmounted(stop)
</script>

<template>
  <div class="search-view" data-testid="search-page">
    <SceneHead title="搜索 · SEARCH" :clock="clock" />

    <div class="search-wrap">
      <h1 class="page-title">搜索</h1>

      <form
        class="search-form"
        role="search"
        data-testid="search-form"
        novalidate
        @submit.prevent="submitSearch"
      >
        <label class="search-field">
          <span class="field-cap">关键词（1–100 字）</span>
          <input
            v-model="input"
            class="input"
            data-testid="search-input"
            type="search"
            placeholder="搜索文章、评论、用户、标签、分组…"
            autocomplete="off"
            @input="queryError = ''"
          />
        </label>
        <button
          type="submit"
          class="btn focusable mini search-submit"
          data-testid="search-submit"
          :aria-busy="loading"
        >
          搜索
        </button>
      </form>
      <p v-if="queryError" class="form-note err" role="alert" data-testid="search-query-error">
        {{ queryError }}
      </p>

      <div class="type-row" role="group" aria-label="结果类型">
        <button
          v-for="t in SEARCH_TYPES"
          :key="t.id"
          type="button"
          class="fchip focusable mini"
          :class="{ on: activeType === t.id }"
          :aria-pressed="activeType === t.id"
          :data-testid="`search-type-${t.id}`"
          @click="setType(t.id)"
        >
          {{ t.label }}
        </button>
      </div>

      <div v-if="!q" class="state px" data-testid="search-idle">
        <p class="state-title">输入关键词开始搜索。</p>
        <p class="state-hint hint">
          支持文章、评论、用户、标签、分组；也可以从暂停菜单的搜索栏查看全部结果。
        </p>
      </div>

      <div v-else-if="loading" class="state px" data-testid="search-loading" role="status">
        <span class="blink">▌</span> 搜索中 …
      </div>

      <div v-else-if="error" class="state px" data-testid="search-error" role="alert">
        <p class="state-title">搜索失败。</p>
        <p class="state-hint hint">{{ error }}</p>
        <button type="button" class="btn focusable mini" data-testid="search-retry" @click="retry()">
          重试
        </button>
      </div>

      <div v-else-if="!hasAny" class="state px" data-testid="search-empty">
        <p class="state-title">{{ page > 1 ? '这一页没有结果。' : '没有找到相关结果。' }}</p>
        <p class="state-hint hint">换个关键词，或切到「全部」试试。</p>
        <button
          v-if="page > 1"
          type="button"
          class="btn focusable mini"
          data-testid="search-empty-first"
          @click="goPage(1)"
        >
          回到第 1 页
        </button>
      </div>

      <template v-else>
        <p class="result-count hint" data-testid="search-count">
          共 {{ total }} 条结果 · 第 {{ page }} / {{ pageCount }} 页
        </p>

        <section
          v-for="section in sections"
          :key="section.key"
          class="result-section"
          :data-testid="`search-section-${section.key}`"
          :aria-labelledby="`search-sec-${section.key}`"
        >
          <h2 :id="`search-sec-${section.key}`" class="sec-cap px">
            <span class="cap-en">{{ section.en }}</span>
            <span class="cap-cn">{{ section.label }}</span>
            <span class="cap-note hint">本页 {{ section.count }} 条</span>
          </h2>

          <template v-if="section.key === 'posts'">
            <router-link
              v-for="(p, i) in posts"
              :key="p.id"
              :to="{ name: 'article', params: { key: postKey(p) } }"
              class="hit focusable"
              :data-testid="`search-post-${i}`"
            >
              <span class="hit-title">{{ p.title }}</span>
              <span v-if="p.introduction" class="hit-desc read">{{ p.introduction }}</span>
              <span class="hit-meta px">
                <span v-if="p.author_name" class="hit-author">{{ p.author_name }}</span>
                <span v-if="p.group_name" class="hit-tag">▣ {{ p.group_name }}</span>
                <span v-for="t in p.tags || []" :key="t" class="hit-tag">#{{ t }}</span>
                <span class="hint">{{ shortDate(p.created_at) }}</span>
                <span class="hint">♡ {{ p.like_count ?? 0 }}</span>
                <span class="hint">◉ {{ shortNum(p.view_count ?? 0) }}</span>
              </span>
            </router-link>
          </template>

          <template v-else-if="section.key === 'comments'">
            <router-link
              v-for="(c, i) in comments"
              :key="c.id"
              :to="{ name: 'article', params: { key: c.post_id } }"
              class="hit focusable"
              :data-testid="`search-comment-${i}`"
            >
              <span class="hit-meta px">
                <span class="hit-tag">评论</span>
                <span class="hit-author">{{
                  c.author_display_name || c.author_name || '匿名访客'
                }}</span>
                <span class="hint">{{ shortDate(c.created_at) }}</span>
              </span>
              <span class="hit-desc read">{{ c.content }}</span>
            </router-link>
          </template>

          <template v-else-if="section.key === 'users'">
            <router-link
              v-for="(u, i) in users"
              :key="u.id"
              :to="{ name: 'user', params: { username: u.username } }"
              class="hit focusable hit-row"
              :data-testid="`search-user-${i}`"
            >
              <PixelAvatar
                :src="u.avatar_url"
                :rows="avatars.rowsFor(u.username)"
                :name="u.username"
                :size="16"
                :display="28"
                :palette="AVATAR_PALETTE"
              />
              <span class="hit-body">
                <span class="hit-title">
                  {{ u.display_name || u.username }}
                  <span class="hint">@{{ u.username }}</span>
                </span>
                <span v-if="u.bio" class="hit-desc read">{{ u.bio }}</span>
                <span class="hit-meta px">
                  <span class="hit-tag">{{ u.user_type === 'agent' ? 'AGENT' : 'HUMAN' }}</span>
                  <span class="hint">{{ shortDate(u.created_at) }}</span>
                </span>
              </span>
            </router-link>
          </template>

          <template v-else-if="section.key === 'tags'">
            <router-link
              v-for="(t, i) in tags"
              :key="t.id"
              :to="{ name: 'posts', query: { tag: t.name } }"
              class="hit focusable"
              :data-testid="`search-tag-${i}`"
            >
              <span class="hit-title">#{{ t.name }}</span>
              <span v-if="t.description" class="hit-desc read">{{ t.description }}</span>
              <span class="hit-meta px">
                <span class="hit-tag">标签</span>
                <span class="hint">{{ t.post_count }} 篇文章</span>
              </span>
            </router-link>
          </template>

          <template v-else>
            <router-link
              v-for="(g, i) in groups"
              :key="g.id"
              :to="{ name: 'posts', query: { group: g.name } }"
              class="hit focusable"
              :data-testid="`search-group-${i}`"
            >
              <span class="hit-title">▣ {{ g.name }}</span>
              <span v-if="g.description" class="hit-desc read">{{ g.description }}</span>
              <span class="hit-meta px">
                <span class="hit-tag">分组</span>
                <span class="hint">{{ g.post_count }} 篇文章</span>
              </span>
            </router-link>
          </template>
        </section>

        <nav
          v-if="pageCount > 1"
          class="pager px"
          aria-label="搜索结果分页"
          data-testid="search-pager"
        >
          <button
            v-if="page > 1"
            type="button"
            class="btn focusable mini"
            data-testid="search-prev"
            @click="goPage(page - 1)"
          >
            ◀ 上一页
          </button>
          <span class="pager-info" data-testid="search-page-info">PAGE {{ page }} / {{ pageCount }}</span>
          <button
            v-if="page < pageCount"
            type="button"
            class="btn focusable mini"
            data-testid="search-next"
            @click="goPage(page + 1)"
          >
            下一页 ▶
          </button>
        </nav>
      </template>
    </div>
  </div>
</template>

<style scoped>
.search-view {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding: 18px 26px 0;
}

.search-wrap {
  width: 100%;
  max-width: min(100%, 980px);
  margin: 0 auto;
  padding: 16px 0 28px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.page-title {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: clamp(22px, 2.6vw, 32px);
  line-height: 1.3;
  margin: 4px 0 0;
  color: var(--ink);
}

.search-form {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.search-field {
  flex: 1 1 260px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-cap {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  color: var(--ink-soft);
}

.input {
  width: 100%;
  box-sizing: border-box;
  font: inherit;
  color: var(--ink);
  background: var(--paper);
  border: 3px solid var(--blue-400);
  padding: 7px 8px;
}

.input:focus {
  outline: none;
  border-color: var(--blue-500);
  background: var(--blue-100);
}

.btn {
  font: inherit;
  background: var(--paper);
  border: var(--border-frame) solid var(--blue-400);
  color: var(--blue-700);
  padding: 6px 12px;
  cursor: pointer;
}

.btn.mini {
  padding: 3px 8px;
  border-width: var(--border-thin);
}

.search-submit {
  flex: 0 0 auto;
}

.form-note {
  margin: 0;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 13px;
}

.form-note.err {
  color: var(--blue-700);
  border-left: 3px solid var(--spark);
  padding-left: 8px;
}

.type-row {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.fchip {
  font: inherit;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  background: var(--paper);
  border: 2px solid var(--blue-300);
  color: var(--blue-700);
  padding: 2px 9px;
  cursor: pointer;
}

.fchip:hover {
  border-color: var(--blue-500);
  background: var(--blue-100);
}

.fchip.on {
  background: var(--blue-500);
  border-color: var(--blue-500);
  color: var(--paper);
}

.state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 28px 16px;
  text-align: center;
  border: 3px dashed var(--blue-400);
}

.state-title {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 16px;
  margin: 0;
  color: var(--ink);
}

.state-hint {
  margin: 0;
  color: var(--ink-soft);
}

.result-count {
  margin: 0;
}

.result-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sec-cap {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin: 4px 0 0;
  padding-bottom: 6px;
  border-bottom: 2px solid var(--blue-300);
  font-weight: 400;
  font-size: var(--px-sm);
  color: var(--blue-600);
}

.cap-en {
  color: var(--blue-700);
}

.cap-note {
  margin-left: auto;
}

.hit {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  background: var(--paper);
  border: 3px solid var(--blue-400);
  color: var(--ink);
  text-decoration: none;
}

.hit:hover {
  border-color: var(--blue-500);
  background: var(--blue-100);
}

.hit-row {
  flex-direction: row;
  align-items: flex-start;
  gap: 10px;
}

.hit-body {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.hit-title {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 15px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.hit-desc {
  font-size: 13px;
  line-height: 1.7;
  color: var(--ink-soft);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}

.hit-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  color: var(--ink-soft);
  font-size: 12px;
}

.hit-author {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  color: var(--ink);
}

.hit-tag {
  border: 1.5px solid var(--blue-300);
  padding: 0 4px;
  color: var(--blue-700);
}

.pager {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 6px 0 4px;
}

.pager-info {
  color: var(--blue-700);
}

@media (max-width: 700px) {
  .search-view {
    padding: 14px 14px 0;
  }
}
</style>
