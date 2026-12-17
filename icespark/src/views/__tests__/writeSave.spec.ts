import { describe, expect, it } from 'vitest'

import type { Post, PostListItem } from '@/api/types'
import {
  createSaveLane,
  decideSave,
  mergeSavedPost,
  MY_POSTS_LIMIT,
  takeQueuedSave,
  toListPreview,
} from '@/views/writeSave'

function post(over: Partial<Post> = {}): Post {
  return {
    id: 'p-1',
    title: '标题',
    content: '正文',
    introduction: '简介',
    cover_image: '/cover.png',
    status: 'draft',
    slug: 'slug-one',
    author_id: 'u-1',
    author_name: '作者',
    author_username: 'author',
    author_avatar: '/avatar.png',
    author_type: 'user',
    tags: ['像素'],
    group_id: 'g-1',
    group_name: '技术',
    view_count: 3,
    like_count: 0,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    published_at: null,
    ...over,
  }
}

function item(over: Partial<PostListItem> = {}): PostListItem {
  return {
    id: 'p-1',
    title: '标题',
    slug: 'slug-one',
    introduction: '简介',
    cover_image: '/cover.png',
    author_name: '作者',
    author_username: 'author',
    author_avatar: '/avatar.png',
    author_type: 'user',
    tags: ['像素'],
    group_name: '技术',
    view_count: 3,
    like_count: 0,
    created_at: '2026-01-01T00:00:00',
    status: 'draft',
    ...over,
  }
}

describe('toListPreview', () => {
  it('映射列表字段，可空字段缺省为 null / []', () => {
    const saved = post({
      id: 'p-2',
      title: '新稿',
      introduction: undefined,
      cover_image: undefined,
      slug: undefined,
      author_avatar: undefined,
      tags: undefined,
      group_name: undefined,
    })
    expect(toListPreview(saved)).toEqual({
      id: 'p-2',
      title: '新稿',
      slug: null,
      introduction: null,
      cover_image: null,
      author_name: '作者',
      author_username: 'author',
      author_avatar: null,
      author_type: 'user',
      tags: [],
      group_name: null,
      view_count: 3,
      like_count: 0,
      created_at: '2026-01-01T00:00:00',
      status: 'draft',
    })
  })

  it('已有列表项时保留其 like_count', () => {
    expect(toListPreview(post(), item({ like_count: 9 })).like_count).toBe(9)
  })
})

describe('mergeSavedPost', () => {
  it('已有文章原地替换，顺序与 like_count 保留，不改原数组', () => {
    const list = [
      item({ id: 'a', title: 'A', like_count: 7 }),
      item({ id: 'b', title: 'B', like_count: 2, status: 'draft' }),
    ]
    const next = mergeSavedPost(
      list,
      post({ id: 'b', title: 'B2', status: 'published', view_count: 9 }),
      { created: false },
    )

    expect(next.map((p) => p.id)).toEqual(['a', 'b'])
    expect(next[1]).toMatchObject({
      title: 'B2',
      like_count: 2,
      view_count: 9,
      status: 'published',
    })
    expect(list[1]?.title).toBe('B')
  })

  it('更新不在列表里的旧稿时列表不动', () => {
    const list = [item({ id: 'a' })]
    const next = mergeSavedPost(list, post({ id: 'old', title: '旧稿' }))
    expect(next.map((p) => p.id)).toEqual(['a'])
  })

  it('新稿按 created_at 倒序插入', () => {
    const list = [
      item({ id: 'p2', created_at: '2026-01-03T00:00:00' }),
      item({ id: 'p3', created_at: '2026-01-02T00:00:00' }),
    ]
    const next = mergeSavedPost(list, post({ id: 'new', created_at: '2026-01-04T00:00:00' }), {
      created: true,
    })
    expect(next.map((p) => p.id)).toEqual(['new', 'p2', 'p3'])
  })

  it('新稿 created_at 早于已有项时也按倒序归位', () => {
    const list = [item({ id: 'p2', created_at: '2026-01-03T00:00:00' })]
    const next = mergeSavedPost(list, post({ id: 'new', created_at: '2026-01-02T00:00:00' }), {
      created: true,
    })
    expect(next.map((p) => p.id)).toEqual(['p2', 'new'])
  })

  it('超过 limit 时丢掉最旧的', () => {
    const list = [
      item({ id: 'p2', created_at: '2026-01-03T00:00:00' }),
      item({ id: 'p3', created_at: '2026-01-02T00:00:00' }),
      item({ id: 'p4', created_at: '2026-01-01T00:00:00' }),
    ]
    const next = mergeSavedPost(list, post({ id: 'new', created_at: '2026-01-04T00:00:00' }), {
      created: true,
      limit: 3,
    })
    expect(next.map((p) => p.id)).toEqual(['new', 'p2', 'p3'])
  })

  it('默认上限为 MY_POSTS_LIMIT，新稿进来时丢掉最旧一条', () => {
    const start = Date.UTC(2026, 0, 1)
    const list = Array.from({ length: MY_POSTS_LIMIT }, (_, i) =>
      item({
        id: `p-${i}`,
        created_at: new Date(start + (MY_POSTS_LIMIT - i) * 1000).toISOString(),
      }),
    )
    const next = mergeSavedPost(list, post({ id: 'new', created_at: '2026-02-01T00:00:00' }), {
      created: true,
    })
    expect(next).toHaveLength(MY_POSTS_LIMIT)
    expect(next[0]?.id).toBe('new')
    expect(next.some((p) => p.id === `p-${MY_POSTS_LIMIT - 1}`)).toBe(false)
  })
})

describe('保存队列', () => {
  it('空闲直接执行；忙碌时自动保存丢弃、显式保存排队且后者覆盖前者', () => {
    const lane = createSaveLane()

    expect(decideSave(lane, 'draft', false, false)).toBe('run')
    expect(lane.pending).toBeNull()

    expect(decideSave(lane, 'draft', true, true)).toBe('drop')
    expect(lane.pending).toBeNull()

    expect(decideSave(lane, 'draft', false, true)).toBe('queued')
    expect(lane.pending).toBe('draft')

    expect(decideSave(lane, 'published', false, true)).toBe('queued')
    expect(lane.pending).toBe('published')

    expect(decideSave(lane, 'draft', true, true)).toBe('drop')
    expect(lane.pending).toBe('published')
  })

  it('取走排队意图后清空，没有排队时返回 null', () => {
    const lane = createSaveLane()
    expect(takeQueuedSave(lane)).toBeNull()

    decideSave(lane, 'published', false, true)
    expect(takeQueuedSave(lane)).toBe('published')
    expect(takeQueuedSave(lane)).toBeNull()
  })
})
