import { describe, expect, it } from 'vitest'

import { apiPath, type ApiPath, type ApiPaths } from '@/api/client'

describe('ApiPath 契约路径约束', () => {
  it('apiPath 按契约模板替换并编码路径参数', () => {
    expect(apiPath('/posts/{post_id}', { post_id: 'a/b' })).toBe('/posts/a%2Fb')
    expect(apiPath('/posts/slug/{slug}', { slug: '你好' })).toBe('/posts/slug/%E4%BD%A0%E5%A5%BD')
    expect(apiPath('/users/by-username/{username}', { username: 'a b' })).toBe(
      '/users/by-username/a%20b',
    )
    expect(
      apiPath('/download/{user_id}/{file_type}/{filename}', {
        user_id: 'u 1',
        file_type: 'images',
        filename: 'a.png',
      }),
    ).toBe('/download/u%201/images/a.png')
  })

  it('ApiPaths 来自生成契约；静态路径与参数名写错会被 vue-tsc 拒绝', () => {
    const fullPath: keyof ApiPaths = '/api/posts/'
    const accept = (path: ApiPath): ApiPath => path

    expect(fullPath).toBe('/api/posts/')
    expect(accept('/posts/')).toBe('/posts/')
    // @ts-expect-error 不存在的静态路径必须让 vue-tsc 报错
    expect(accept('/postz/')).toBe('/postz/')
    // @ts-expect-error 缺少路径参数必须让 vue-tsc 报错
    expect(() => apiPath('/posts/{post_id}', {})).toThrow('缺少路径参数')
    // @ts-expect-error 参数名写错必须让 vue-tsc 报错
    expect(() => apiPath('/posts/{post_id}', { id: 'x' })).toThrow('缺少路径参数')
  })
})
