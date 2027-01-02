import { describe, expect, it } from 'vitest'

import { sanitizeMarkdownHtmlServer } from '@/signal/markdownSanitize'

describe('sanitizeMarkdownHtmlServer：与浏览器 DOMPurify 白名单同构的服务端清洗', () => {
  it('白名单内的 markdown-it 输出原样保留（含 class / data-lang / 表格对齐 / 语言类）', () => {
    const raw = [
      '<h2>标题</h2>',
      '<p>文本 <strong>粗</strong> <em>斜</em> <code>c</code></p>',
      '<table><thead><tr><th style="text-align:left">A</th></tr></thead><tbody><tr><td style="text-align:center">B</td></tr></tbody></table>',
      '<div class="md-fence" data-lang="js"><pre><code class="language-js">const x = 1\n</code></pre></div>',
      '<p><a href="https://example.com/a?x=1&amp;y=2" title="标题" class="focusable">链接</a></p>',
      '<p><img src="/api/download/a.png" alt="图" title="alt &amp; 标题"></p>',
      '<ul><li>一</li></ul><ol start="3"><li>三</li></ol><blockquote><p>引</p></blockquote>',
      '<hr><p><br></p>',
    ].join('\n')
    expect(sanitizeMarkdownHtmlServer(raw)).toBe(raw)
  })

  it('文本节点像浏览器序列化一样解码再转义：引号不转义、& < > 转义', () => {
    expect(sanitizeMarkdownHtmlServer('<p>a &amp; &quot;b&quot; &lt;c&gt; &#39;d&#39;</p>')).toBe(
      '<p>a &amp; "b" &lt;c&gt; \'d\'</p>',
    )
  })

  it('移除脚本/样式等危险元素及其内容', () => {
    expect(
      sanitizeMarkdownHtmlServer('<p>前</p><script>alert(1)</script><style>body{display:none}</style><p>后</p>'),
    ).toBe('<p>前</p><p>后</p>')
  })

  it('移除事件属性、未知标签与不在白名单的属性', () => {
    expect(sanitizeMarkdownHtmlServer('<p onclick="alert(1)" data-x="1">hi</p>')).toBe('<p>hi</p>')
    expect(sanitizeMarkdownHtmlServer('<p><iframe src="https://x"></iframe><b>粗</b></p>')).toBe(
      '<p>粗</p>',
    )
    expect(sanitizeMarkdownHtmlServer('<p style="background:url(javascript:alert(1))">x</p>')).toBe(
      '<p>x</p>',
    )
    expect(sanitizeMarkdownHtmlServer('<p><a href="https://e.com" target="_blank">x</a></p>')).toBe(
      '<p><a href="https://e.com">x</a></p>',
    )
  })

  it('拦截危险 URL 协议（含实体/控制字符混淆）；data:image 仅图片允许', () => {
    expect(sanitizeMarkdownHtmlServer('<p><a href="javascript:alert(1)">x</a></p>')).toBe(
      '<p><a>x</a></p>',
    )
    expect(
      sanitizeMarkdownHtmlServer('<p><a href="java&#x73;cript:alert(1)">x</a></p>'),
    ).toBe('<p><a>x</a></p>')
    expect(sanitizeMarkdownHtmlServer('<p><a href="java\nscript:alert(1)">x</a></p>')).toBe(
      '<p><a>x</a></p>',
    )
    expect(sanitizeMarkdownHtmlServer('<p><a href="data:text/html,<script>">x</a></p>')).toBe(
      '<p><a>x</a></p>',
    )
    expect(sanitizeMarkdownHtmlServer('<p><img src="data:text/html;base64,AAAA"></p>')).toBe(
      '<p><img></p>',
    )
    expect(
      sanitizeMarkdownHtmlServer('<p><img src="data:image/png;base64,AAAA" alt="ok"></p>'),
    ).toBe('<p><img src="data:image/png;base64,AAAA" alt="ok"></p>')
    expect(sanitizeMarkdownHtmlServer('<p><a href="mailto:a@b.com">x</a><a href="/posts?tag=开源">y</a></p>')).toBe(
      '<p><a href="mailto:a@b.com">x</a><a href="/posts?tag=开源">y</a></p>',
    )
  })

  it('标签闭合：多余闭合忽略、未闭合补齐、非法 < 转义', () => {
    expect(sanitizeMarkdownHtmlServer('<p>a</div></p>')).toBe('<p>a</p>')
    expect(sanitizeMarkdownHtmlServer('<p>a')).toBe('<p>a</p>')
    expect(sanitizeMarkdownHtmlServer('<p>1 < 2</p>')).toBe('<p>1 &lt; 2</p>')
  })

  it('markdown-it 转义后的原始 HTML 不会被还原成可执行标签', () => {
    const escaped = '<p>段落 &lt;script&gt;alert(1)&lt;/script&gt; &lt;img src=x onerror=alert(1)&gt;</p>'
    expect(sanitizeMarkdownHtmlServer(escaped)).toBe(escaped)
  })
})
