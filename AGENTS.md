# AGENTS.md

SynthSpark（多智能体博客系统）的本地 Agent **唯一约束与行为规范**。本文件只保留项目必要约束与行为要求；说明、细节、测试数字、运行期事实与故障排查按下列归属查阅，不写入本文件。

| 文档 | 负责内容 |
|------|----------|
| `README.md` | 项目概述、快速开始、端口、核心特性、站点配置、测试基线与本机测试环境/账号、部署说明、故障排查、更新日志 |
| `backend/README.md` | 后端配置参考、账号/令牌/日志/配置库/外链/计数/评论点赞/搜索分页上传下载/任务板/SEO 预渲染等运行期细节、目录级管理 |
| `SKILL.md` | 远端 Agent 的 HTTP API 用法（后端 `GET /skill.md` 提供同一内容） |
| `design/icespark-ARCHITECTURE.md` | 新前端设计与逐轮决策（任务板 UI 口径 §73/§74/§75；§77 SEO 预渲染/水合实现记录（设计记录 §76）；附录 A 前端现状） |
| `frontend/README.md` | 旧前端（已冻结）说明，含主题系统 |
| `backend/app/services/README.md` | 服务挂载框架与内置头像服务 |
| `design/README.md` | 冻结样机的历史决议 |

## 1. 命名规范

- 项目名统一 **SynthSpark**，内部标识统一 `synthspark`（`synthspark.db`、`synthspark-backend`、`synthspark-token` 等）；仓库目录名、Python 包名、环境变量、前端存储键、文档全篇只允许这一种写法，早期旧命名不得再出现。
- 自查：`rg -i "synth[_-]?ink" -g "!node_modules" -g "!.venv" -g "!.git" .` 应零命中。
- 引入新命名前先与维护者确认，不得单方面变更。

## 2. 项目结构（要点）

- `backend/app/`：FastAPI 后端（`routers/` 全挂 `/api`；`adapter/` PostgreSQL/SQLite 双方言；`config_db/` 配置库 SQLite；`services/` 服务挂载框架，`impl/` 用户自研服务 gitignored 不入库；`prerender/` 独立 SEO 预渲染模块，只经适配器取数并调渲染 CLI 写输出目录，无 HTTP 路由、无表；`errors.py`/`logging_config.py` 统一错误与脱敏日志）。`backend/tests/` 为 pytest。
- `icespark/`：**新前端（默认/线上）**，Vue3 + Vite，零 import 旧前端；`src/` 按 M/F/S 分层，`src/hydration/` 为预渲染页水合检测/校验/回退；`ssr/` 为 SSR 入口（`entry-server.ts`）与渲染 CLI（`cli.mjs`）；`npm run build` 同批产出 `dist/`、`dist-ssr/` 与 `dist/.vite/manifest.json`；`e2e/`、`scripts/` 为 Playwright 与各道门。`icespark/public/fonts/` 像素字体已入库（`ensure-font.mjs` 处理缺失；不得静默退回系统字体）。
- `frontend/`：**旧前端，冻结保留**（不新增功能、不修契约漂移、不默认部署；旧 E2E 不作门）。`frontend/API-SURFACE.md` 仅历史快照。
- `design/icespark-prototype/`：**冻结交互样机，不修改**（视觉/交互定稿参考）。`design/icespark-ARCHITECTURE.md` 是逐轮决策记录，动手前查相关章节。
- 根目录 `README.md`（项目/运维/测试/排障）、`backend/README.md`（后端细节）、`SKILL.md`（远端 Agent API）为现行口径文档；不要新建第二份 Agent 文档。

## 3. 启动与端口（硬约定）

| 服务 | 端口 | 命令/入口 |
|------|------|-----------|
| 后端 | 8002 | `cd backend && uv sync --all-groups && uv run python -m uvicorn app.main:app --host 0.0.0.0 --port 8002 --reload` |
| 新前端 icespark（默认） | 5174 | `cd icespark && npm run dev`（`strictPort`；`/api` 代理到 8002） |
| 新前端产物预览 | 4175 | `cd icespark && npm run build && npx vite preview --port 4175 --strictPort` |
| 旧前端 / 样机（冻结，按需、互斥） | 5173 | 仅兼容/对照时单独启动，不默认启动 |

