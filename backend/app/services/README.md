# SynthSpark 服务挂载框架

把**你自己开发的服务**（小工具、小游戏等，后端用 FastAPI 实现）挂载到本项目的统一前缀下。

## 目录结构

```
backend/app/services/
├── __init__.py            # 框架包
├── registry.py            # 自动发现与挂载（框架代码，入库）
├── examples/              # 契约模板（入库，供参考）
│   └── hello_service.py
├── README.md              # 本文件（规范）
├── builtin/               # 【入库】随仓库发布的**内置服务**（默认关闭）
│   ├── avatar.py          #   点阵头像（ICESPARK_AVATAR_ENABLED 开启）
│   └── avatar-skill.md
└── impl/                  # 【gitignored】你的服务实现放这里，不入库
    ├── my_tool.py
    └── my_game/
        └── static/        # 可选：游戏前端页面
            └── index.html
```

- **两个来源，同一套契约**：
  - `builtin/`：仓库自带的内置服务（入库），**默认关闭**，由模块声明 `default_enabled = False`
    与 `env_flag`（开启开关的环境变量名）。它们走**包导入**（`app.services.builtin.<模块>`），
    所以模块里可以 `from ...routers.auth import get_current_active_user` 这样引用后端已有能力。
  - `impl/`：部署者自己写的服务（gitignored），默认开启，按文件路径加载独立模块
    （`__package__` 为空，**不能写相对导入**）。
  - 同 `name` 时 builtin 先占位，impl 会被判重复并跳过。
- 新增/修改服务后**重启后端**生效（启动时自动发现）。
- 当前内置服务只有 `avatar`（点阵头像，默认关闭）：`ICESPARK_AVATAR_ENABLED=true` 开启；写接口请求体上限 4KB（超限 413）；存储 `backend/avatars.local.json`（可用 `AVATAR_STORE_FILE` 覆盖）；接口与用法见 `builtin/avatar.py`、`builtin/avatar-skill.md`（运行时由 `GET /api/services/avatar/skill.md` 提供）。

## 服务契约（模块级变量）

在 `impl/` 下新建一个 `.py` 文件，暴露以下模块级变量：

| 字段 | 必填 | 说明 |
|------|------|------|
| `name` | ✅ | 唯一ID，仅允许小写字母/数字/短横线（如 `my-game`），决定挂载 URL `/api/services/{name}/` |
| `title` | ✅ | 显示名称（字符串） |
| `router` | ✅ | `fastapi.APIRouter` 实例，你的业务接口 |
| `static_dir` | ⚠️ | 可选，UI 静态目录名；解析顺序：模块同名子目录（`{来源目录}/{模块名}/{static_dir}`）→ 模块所在目录（`{来源目录}/{static_dir}`） |
| `default_enabled` | ⚠️ | 可选，缺省 `true`；`false` 表示**默认关闭**（内置服务用） |
| `env_flag` | ⚠️ | 可选，开启开关的环境变量名；`default_enabled=False` 时只有它置 `1/true/yes/on` 才挂载 |

### 默认关闭怎么写

```python
name = "avatar"
title = "点阵头像"
default_enabled = False          # 不写 = True（impl/ 里的服务不用管这个字段）
env_flag = "ICESPARK_AVATAR_ENABLED"
```

关闭是**正常状态**，不是错误：registry 会打一行 info 并完全不注册路由（请求得到 404）。
前端必须把"这条服务不在"当成一个可退化的情形处理。

示例见 `examples/hello_service.py`（复制到 `impl/` 改写成自己的即可）。

## URL 规则

- API 接口：`/api/services/{name}/api/...`（`router` 中的路径拼接在前缀后）
- UI 界面：`/api/services/{name}/`（有 `static_dir` 时根路径自动返回 `index.html`）

## API 与 UI 共存原理

同一服务可以同时提供接口和界面：

1. **先** `app.include_router(router, prefix=...)` 挂 API 路由（精确匹配优先）
2. **再** `app.mount(prefix, StaticFiles(html=True))` 挂静态目录（其余路径兜底）

请求命中 router 路径走 API，其余请求落到静态文件，互不干扰。

## 排错提示

| 现象 | 原因与处理 |
|------|-----------|
| 服务没挂载 | 检查 `impl/` 路径、模块导入异常；重启后端后看控制台 `[服务挂载]` 日志 |
| 日志提示「缺少契约字段」 | 模块必须暴露 `name`/`title`/`router` 三个模块级变量 |
| 日志提示「name 非法」 | 只能用小写字母、数字、短横线，且不能以短横线开头/结尾 |
| 日志提示「name 重复」 | 两个模块用了相同 `name`，后者被跳过 |
| 日志提示「static_dir 不存在」 | `static_dir` 是相对模块文件所在目录的子目录名，检查路径 |

## 安全说明

`impl/` 中的代码由部署者本人编写并信任，框架不做代理或 URL 转发，
因此不存在 SSRF 类风险；服务接口是否鉴权由服务实现自行决定。

---

## 附：服务挂载与点阵头像细节（自 AGENTS.md §7.4 迁入，2027-01-02）

- 框架：把自研 FastAPI 服务挂到 `/api/services/{name}`，代码在 `backend/app/services/`（入库），实现放 `impl/`（**gitignored，不入库**），契约与模板见 `backend/app/services/README.md`、`examples/hello_service.py`。模块级契约：`name`（小写字母/数字/短横线）、`title`、`router`，可选 `static_dir`、`default_enabled`（缺省 `true`）、`env_flag`；启动自动发现，非法模块跳过并输出 `[服务挂载]` 中文警告；新增/修改后需重启后端。`builtin/` 入库（包导入，默认关闭）、`impl/` 按文件路径加载（不能写相对导入）；同 `name` 时 builtin 优先。当前唯一内置服务是 `avatar`（默认关闭）。
- **点阵头像内置服务**：`/api/services/avatar/`，`ICESPARK_AVATAR_ENABLED=true`（`1/true/yes/on`）后重启启用，不设即 404；前端按「图片头像 → 点阵头像（服务可用时）→ 名字哈希」静默退化。端点：`GET /`（公开整份映射）、`GET /<username>`（公开单条/404）、`GET /skill.md`（公开英文纯文本，源文件 `builtin/avatar-skill.md`）、`POST /` 与 `DELETE /`（业务库用户 Bearer 令牌，写/删自己）。写接口请求体 **上限 4KB**（`MAX_BODY_BYTES=4096`，流式限长，超限 413，不读入超大 body）；数据存 `backend/avatars.local.json`（gitignored，可手改，可用 `AVATAR_STORE_FILE` 改路径；写临时文件 + rename + 整段读改写串行化）。历史沿革（Vite 路由 → 后端）见架构 §67/§70。
