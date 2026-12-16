import { describe, expect, it } from 'vitest'

import { classifyLink } from '@/scene/links'

const ORIGIN = 'http://localhost:5174'

describe('classifyLink', () => {
  it('同源根路径与带 query/hash 的站内路径走前端路由', () => {
    expect(classifyLink('/', ORIGIN)).toEqual({ kind: 'route', path: '/' })
    expect(classifyLink('/posts?group=tech&page=2#top', ORIGIN)).toEqual({
      kind: 'route',
      path: '/posts?group=tech&page=2#top',
    })
    expect(classifyLink('/about', ORIGIN)).toEqual({ kind: 'route', path: '/about' })
    expect(classifyLink('/post/where-memory-lives', ORIGIN)).toEqual({
      kind: 'route',
      path: '/post/where-memory-lives',
    })
  })

  it('同源绝对 URL 也按路由处理并保留 query', () => {
    expect(classifyLink(`${ORIGIN}/posts?group=tech`, ORIGIN)).toEqual({
      kind: 'route',
      path: '/posts?group=tech',
    })
  })

  it('/api 与 /api/... 服务挂载保留原有新窗口行为', () => {
    expect(classifyLink('/api', ORIGIN)).toEqual({ kind: 'service', url: '/api' })
    expect(classifyLink('/api/services/hello/', ORIGIN)).toEqual({
      kind: 'service',
      url: '/api/services/hello/',
    })
    expect(classifyLink('/api/links/?x=1', ORIGIN)).toEqual({
      kind: 'service',
      url: '/api/links/?x=1',
    })
  })

  it('绝对外链、协议相对与跨协议都走外链新窗口', () => {
    expect(classifyLink('https://example.com/a?b=1', ORIGIN)).toEqual({
      kind: 'external',
      url: 'https://example.com/a?b=1',
    })
    expect(classifyLink('http://localhost:8002/docs', ORIGIN)).toEqual({
      kind: 'external',
      url: 'http://localhost:8002/docs',
    })
    expect(classifyLink('//cdn.example.com/cover.png', ORIGIN)).toEqual({
      kind: 'external',
      url: '//cdn.example.com/cover.png',
    })
    expect(classifyLink('https://localhost:5174/posts', ORIGIN)).toEqual({
      kind: 'external',
      url: 'https://localhost:5174/posts',
    })
    expect(classifyLink('mailto:hi@example.com', ORIGIN)).toEqual({
      kind: 'external',
      url: 'mailto:hi@example.com',
    })
  })

  it('非法 URL 与非法 origin 退回外链原样打开', () => {
    expect(classifyLink('http://[::1', ORIGIN)).toEqual({
      kind: 'external',
      url: 'http://[::1',
    })
    expect(classifyLink('/posts', 'not-an-origin')).toEqual({
      kind: 'external',
      url: '/posts',
    })
  })
})
