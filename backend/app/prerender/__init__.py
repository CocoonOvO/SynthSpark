"""
独立 SEO 预渲染模块（`app.prerender`）

与历史上下线的旧 `app.seo` / `/api/seo/*` 模块无关：本模块不注册任何 HTTP 路由、
不改 OpenAPI、不新增业务表；产物是静态预渲染文件 + `sitemap.xml` + `robots.txt`。

- 开关与站点地址：配置库 `site_config.seo.enabled` / `seo.siteUrl`（每次扫描动态读取）
- 数据：全部经 `db_manager.db`（BaseAdapter）批量取公开数据
- 渲染：调 Phase 2 SSR 渲染 CLI（纯 JSON 作业 → HTML），后端原子写入预渲染目录
- 触发：`@prerender_trigger(scope)` 仅登记/唤醒后台合并扫描；周期扫描随 FastAPI lifespan 启停
"""
from .trigger import mark_prerender_dirty, prerender_trigger
from .service import PrerenderService, ScanSummary, prerender_service
from .scheduler import PrerenderScheduler, prerender_scheduler

__all__ = [
    "PrerenderScheduler",
    "PrerenderService",
    "ScanSummary",
    "mark_prerender_dirty",
    "prerender_scheduler",
    "prerender_service",
    "prerender_trigger",
]