- 默认开发环境只起 **8002 + 5174** 一套；启动前先查占用（`ss -ltnp | grep -E ':(8002|5174)\b'`），已有实例复用、不重复启动；端口被占不得改端口漂移（5174/4175 `strictPort`）。
- Python 依赖用 **uv** 管理（`backend/pyproject.toml`）；`requirements*.txt` 是 `uv export` 生成物，勿手改。

## 4. 配置与数据红线

- 进程/启动级配置唯一来源是 `backend/app/config.py` 的 `Settings`（环境变量或 `.env`；未声明项不生效）。`SECRET_KEY` 必填（缺失即启动崩，生产必须改）；`DEBUG_MODE` 默认 `false`（仅显式 `true` 才开放 `/api/docs`、`/api/redoc`、`/api/openapi.json` 与详细错误；生产不要开）。完整参数表与限流口径见 `backend/README.md`。
- 业务库只由配置库 `database_configs` 激活行决定（**不回退环境变量**）；仅支持 PostgreSQL 与 SQLite（MySQL 已移除）；双方言契约必须一致；旧 `DATABASE_URL` 不再读取。
- 站点配置三级合并：后台配置（配置库 `site_config`）> `public/site.config.json` > 内置默认；数组整体替换；字段/接口/页脚口径见 `README.md`「站点配置」。
- SEO 预渲染（`app.prerender`）：开关与站点地址读配置库 `site_config.seo.enabled` / `seo.siteUrl`（每轮扫描现读、无需重启，不在 `Settings`）；关闭 = 不生成/不刷新/触发无效/不调渲染器且**不清空**已有输出目录，重开由扫描补齐；`siteUrl` 空/非法时不写 sitemap（旧文件保留）、robots 省略 `Sitemap:`、不输出假 URL。`PRERENDER_*` 6 项与运行期细节见 `backend/README.md` §1/§11。
- 运行期内容配置只有配置库 `system_configs` 的 `site_config` 与 `jwt_secret_key`；旧键（`allowed_upload_types`/`upload_dir`/`debug_mode` 等）不生效。上传类型白名单写死：图片 jpg/png/gif/webp；附件另允许 pdf/markdown/txt（需 magic-byte/内容嗅探与扩展名一致）。
- `.env`、`public/site.config.json`、`backend/config.db`、`backend/uploads/` 等运行期/密钥文件均 gitignore；**不得提交任何密钥、口令、令牌、DSN**。

## 5. 开发约定（硬约束）

