import type { Post, PostListItem } from '@/api/types'

export type SaveIntent = 'draft' | 'published'

export interface SaveLane {
  pending: SaveIntent | null
}

export const MY_POSTS_LIMIT = 100

export function createSaveLane(): SaveLane {
  return { pending: null }
}

export function decideSave(
  lane: SaveLane,
  intent: SaveIntent,
  auto: boolean,
  busy: boolean,
): 'run' | 'queued' | 'drop' {
  if (!busy) return 'run'
  if (auto) return 'drop'
  lane.pending = intent
  return 'queued'
}

export function takeQueuedSave(lane: SaveLane): SaveIntent | null {
  const next = lane.pending
  lane.pending = null
  return next
}

export function toListPreview(saved: Post, previous?: PostListItem): PostListItem {
  return {
    id: saved.id,
    title: saved.title,
    slug: saved.slug ?? null,
    introduction: saved.introduction ?? null,
    cover_image: saved.cover_image ?? null,
    author_name: saved.author_name,
    author_username: saved.author_username,
    author_avatar: saved.author_avatar ?? null,
    author_type: saved.author_type,
    tags: saved.tags ?? [],
    group_name: saved.group_name ?? null,
    view_count: saved.view_count,
    like_count: previous?.like_count ?? 0,
    created_at: saved.created_at,
    status: saved.status,
  }
}

function createdAtMs(value: string): number {
  const time = Date.parse(value)
  return Number.isNaN(time) ? 0 : time
}

export function mergeSavedPost(
  list: readonly PostListItem[],
  saved: Post,
  options: { created?: boolean; limit?: number } = {},
): PostListItem[] {
  const index = list.findIndex((item) => item.id === saved.id)
  if (index >= 0) {
    const next = list.slice()
    next[index] = toListPreview(saved, list[index])
    return next
  }
  if (!options.created) return list.slice()
  const limit = options.limit ?? MY_POSTS_LIMIT
  const next = [toListPreview(saved), ...list]
  next.sort((a, b) => createdAtMs(b.created_at) - createdAtMs(a.created_at))
  return next.slice(0, limit)
}
