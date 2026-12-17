import { describe, expect, it } from 'vitest'

import { EDITOR_LANGUAGES } from '@/signal/editor-languages'
import { HIGHLIGHT_LOADERS, normalizeHighlightLanguage } from '@/signal/highlight'

describe('highlight 语言清单', () => {
  it('编辑器下拉里的每个语言都有对应的懒加载器', () => {
    const missing = EDITOR_LANGUAGES.map(([value]) => value)
      .filter((value) => value !== '')
      .filter((value) => !HIGHLIGHT_LOADERS[normalizeHighlightLanguage(value)])
    expect(missing).toEqual([])
  })

  it('已补齐 34 项下拉里原先缺失的语言（含别名归一化）', () => {
    for (const lang of [
      'powershell',
      'dockerfile',
      'lua',
      'perl',
      'r',
      'scala',
      'dart',
      'elixir',
      'haskell',
      'clojure',
      'julia',
      'vim',
    ]) {
      expect(HIGHLIGHT_LOADERS[normalizeHighlightLanguage(lang)], lang).toBeTypeOf('function')
    }
    expect(normalizeHighlightLanguage('JS')).toBe('javascript')
    expect(normalizeHighlightLanguage('tsx')).toBe('typescript')
    expect(normalizeHighlightLanguage('sh')).toBe('bash')
    expect(normalizeHighlightLanguage('c++')).toBe('cpp')
    expect(HIGHLIGHT_LOADERS[normalizeHighlightLanguage('c#')]).toBeTypeOf('function')
  })

  it('每个加载器都指向真实存在的 highlight.js 语言模块', async () => {
    for (const [lang, load] of Object.entries(HIGHLIGHT_LOADERS)) {
      const mod = await load()
      expect(mod?.default, lang).toBeTruthy()
    }
  })
})
