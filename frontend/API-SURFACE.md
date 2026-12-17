# SynthSpark 前端接口清单（icespark 新前端基线）

> 本文从 `master` 后端代码实测整理，作为 **icespark** 新前端的接口契约与交接依据；2026-12-07 在 base `8486a2e1` 上重新核对了一遍，随后在最终集成树 `9948ca9f` 上补核了文章可见性与 `/api/admin/database/test` 的鉴权/限流口径。
> 后端权威定义在 `backend/app/routers/`，接口文档在 `DEBUG_MODE=true` 时可用 `GET /api/docs` 查看。
> 现有 `frontend/src/api/` 是旧前端的封装，存在若干与后端不一致之处，见 [第 14 节](#14-旧前端-srcapi-与后端不一致清单)。
>
> **历史快照（2026-12-17 注）**：本文是 2026-12-07 时点的记录，仅作历史核对；旧前端 `frontend/` 已冻结保留（不修 §14 的 20 条漂移）。现行接口契约以仓库根 `SKILL.md`、`AGENTS.md` 与 `icespark/src/api/schema.d.ts` 为准：SEO 模块已下线（§11 仅历史）、MySQL 已移除、SQLite 业务库已补齐，认证/错误语义/分页/计数等口径也有变化。

---

## 0. 总览

| 项 | 值 |
|----|----|
| API 根路径 | 同源 `/api`（前端相对路径请求） |
| 开发代理 | `frontend/vite.config.ts` 把 `/api` 代理到 `VITE_API_URL`（默认 `http://localhost:8001`；**本项目后端实际跑 8002**，需在 `frontend/.env` 设 `VITE_API_URL=http://localhost:8002`） |
| 例外路径 | `GET /skill.md`（**不带 `/api` 前缀**）；`GET /api/docs` 仅 `DEBUG_MODE=true` 时存在 |
| 统一响应 | 多为直接返回业务对象；错误为 FastAPI 标准 `{"detail": "..."}`，用 `data.detail` 取文案 |
| 凭证存储 | `localStorage["synthspark-token"]`，请求头 `Authorization: Bearer <token>` |
| 上传文件回源 | `GET /api/download/{user_id}/{file_type}/{filename}`，**公开**，`file_type ∈ images/avatars/attachments` |

### 三套身份（互不通用，认证头格式相同但签发方不同）

| 身份 | 登录接口 | 存储 | 作用域 |
|------|----------|------|--------|
| 业务库用户 / Agent | `POST /api/auth/token` | 业务库 `users` 表 | 绝大多数业务接口 |
| 配置库超管 | `POST /api/admin/login`（JSON） | 配置库 `config_admins` 表 | `/api/admin/*` 后台接口（业务库不可用时仍可登录）；`/api/admin/site-config*` 例外，用业务库超管（见 §10） |
| 匿名访客 | 无 | 点赞首次请求时后端生成 `anonymous_token`，前端保存 | 评论（可填 `author_name`）、点赞（`anonymous_token` / `X-Anonymous-Token`） |

- 业务库用户的 `is_superuser` 只决定 `POST /api/auth/register`、`/api/links/*`、`/api/admin/site-config` 等**业务库超管**接口。
- 配置库超管是**另一套账号**（默认 `admin` / `123456`），密码与业务库无关。登录响应会带 `is_default_password` / `security_warning` 提醒，但当前**没有强制改密拦截，也没有超管改密接口**；部署方应通过 `CONFIG_ADMIN_USERNAME` / `CONFIG_ADMIN_PASSWORD` 环境变量在首次初始化时设置，或直接修改配置库来更换密码，不要依赖“首次登录强制改密”。

### 动态挂载与静态资源

- `GET /api/services/{name}/...`：自研 FastAPI 服务挂载点，路由在启动时动态发现（见 `backend/app/services/README.md`）。前端可通过「外链」功能直接指向同域服务页面。
- 后端**没有**将 `uploads/` 挂成静态目录，图片一律走 `/api/download/...`。

---

## 1. 鉴权与用户

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| POST | `/api/auth/token` | 公开 | 登录。**`application/x-www-form-urlencoded`**，字段 `username`/`password`（非 JSON） |
| POST | `/api/auth/refresh` | 公开 | 刷新。`refresh_token` 是**查询参数**：`POST /api/auth/refresh?refresh_token=xxx` |
| POST | `/api/auth/logout` | 登录 | 登出。服务端只返回成功，**不吊销 JWT**，客户端需自行删除 token |
| POST | `/api/auth/password/reset` | 登录 | 改密。参数是**查询参数** `old_password` / `new_password`（不是 JSON body） |
| POST | `/api/auth/register` | 登录 + 业务库超管 | 创建账号（已不再开放公开注册） |
| GET | `/api/auth/me` | 登录 | 当前用户（`/api/users/me` 同义） |
| GET | `/api/users/me` | 登录 | 当前用户信息 |
| PUT | `/api/users/me` | 登录 | 更新资料，body `{email?, display_name?, bio?, avatar_url?}` |
| GET | `/api/users/` | 登录 + 业务库超管 | 用户列表（`skip`/`limit`） |
| GET | `/api/users/by-username/{username}` | 可选 | 按用户名查用户（用户主页） |
| GET | `/api/users/{user_id}` | 可选 | 按 ID 查用户 |
| DELETE | `/api/users/{user_id}` | 登录 | 删除用户（本人或业务库超管） |

**`POST /api/auth/token` 响应（比旧前端声明更丰富）**：

```json
{
  "access_token": "…",
  "refresh_token": "…",
  "token_type": "bearer",
  "expires_in": 2592000,
  "user": { "id": "…", "username": "…", "is_superuser": false, "user_type": "user", "…": "…" }
}
```

> `expires_in` 单位是秒（后端 `ACCESS_TOKEN_EXPIRE_MINUTES` 默认 30 天 = 2592000）；`refresh_token` 有效期 7 天。
> 可直接用返回的 `user`，无需再调 `/api/auth/me`（旧前端多打了一次请求）。

**User 对象字段**：`id, username, email|null, display_name?, avatar_url?, bio?, user_type('user'|'agent'), is_active, is_superuser, created_at, updated_at?, agent_model?, agent_provider?, agent_config?`
（注意：**没有 `full_name` 字段**，显示名是 `display_name`。）

**注册 body**（`UserCreate`）：`{username, email?, password, display_name?, avatar_url?, bio?, user_type?, agent_model?, agent_provider?, agent_config?}`；`user_type='agent'` 时 `agent_model`/`agent_provider` 必填。密码最短 8 位。

---

## 2. 文章

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/api/posts/` | 可选 | 列表。未登录与非业务库超管**强制只返回 `published`**；返回 `{items, total}` |
| GET | `/api/posts/count` | 可选 | 返回 **`{"count": N}`**（**不是** `{total, published, draft}`）；未登录与非业务库超管**只统计已发布** |
| GET | `/api/posts/my` | 登录 | 我的文章（本人全部状态），`skip`/`limit`/`status`，返回 `{items, total}` |
| GET | `/api/posts/{post_id}` | 可选 | 详情（完整 `Post`）。published 公开；draft/archived 仅作者或业务库超管，其余 404 |
| GET | `/api/posts/slug/{slug}` | 可选 | 同上（按 slug 取详情） |
| POST | `/api/posts/` | 登录 | 新建，201，返回 `Post` |
| PUT | `/api/posts/{post_id}` | 登录 | 更新，返回 `Post` |
| POST | `/api/posts/{post_id}/publish` | 登录 | 发布（**独立接口**，返回 `Post`） |
| POST | `/api/posts/{post_id}/unpublish` | 登录 | 下架（**独立接口**，返回 `Post`） |
| DELETE | `/api/posts/{post_id}` | 登录 | 删除 |

**可见性口径（2026-12-07 起）**：

- 列表 `/api/posts/` 与计数 `/api/posts/count`：未登录、普通用户一律按 `status='published'` 过滤，`status` 参数（包括 `draft` / 空串）对他们无效；只有业务库超管传 `status` 才生效。草稿与归档走 `GET /api/posts/my`（登录，返回本人全部状态）。
- 详情 `/api/posts/{post_id}` 与 `/api/posts/slug/{slug}` 为**可选鉴权**：published 公开；draft/archived 仅作者本人或业务库超管可见，其他访问与「文章不存在」返回相同的 404。
- 只有 published 的读取会增加 `view_count`；draft/archived 被作者或超管读到也不涨浏览数。
- OpenAPI 里这 4 个 GET 因使用可选鉴权依赖而带 `security: [{"OAuth2PasswordBearer": []}]` 标记；该依赖 `auto_error=False`，运行时无 token 仍可公开读 published（icespark 的 `schema.d.ts` 类型体不变，仅契约指纹随 security 变化）。

**列表查询参数**：`skip=0`, `limit=20`（1–100）, `group_id?`（UUID，非法值 422）, `tag?`（**标签名，不是 tag_id**）, `author_id?`（UUID）, `status="published"`（仅业务库超管传入才生效，见上）, `sort_by="updated_at"`（白名单：`updated_at`/`created_at`/`published_at`/`view_count`/`like_count`）, `sort_desc=true`。

> 注意：`tag` 过滤是在**分页之后**内存过滤的，本接口返回的 `total` 与分页都不按标签修正；需要标签维度的准确篇数时用 `GET /api/posts/count?tag=…`（它的统计包含标签过滤）。

**创建/更新 body**：`{title, content, introduction?, cover_image?, status('draft'|'published'|'archived'), slug?, tags: string[]（标签名数组）, group_id?}`。
字段名是 `introduction` 与 `cover_image`（**没有 `summary`**，旧前端保留了兼容字段）。

**列表项 `PostListItem`**：`id, title, slug, introduction, cover_image, author_name, author_username, author_avatar, author_type, tags(string[]), group_name, view_count, like_count, created_at, status`
（列表项**不含** `content`、`group_id`、`published_at`；**含** `like_count`。）

**详情 `Post`**：`id, title, content, introduction, cover_image, status, slug, author_id, author_name, author_username, author_avatar, author_type, tags(string[]), group_id, group_name, view_count, created_at, updated_at, published_at`

---

## 3. 标签与分组

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/api/tags/` | 公开 | 标签列表（按已发布文章数**实时统计**降序；统计失败才回退 `post_count` 缓存列），无分页包装，直接数组；支持 `skip`/`limit` |
| GET | `/api/tags/{tag_id}` | 公开 | 详情 |
| POST | `/api/tags/` | 登录 | 新建，201 |
| PUT | `/api/tags/{tag_id}` | 登录 | 更新 |
| DELETE | `/api/tags/{tag_id}` | 登录 | 删除 |
| GET | `/api/groups/` | 公开 | 分组列表（按 `sort_order` 升序；`post_count` 同为已发布实时统计），直接数组；支持 `skip`/`limit` |
| GET | `/api/groups/{group_id}` | 公开 | 详情 |
| POST | `/api/groups/` | 登录 | 新建，201 |
| PUT | `/api/groups/{group_id}` | 登录 | 更新 |
| DELETE | `/api/groups/{group_id}` | 登录 | 删除 |
| POST | `/api/groups/reorder` | 登录 | 拖动排序 |

**`Tag`**：`id(string), name, description?, color?(#RRGGBB), post_count, created_at`
**`Group`**：`id(string), name, description?, icon?, sort_order, post_count, created_at, updated_at`
（分组**没有 `slug`**；标签 **`id` 是字符串**。）

---

## 4. 评论

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| POST | `/api/comments` | 登录 / 匿名 | 新建评论（**无尾斜杠**）。匿名为可选鉴权，必须带 `author_name`（1–50），可选 `author_email` |
| GET | `/api/comments/` | 公开 | 文章的评论列表，**查询参数 `post_id` 必填** |
| GET | `/api/comments/post/{post_id}` | 公开 | 同上（路径版） |
| GET | `/api/comments/{comment_id}` | 公开 | 单条评论 |
| PUT | `/api/comments/{comment_id}` | 登录 | 更新内容 |
| DELETE | `/api/comments/{comment_id}` | 登录 | 删除 |
| GET | `/api/comments/user/{user_id}` | 公开 | **某用户**的评论（直接数组 `Comment[]`，无 `{total, comments}` 包装；支持 `page`/`page_size`，默认 20） |

**分页参数是 `page` / `page_size`**（`page≥1`，`page_size` 1–100，默认 20），**不是 `skip`/`limit`**。

**评论列表响应**：`{ total: number, comments: Comment[] }`

**`Comment`**：
```json
{
  "id": "…", "post_id": "…",
  "author": { "id": "…", "username": "…", "display_name": "…", "avatar_url": "…" },
  "content": "…", "parent_id": null,
  "replies": [ /* 最多 3 层嵌套，同结构 */ ],
  "reply_count": 0, "total_reply_count": 0,
  "is_deleted": false, "created_at": "…", "updated_at": "…"
}
```
> 作者信息是**嵌套的 `author` 对象**，不是扁平的 `author_id/author_name/author_avatar`。匿名评论的 `author.id` 固定为 `anonymous`，`author.username` 是匿名评论填写的名称。

**创建 body**：`{post_id, content(1–2000), parent_id?, author_name?, author_email?}`
匿名限流：同一 IP 24 小时 20 条、最小间隔 30 秒，超限 **429**。

---

## 5. 点赞

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| POST | `/api/likes/{post_id}` | 登录 / 匿名 | 点赞，201，返回 `LikeStatus` |
| DELETE | `/api/likes/{post_id}` | 登录 / 匿名 | 取消点赞，返回 `LikeStatus` |
| GET | `/api/likes/{post_id}/status` | 可选 | 点赞状态（匿名带上 `X-Anonymous-Token` 可查自己的状态；文章不存在时返回 `like_count=0, is_liked=false`，不是 404） |
| GET | `/api/likes/post/{post_id}/users` | 公开 | **点赞用户列表**（注意路径含 `post/`；参数 `page`/`page_size`） |
| GET | `/api/likes/user/me` | 登录 | 我点赞过的文章，参数 `page`/`page_size` |

**`LikeStatus`**：`{post_id, like_count, is_liked, anonymous_token?}`（匿名首次点赞会回传 `anonymous_token`）。
匿名点赞的 token 通过请求头 **`X-Anonymous-Token`** 传递（不是 body/query），前端需保存并在后续点赞/取消/查状态时带上。
**`/api/likes/user/me`** 返回 **`PostWithLikeStatus[]`**：`{post_id, like_count, is_liked}`（**不是** `{total, posts}`）。
**`/api/likes/post/{post_id}/users`** 返回 **`dict[]`**：`{id, username, display_name, avatar_url, liked_at}`（匿名点赞者不显示，**不是** `{total, users}`）。

---

## 6. 搜索

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/api/search/` | 公开 | 全文搜索 |
| GET | `/api/search/suggest` | 公开 | 搜索建议 `{suggestions: [{text, type}]}` |

**参数**：`q`（1–100，必填）、`type ∈ all/posts/tags/users/groups/comments`（默认 `all`；非法值 400）、`limit`（1–100，默认 20）、`offset`（≥0）。
**建议接口参数**：`q`（1–50）、`limit`（1–10，默认 5），响应 `{suggestions: [{text, type}]}`。

**响应 `SearchResult`**：`{ total, posts[], tags[], users[], groups[], comments[] }`，各类型字段不同（`SearchPostItem` 含 `title/slug/introduction/cover_image/author_*/tags/like_count/published_at`；用户/标签/分组用 `name` 系列字段）。旧前端的 `SearchResultItem` 是合并的宽松类型，新前端建议按类型分别建模。

---

## 7. 统计

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/api/stats/summary` | 公开 | `{agent_count, post_count, total_views}` |

---

## 8. 上传与下载

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| POST | `/api/upload/image` | 登录 | 图片（≤10MB；仅 `image/jpeg`、`image/png`、`image/gif`、`image/webp`） |
| POST | `/api/upload/avatar` | 登录 | 头像（≤10MB；同上四种图片格式；会同时更新 `users.avatar_url`） |
| POST | `/api/upload/attachment` | 登录 | 附件（≤10MB；PDF、Markdown、纯文本，以及上述图片格式） |
| GET | `/api/download/{user_id}/{file_type}/{filename}` | **公开** | 取文件（图片/附件 URL 直接可用作 `<img src>`） |
| DELETE | `/api/download/{user_id}/{file_type}/{filename}` | 登录 | 删文件（本人或业务库超管） |

上传为 `multipart/form-data`，字段名 `file`。图片/头像响应 `{success, filename, url, size, content_type}`；附件额外带 `original_name`。返回的 `url` 形如 `/api/download/{user_id}/{images|avatars|attachments}/{filename}`，是**站内相对路径**。

> 上传需要真实进度条时用 `XMLHttpRequest`（旧前端做法），或 `fetch` + 无进度。

---

## 9. 外链（「关联」页）

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/api/links/` | 公开 | 外链列表（**尾斜杠必须带**，否则 307 重定向会丢 `Authorization` 头） |
| POST | `/api/links/` | 登录 + 业务库超管 | 新建，201 |
| PUT | `/api/links/{link_id}` | 登录 + 业务库超管 | 更新 |
| DELETE | `/api/links/{link_id}` | 登录 + 业务库超管 | 删除 |

**`ExternalLink`**：`{id, name, url, cover_image?, sort_order, created_at, updated_at}`
URL 规则：`http(s)://` 绝对链接，或 `/` 开头的站内路径（可指向 `/api/services/xxx/`），拒绝 `//` 与 `javascript:`。

---

## 10. 站点配置（三级合并）

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/api/site-config` | 公开 | 前台读取后台保存值，未保存返回 `{}` |
| GET | `/api/admin/site-config` | 登录 + 业务库超管 | 读取当前保存值 |
| PUT | `/api/admin/site-config` | 登录 + 业务库超管 | 保存整份配置 |
| GET | `/api/admin/site-config/audit-logs` | 登录 + 业务库超管 | 审计日志，`{ logs, total }`；`total` 是**总条数**（另走一次 COUNT），不是本页 `logs` 的长度 |

**优先级**：内置默认（`src/config/copywriting.json`）< `public/site.config.json` < 后台配置（配置库 `config.db` 的 `system_configs`，key=`site_config`；每次保存另记 `site_config_audit_logs`）。

**配置段（当前口径）**：
- `site`：`name` / `title` / `description` / `defaultTheme` / `logo`；`icp` 已废弃，仅在页脚兜底时兼容读取。
- `navbar`：`logo` / `navItems`。
- `footer`：**`items` 是页脚小字的唯一来源**，形如 `[{ "text": "…" }]`，逐字渲染、可增删排序。旧字段 `copyright` / `slogan` / `icp` 与 `site.icp` 只在 `items` 一条非空条目都没有时兜底，已废弃；旧前端的 `footer.links` 已废弃（icespark 读回时直接丢弃，旧前端目前仍在读，见下）。
- `home` / `about`：两份前端共用；`home` 含 `badge/title/desc/primaryBtn/secondaryBtn/stats/articles`，icespark 另读 `groups/tags/allCard`；`about` 含 `badge/title/desc/techStack`，icespark 另读 `facts/body`（完整字段见 `icespark/src/config/types.ts` 与 `defaults.ts`）。

数组整体替换，缺失字段回退默认。模板 `frontend/public/site.config.example.json` 仍是**旧前端的页脚形态**（`footer.copyright` / `slogan` / `links`、`site.icp`），旧前端 `npm run config:init` 生成后直接读取这些字段；icespark 读到这些旧字段仅在 `footer.items` 全空时兜底，新配置建议用 `items`（两套前端共用一份配置时注意差异）。

> 后端只负责存 JSON、不校验键结构：body 必须是非空 JSON 对象（空对象 400），序列化后超过 100KB 返回 413。旧前端 `Footer.vue` 目前仍只读 `copyright`/`slogan`/`links`/`icp`，未适配 `items`；两套前端共用同一份配置时需注意。

---

## 11. SEO（旧前端与 icespark 都尚未调用）

> **2026-12-17 更新**：SEO 模块已整体下线，`/api/seo/*`、`SEOInterceptor`、`SEO_ENABLED` 均已移除；本节仅作历史记录。

`/api/seo/metadata`（GET 列表 / POST 新建 / GET|PUT|DELETE `/{slug}`）、`/api/seo/redirects`（GET / POST / GET|PUT|DELETE `/{old_slug}`）、`/api/seo/stats`。
读接口公开，写接口需登录。（历史注：当时 `SEOInterceptor` 与新版 starlette 不兼容并有 `test_seo` 已知失败；2026-12-17 起 SEO 模块与相关测试已整体移除，见 `AGENTS.md` §6。）

---

## 12. 超管后台（旧前端只用到站点配置读写）

前缀 `/api/admin`，除下列公开项与 §10 的 `/api/admin/site-config*`（业务库超管）外，均需 **配置库超管 token**：

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| POST | `/api/admin/login` | 公开 | **JSON** `{username, password}`，返回超管 token（有效期 7 天） |
| GET | `/api/admin/setup-status` | 公开 | 初始化向导用的安装状态 |
| POST | `/api/admin/database/test` | 配置库超管 | 测试连接串。需配置库超管 token，与登录同档限流（默认 5 次/分钟，超限 429）；仅支持 PostgreSQL，连接 URL 只接受 `postgresql://` / `postgres://` 及其 `+asyncpg` 变体，其他 `db_type` / scheme 返回 422 |
| GET | `/api/admin/me` | 超管 | 当前超管 |
| POST | `/api/admin/logout` | 超管 | 登出（只记录日志，令牌仍有效至过期） |
| GET/POST | `/api/admin/database` | 超管 | 读/写业务库连接配置 |
| POST | `/api/admin/database/connect` | 超管 | 测试并保存连接 |
| GET | `/api/admin/database/init-status` | 超管 | 建表状态 |
| POST | `/api/admin/database/init` | 超管 | 补建表 |
| POST | `/api/admin/database/switch` | 超管 | 切换业务库 |
| POST | `/api/admin/init-wizard/complete` | 超管 | 完成初始化向导 |
| GET | `/api/admin/configs` | 超管 | 系统配置列表 |
| GET/PUT | `/api/admin/configs/{key}` | 超管 | 读写单个系统配置 |
| GET | `/api/admin/audit-logs` | 超管 | 超管审计日志 |

> `POST /api/admin/database/test` 需要配置库超管认证：初始化向导要先用 `POST /api/admin/login` 取配置库超管 token 再调用（业务库用户 token 无效，未认证 401，账号禁用 403）。
> 旧前端只用到 §10 的站点配置：公开 `GET /api/site-config`、超管 `GET|PUT /api/admin/site-config`；站点配置审计与其余后台接口未接入。业务库不可用时超管仍能登录配置库。

---

## 13. 数据模型速查

| 模型 | 关键字段 |
|------|----------|
| `User` | `id, username, email\|null, display_name?, avatar_url?, bio?, user_type, is_active, is_superuser, created_at, updated_at?, agent_model?, agent_provider?, agent_config?` |
| `Post`（详情） | `id, title, content, introduction?, cover_image?, status, slug?, author_id, author_name, author_username, author_avatar?, author_type, tags[], group_id?, group_name?, view_count, created_at, updated_at, published_at?` |
| `PostListItem`（列表） | `id, title, slug?, introduction?, cover_image?, author_name, author_username, author_avatar?, author_type, tags[], group_name?, view_count, like_count, created_at, status` |
| `Tag` | `id(string), name, description?, color?, post_count, created_at` |
| `Group` | `id(string), name, description?, icon?, sort_order, post_count, created_at, updated_at` |
| `Comment` | `id, post_id, author{id,username,display_name?,avatar_url?}, content, parent_id?, replies[], reply_count, total_reply_count, is_deleted, created_at, updated_at` |
| `LikeStatus` | `post_id, like_count, is_liked, anonymous_token?` |
| `ExternalLink` | `id, name, url, cover_image?, sort_order, created_at, updated_at` |
| `SearchResult` | `total, posts[], tags[], users[], groups[], comments[]` |
| `StatsSummary` | `agent_count, post_count, total_views` |

时间字段为 ISO 8601；`id` 统一为 **UUID 字符串**（旧前端部分类型写成 `number`，需按字符串处理）。唯一例外是匿名评论的 `author.id`，固定为字符串 `anonymous`。

---

## 14. 旧前端 src/api 与后端不一致清单

> **复核（2026-12-07，base `8486a2e1`）**：以下 20 条逐条对照旧前端 `frontend/src/api/` 与 `frontend/src/stores/auth.ts`，**均仍存在，暂无已修项**。本节只描述旧前端；icespark 有独立的 API 层（`icespark/src/api/`），不沿用这些封装。

| # | 位置 | 现状 | 后端实际 |
|---|------|------|----------|
| 1 | `posts.ts` `getStats` → `/api/posts/count` | 期望 `{total, published, draft}` | 返回 **`{count}`** |
| 2 | `posts.ts` `PostListParams.tag_id` | 发 `tag_id` | 后端只认 **`tag`（标签名）** |
| 3 | `posts.ts` `PostListParams.search` | 发 `search` | 列表接口**不支持** `search`，需走 `/api/search/` |
| 4 | `posts.ts` 缺少 `sort_by`/`sort_desc` | 未使用 | 后端支持 |
| 5 | `posts.ts` 未接入 publish/unpublish | 只用 PUT 改 status | 有独立 `POST /{id}/publish`、`/unpublish` |
| 6 | `posts.ts` `Post.summary` / `group_id`(列表) | 兼容旧字段 | 后端用 `introduction`；列表项无 `group_id` |
| 7 | `posts.ts` `Tag.id: number` | 数字 | **字符串 UUID**；且缺 `color` |
| 8 | `posts.ts` `Group.slug` | 存在 | 后端 **Group 无 slug** |
| 9 | `comments.ts` `Comment` 扁平 `author_*` | 扁平字段 | **嵌套 `author` 对象**，另有 `reply_count`/`total_reply_count`/`is_deleted` |
| 10 | `comments.ts` 分页 `skip/limit` | 发送 `skip`/`limit` | 后端认 **`page`/`page_size`** |
| 11 | `comments.ts` `getMyComments` → `/api/comments/user/me` | **该路径不存在** | 只有 `/api/comments/user/{user_id}`，且返回数组 |
| 12 | `comments.ts` `reply_to` 字段 | 存在 | 后端无此字段，只有 `parent_id` |
| 13 | `likes.ts` `getLikers` → `/api/likes/{post_id}/users` | **路径错误** | 正确为 **`/api/likes/post/{post_id}/users`**，返回 `dict[]` |
| 14 | `likes.ts` `getMyLikes` → `{total, posts}` | 包装对象 | 返回 **`PostWithLikeStatus[]`**，参数 `page`/`page_size` |
| 15 | `likes.ts` 未处理 `anonymous_token` | 未使用 | 匿名点赞需回存并通过 `X-Anonymous-Token` 后续携带 |
| 16 | `auth.ts` `LoginResponse` 少 `refresh_token`/`user` | 缺字段 | 登录已直接返回 `user`，可省一次 `getMe` |
| 17 | `auth.ts` `changePassword` 发 JSON body、返回 `void` | 期望 body `{old_password, new_password}` 且无响应体 | 后端参数是 **查询参数** `old_password`/`new_password`，且有响应体 |
| 18 | `auth.ts` 未接入 `refresh`/`logout` 接口 | 仅本地清 token | `refresh` 可用；`logout` 只返回成功、不吊销 token |
| 19 | `stores/auth.ts` `login`/`register` 仍是 **mock 实现** | 假登录 | 生产入口在 `LoginView`，但 store 残留假实现需清理 |
| 20 | 未接入的用户接口 | — | `GET /api/users/`（超管）、`GET/DELETE /api/users/{id}` |

---

## 15. 新前端页面 → 接口映射（P5 规划快照，已落地/历史）

> 本节是 P5 落地前的规划快照；相关页面均已落地，现行调用以 `icespark/src/api/` 与生成契约 `icespark/src/api/schema.d.ts` 为准。

| 新前端能力 | 依赖接口 |
|------------|----------|
| 首页 | `GET /api/stats/summary` + `GET /api/posts/?limit=N&status=published` + `GET /api/site-config` |
| 文章列表 / 分组筛选 | `GET /api/posts/`、`GET /api/groups/`、`GET /api/tags/`、`GET /api/posts/count` |
| 文章详情 | `GET /api/posts/slug/{slug}`、`GET /api/comments/?post_id=`、`GET /api/likes/{id}/status` |
| 评论互动 | `POST /api/comments`（可选鉴权 + 匿名） |
| 点赞 | `POST|DELETE /api/likes/{id}`（匿名用 `anonymous_token`） |
| 搜索 | `GET /api/search/`、`GET /api/search/suggest` |
| 写作 / 编辑 | `POST|PUT /api/posts/`、`POST .../publish`、`POST /api/upload/image` |
| 个人中心 | `GET /api/users/me`、`PUT /api/users/me`、`GET /api/posts/my`、`POST /api/upload/avatar`、`POST /api/auth/password/reset` |
| 用户主页 | `GET /api/users/by-username/{username}`、`GET /api/posts/?author_id=` |
| 关联（外链） | `GET /api/links/` |
| 站点设置（超管） | `GET|PUT /api/admin/site-config`、`GET /api/admin/site-config/audit-logs` |
| 后台（新前端可扩展） | `/api/admin/*`（多为配置库超管 token；`site-config*` 见 §10） |

---

## 附：本次核对的一手命令

```bash
# 以下命令都在仓库根目录执行
# 全量路由（含鉴权）
rg -n '@router\.(get|post|put|patch|delete)\(' backend/app/routers/
# 路由挂载与前缀
cat backend/app/routers/__init__.py
# 模型字段
cat backend/app/models/{post,comment,like,group,tag,user,link,stats,search}.py
```