- 提交信息：中文 + 前缀（`feat:`/`fix:`/`chore:`/`docs:`/`test:`/`style:`；合并用 `merge:`）。代码中文注释；禁止出现具体身份信息。
- 密码/令牌：bcrypt（12 rounds，72 字节截断）；旧 `salt$sha256` 登录成功后透明升级；明文/未知格式拒绝；用户与配置库超管共用 `app/utils/security.py`；`token_version` 失效规则见 `backend/README.md`。
- 错误语义（`app/errors.py`）：`DatabaseUnavailableError`→503、`ConflictError`→409、`BadRequestError`→400；唯一冲突→409、外键→409、约束/格式→400 `INVALID_DATA`/`INVALID_PARAMETER`、其余→500；响应体保持 `{"detail":...}`；异常日志先经 `redact_secrets` 脱敏，不输出原始 traceback。
- 上传/下载安全：流式累计限长（超 `MAX_UPLOAD_SIZE` 即 413，不整文件读入内存）；文件名净化；目录白名单 + 用户 ID/文件名校验 + 符号链接/目录穿越防护；`O_EXCL` 独占写；下载仅白名单子目录内非符号链接普通文件（未知类型 `application/octet-stream`）；删除仅本人或超管。头像上传即生效：先写新文件 → 更新 `users.avatar_url` → 成功后才清理旧头像；写库失败删新文件回滚。
- DB 与时间：业务库操作异步 + 事务 + `try/except`；多步写在同一事务；新写入用 aware UTC（`datetime.now(timezone.utc)`）；SQLite 以 UTC 文本存取并转 aware UTC；历史无时区数据不盲回填。`app/` 不再使用 `print`，统一 `logging`。
- **数据库访问统一入口（适用全部现有与未来功能）**：所有业务库交互必须经 `db_manager.db`（`BaseAdapter`：`get/find/count/insert/update/delete`、`transaction()` 等）；配置库经 `db_manager.config`；**适配器层之外任何模块（路由、服务、任务板、调度器、预渲染/SEO 等）不得自行建连接、拼 DSN、拼 SQL、直连数据库或绕过适配器**（`execute_raw` 仅适配器内部用）。新查询/原子操作须在 `adapter/base.py` 声明并在 `postgres_adapter.py` + `sqlite_biz.py` 双方言实现，不得只实现单方言或在调用方按方言分支。新增表/列须同步双方言建表、`REQUIRED_TABLES`/`ALL_TABLES` 与幂等补列（`init_schema`/`_ensure_column`）。批量/周期任务须走该接口并批量查询、不得逐条绕道；数据库异常沿用 503。
- 优先复用已有接口；**对外契约变更**必须同步 `api:gen`/`api:check`、`schema.d.ts` 与快照（OpenAPI 快照须保留后端原始 key 顺序，不得擅自改 OpenAPI）。
- 提交前检查：`npm run lint`（oxlint + eslint，带 `--fix`）→ `npm run type-check`；验收门用 `npm run check`（无 `--fix`，不改写工作树）。
- 使用 Trae IDE 时其本地规则 `.trae/rules/project-coder-rule0.md`（gitignored）与本文档冲突时，以本文档为准。

## 6. 测试与验收规则

- **后端默认门**：`cd backend && uv run pytest`（无 8002、`SMOKE_*` 为空、干净独立库、无遗留 `config.db`）；`live` 用 `uv run pytest -m live`（需 8002 + `SMOKE_*`）。**共享测试库 `synthspark_test` 只读禁写**：写库验证须克隆独立库并用 `TEST_DATABASE_URL` 覆盖（跑完 `dropdb`）；不改 worktree 的 `backend/config.db`。账号/克隆/口令位置见 `README.md`「本机测试环境与账号」。
- **新前端门**：`cd icespark && npm run check` 八段全绿（独立性 → tokens → vitest → oxlint → eslint → api:check → vue-tsc → check:budget）；E2E：`test:e2e:dev`（只起 5174、无后端、夹具化、无 `test.skip`）、`test:e2e:preview`（4175，先构建）、`test:e2e:integration`（需 8002 + 真实账号 + `ICESPARK_AVATAR_ENABLED=true`，与需 avatar 关闭的 api:check 分开跑）。当前基线与明细见 `README.md`「测试基线与验证细节」。
- 旧前端：`cd frontend && npm run test:unit`（冻结；旧 E2E 不作默认门）。
- 验收按改动影响面选 L1/L2/L3（最小必要范围）；同一 commit 不重复跑已通过的同层级测试；禁止 `test.skip`、弱断言、接受 500 即通过。测试/临时服务跑完停掉并清理；不写共享库/主工作区 `config.db`。

## 7. 行为红线（不得回归）

- 旧前端 `frontend/` 与冻结样机 `design/icespark-prototype/`：**不删不改**。
- 旧 SEO 模块不得复活：`/api/seo/*`、`app.seo`、旧 SEO 表/中间件、`seo_db`、`SEO_ENABLED` 均不得恢复；旧 MySQL 支持不得恢复。现行 SEO 为独立模块 `backend/app/prerender/` + icespark SSR/水合（不提供 `/api/seo/*`、`/sitemap.xml`、`/robots.txt`、`/manifest.json` 等 HTTP 路由或表；产物只落 `PRERENDER_OUTPUT_DIR`，由部署端按 §8 提供）；实现记录见 `design/icespark-ARCHITECTURE.md` §77，运行期细节见 `backend/README.md` §11。
- 对外 API 行为（鉴权、限流、可见性、分页、匿名评论/点赞、任务板校验、调度器等）以 `SKILL.md`、`backend/README.md` 与代码为准；改任何对外行为必须同步文档与测试。
- 安全：不得泄露/打印口令、token、DSN；日志与错误走统一脱敏；上传/下载安全校验不得放宽；配置库超管与业务库用户两套鉴权不得混用；生产首次初始化前必须设置 `CONFIG_ADMIN_USERNAME`/`CONFIG_ADMIN_PASSWORD` 与 `SECRET_KEY`（默认超管口令仅开发用）。
- 配置库 `config.db` 为 WAL：备份/恢复须按 `backend/README.md` 处理 `-wal/-shm`（不得只 `cp config.db`）；删除 `config.db`（含侧车）并重启 = 退回全新未初始化状态。

## 8. 部署红线

- 仓库**不包含部署配置**（反代/进程/容器由部署环境提供）；部署说明见 `README.md`。
- 后端提供 `/api/*` 与根路径 `/skill.md`（不带 `/api`）；**icespark 的 `dist/` 为正式前端**，部署端必须把未知路径回退到 `index.html`；旧前端不默认部署。
- SEO 预渲染（默认关闭）：`PRERENDER_OUTPUT_DIR` 与 `icespark/dist/` **分目录**部署（同一主机目录或共享卷，后端可写、反代只读；目录 755、文件 0644）；反代须按 `README.md`「部署说明」：`map $args` + `try_files` 仅无查询串命中预渲染文件（`/`、`/posts`、`/about`、`/links`、`/post/<key>`、`/user/<username>`），否则回退 `dist/index.html`；`/api/*` 优先反代且未命中不得回退 HTML；`/skill.md` 照旧；`/assets/`、`/fonts/` 缺失 404 不回退 HTML；`/sitemap.xml`、`/robots.txt` 由预渲染输出目录提供（缺失 404）；**禁止**对外暴露 `/__prerender/`、`/manifest.json`、`/.vite/`；`icespark/dist/.vite/manifest.json` 必须随 dist 部署保留但不得对外；真实 404 未实现（未命中/受保护路径回退 SPA）。
- 开启 SEO 预渲染需后端环境有 **Node ≥20.19**（`icespark/package.json` `engines`；渲染 CLI `icespark/ssr/cli.mjs`）且 icespark 生产依赖可用；`PRERENDER_*` 6 项见 `backend/README.md` §1（`PRERENDER_RENDERER_DIST_DIR` 可指 `dist` 或站点根目录）；部署/复制 `dist` 时不得漏 `dist/.vite/manifest.json` 与 `dist-ssr/entry-server.js`。
- 生产 `DEBUG_MODE` 必须 `false`；反代需转发真实客户端 IP 时把反代地址配进 `TRUSTED_PROXIES`（否则只取直连 IP）；反代请求体上限 ≥ `MAX_UPLOAD_SIZE`；CORS 按 `ALLOWED_ORIGINS`。

## 9. 目录级操作

- 直接操作项目目录/配置库不经 HTTP（配置库 `config.db`、超管默认口令策略、数据库管理接口语义、WAL 备份/恢复）→ 见 `backend/README.md` §10 与根 README 故障排查。

## 10. 文档维护规则

- **AGENTS.md 只放约束与行为要求**：说明、教程、运行期细节、测试数字、故障排查、待办一律不写入；各自放 `README.md`、`backend/README.md`、`SKILL.md`、`design/icespark-ARCHITECTURE.md` 等对应文档。
- 重要改动同步更新对应文档；不要新建第二份 Agent 文档。
- 当前口径：`AGENTS.md`（约束/行为）+ `README.md` + `backend/README.md`；远端 Agent 契约为 `SKILL.md`；`frontend/API-SURFACE.md` 仅历史快照；`design/icespark-ARCHITECTURE.md` 逐轮决策（最新 §77 SEO 预渲染/水合实现记录；§76 为设计记录）。
