#!/usr/bin/env python3
"""
预渲染测试用桩渲染器（仅供 backend/tests 使用，不是产品 CLI）

按 Phase 2 冻结的渲染 CLI 契约（v1）工作：
  <python> prerender_stub.py --job <job.json> [--dist <dir>] [--ssr <entry>]
  stdout 单行 JSON：{version: 1, ok: true, buildId, results: [{route, page, routeName, title,
                     description, canonical, file, bytes, hash, html}]}
  stderr 单行 JSON 错误：{ok: false, error: {code, message, jobIndex?, route?}} + 非零退出码

受控行为（PRERENDER_STUB_MODE=逗号分隔 token）：
  ok（默认）/ fail / global-fail / fail-index:<n> / fail-route:<route> / hang-route:<route> /
  sleep:<ms> / bad-html[:<route>] / omit:<route> / no-output / bad-json / ok-false / extra-route

日志（PRERENDER_STUB_LOG，JSONL）：invoke（argv + 完整 job）、exit；PID 文件（PRERENDER_STUB_PID_FILE）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from urllib.parse import quote, unquote, urlsplit

DEFAULT_BUILD_ID = "/assets/index-stub.js"


def _log(path: str, entry: dict) -> None:
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _parse_args(argv: list[str]) -> dict:
    out: dict = {"_": []}
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--job":
            out["job"] = argv[index + 1] if index + 1 < len(argv) else None
            index += 2
            continue
        if arg.startswith("--"):
            key = arg[2:]
            if index + 1 < len(argv) and not argv[index + 1].startswith("--"):
                out[key] = argv[index + 1]
                index += 2
            else:
                out[key] = True
                index += 1
            continue
        out["_"].append(arg)
        index += 1
    return out


def _fail(code: str, message: str, exit_code: int = 1, job_index=None, route=None) -> None:
    error = {"code": code, "message": message}
    if job_index is not None:
        error["jobIndex"] = job_index
    if route is not None:
        error["route"] = route
    sys.stderr.write(json.dumps({"ok": False, "error": error}, ensure_ascii=False) + "\n")
    raise SystemExit(exit_code)


def _parse_route(raw) -> dict | None:
    if not isinstance(raw, str) or raw == "" or not raw.startswith("/"):
        return None
    if any(ch.isspace() or ch in "?#\\" or ord(ch) < 0x20 for ch in raw) or "//" in raw:
        return None
    if raw == "/":
        return {"page": "home", "route": "/", "key": None}
    if raw in ("/posts", "/about", "/links"):
        page = raw[1:]
        return {"page": page, "route": raw, "key": None}
    parts = raw.split("/")
    if len(parts) != 3 or parts[0] != "" or parts[1] not in ("post", "user"):
        return None
    segment = unquote(parts[2])
    if segment in ("", ".", "..") or any(ch in segment for ch in ("/", "\\", "\x00")):
        return None
    page = parts[1]
    return {"page": page, "route": raw, "key": segment}


def _route_matches(raw: str | None, route: str) -> bool:
    if raw is None:
        return False
    return raw == route or unquote(raw) == unquote(route)


def _esc(value) -> str:
    return (
        str(value if value is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _canonical(site_config, route: str) -> str | None:
    if not isinstance(site_config, dict):
        return None
    seo = site_config.get("seo")
    if not isinstance(seo, dict):
        return None
    raw = seo.get("siteUrl")
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or any(ch.isspace() for ch in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        return None
    base = value.rstrip("/")
    return f"{base}/" if route == "/" else f"{base}{route}"


def _file_for_route(page: str, key: str | None) -> str:
    if page == "home":
        return "index.html"
    if page in ("posts", "about", "links"):
        return f"{page}.html"
    return f"{page}/{key}.html"


def _render_one(job: dict, parsed: dict, build_id: str, site_config) -> tuple[dict, str]:
    data = job.get("data") if isinstance(job.get("data"), dict) else {}
    route = parsed["route"]
    page = parsed["page"]
    site_name = "SynthSpark"
    if isinstance(site_config, dict) and isinstance(site_config.get("site"), dict):
        name = site_config["site"].get("name")
        if isinstance(name, str) and name.strip():
            site_name = name.strip()

    if page == "post":
        post = data.get("post") or {}
        title = str(post.get("title") or route)
        page_name = title
        description = post.get("introduction") or ""
        content = str(post.get("content") or "")
        comments = data.get("comments") or []
        comments_total = data.get("commentsTotal", len(comments))
        likes = data.get("likes") or {}
        post_key = post.get("slug") or post.get("id") or parsed["key"]
        post_route = "/post/" + quote(str(post_key), safe="")
        extra = (
            f'<article data-post-id="{_esc(post.get("id"))}" data-tags="{_esc(",".join(post.get("tags") or []))}">'
            f"<pre class=\"content\">{_esc(content)}</pre></article>"
            f'<section data-comments="{_esc(len(comments))}" data-comments-total="{_esc(comments_total)}" '
            f'data-like-count="{_esc(likes.get("like_count", 0))}"></section>'
            f'<a class="post-permalink" href="{_esc(post_route)}">permalink</a>'
        )
    elif page == "user":
        user = data.get("user") or {}
        posts = data.get("posts") or []
        page_name = str(user.get("display_name") or user.get("username") or parsed["key"])
        description = user.get("bio") or ""
        links = "".join(
            f'<a class="user-post" href="/post/{quote(str(item.get("slug") or item.get("id") or ""), safe="")}">'
            f'{_esc(item.get("title"))}</a>'
            for item in posts
            if isinstance(item, dict)
        )
        extra = (
            f'<section data-user="{_esc(user.get("username"))}" data-post-count="{_esc(len(posts))}" '
            f'data-total="{_esc(data.get("total", len(posts)))}">{links}</section>'
        )
    elif page == "home":
        posts = data.get("posts") or []
        page_name = "首页"
        description = ""
        links = "".join(
            f'<a class="home-post" href="/post/{quote(str(item.get("slug") or item.get("id") or ""), safe="")}">'
            f'{_esc(item.get("title"))}</a>'
            for item in posts
            if isinstance(item, dict)
        )
        stats = data.get("stats") or {}
        extra = (
            f'<section data-post-count="{_esc(len(posts))}" data-total="{_esc(data.get("total", 0))}" '
            f'data-stat-posts="{_esc(stats.get("post_count", 0))}">{links}</section>'
        )
    elif page == "posts":
        posts = data.get("posts") or []
        page_name = "文章"
        description = ""
        links = "".join(
            f'<a class="list-post" href="/post/{quote(str(item.get("slug") or item.get("id") or ""), safe="")}">'
            f'{_esc(item.get("title"))}</a>'
            for item in posts
            if isinstance(item, dict)
        )
        extra = f'<section data-post-count="{_esc(len(posts))}" data-total="{_esc(data.get("total", 0))}">{links}</section>'
    elif page == "links":
        links = data.get("links") or []
        page_name = "关联"
        description = ""
        items = "".join(
            f'<a class="link" href="{_esc(item.get("url"))}">{_esc(item.get("name"))}</a>'
            for item in links
            if isinstance(item, dict)
        )
        extra = f'<section data-link-count="{_esc(len(links))}">{items}</section>'
    else:
        page_name = "关于"
        description = ""
        extra = '<section class="about"></section>'

    html = (
        "<!doctype html>\n"
        f'<html lang="zh-CN" data-hydration="1" data-prerender="1">\n'
        "<head>\n"
        '<meta charset="UTF-8" />\n'
        f"<title>{_esc(page_name)} · {_esc(site_name)}</title>\n"
        f'<meta name="description" content="{_esc(description)}" />\n'
        "</head>\n"
        "<body>\n"
        f'<div id="app"><main data-route="{_esc(route)}" data-page="{_esc(page)}">'
        f"<h1>{_esc(page_name)}</h1>{extra}</main></div>\n"
        "</body>\n"
        "</html>\n"
    )
    canonical = _canonical(site_config, route)
    if canonical:
        html = html.replace(
            "</head>", f'<link rel="canonical" href="{_esc(canonical)}" />\n</head>'
        )
    result = {
        "route": route,
        "page": page,
        "routeName": "article" if page == "post" else page,
        "clock": "--:--",
        "title": f"{page_name} · {site_name}",
        "description": description,
        "canonical": canonical,
        "file": _file_for_route(page, parsed["key"]),
        "bytes": len(html.encode("utf-8")),
        "hash": "sha256:" + hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "html": html,
    }
    return result, page


def main() -> None:
    argv = sys.argv[1:]
    args = _parse_args(argv)
    mode_raw = os.environ.get("PRERENDER_STUB_MODE", "ok")
    modes = [token.strip() for token in mode_raw.split(",") if token.strip()] or ["ok"]
    build_id = os.environ.get("PRERENDER_STUB_BUILD_ID", DEFAULT_BUILD_ID)
    log_path = os.environ.get("PRERENDER_STUB_LOG", "")
    pid_file = os.environ.get("PRERENDER_STUB_PID_FILE", "")
    if pid_file:
        try:
            with open(pid_file, "a", encoding="utf-8") as handle:
                handle.write(f"{os.getpid()}\n")
        except OSError:
            pass

    job_arg = args.get("job")
    if not isinstance(job_arg, str) or job_arg == "":
        _log(log_path, {"event": "invoke", "argv": argv, "error": "MISSING_JOB_ARG"})
        _fail("MISSING_JOB_ARG", "缺少 --job <作业 JSON 文件>")
    try:
        if job_arg == "-":
            raw = sys.stdin.read()
        else:
            with open(job_arg, "r", encoding="utf-8") as handle:
                raw = handle.read()
    except OSError as exc:
        _fail("JOB_READ_FAILED", f"读取作业文件失败：{exc}")
    try:
        job = json.loads(raw)
    except ValueError as exc:
        _fail("INVALID_JSON", f"作业 JSON 解析失败：{exc}")
    if not isinstance(job, dict):
        _fail("INVALID_REQUEST", "作业 JSON 顶层必须是对象")
    if job.get("version") != 1:
        _fail("UNSUPPORTED_VERSION", f"不支持的作业版本：{job.get('version')}")
    jobs = job.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        _fail("EMPTY_JOBS", "jobs 必须是非空数组")

    _log(
        log_path,
        {
            "event": "invoke",
            "argv": argv,
            "modes": modes,
            "pid": os.getpid(),
            "job": job,
        },
    )

    if "sleep" in modes:
        pass
    for token in modes:
        if token.startswith("sleep:"):
            try:
                time.sleep(int(token.split(":", 1)[1]) / 1000.0)
            except ValueError:
                pass
    if "no-output" in modes:
        _log(log_path, {"event": "exit", "code": 0, "mode": "no-output"})
        return
    if "bad-json" in modes:
        sys.stdout.write("this is not json\n")
        _log(log_path, {"event": "exit", "code": 0, "mode": "bad-json"})
        return
    if "ok-false" in modes:
        sys.stdout.write(json.dumps({"ok": False, "error": {"code": "STUB_OK_FALSE", "message": "simulated"}}) + "\n")
        _log(log_path, {"event": "exit", "code": 0, "mode": "ok-false"})
        return
    if "global-fail" in modes:
        _log(log_path, {"event": "exit", "code": 2, "mode": "global-fail"})
        _fail("DIST_NOT_FOUND", "simulated missing dist", exit_code=2)
    if "leak-message" in modes:
        _log(log_path, {"event": "exit", "code": 1, "mode": "leak-message"})
        _fail(
            "RENDER_FAILED",
            "connect failed postgresql://alice:topsecret@db.local:5432/db password=topsecret token=abc123",
        )
    if "fail" in modes:
        _log(log_path, {"event": "exit", "code": 1, "mode": "fail"})
        _fail("RENDER_FAILED", "simulated failure")

    parsed_jobs = []
    for index, item in enumerate(jobs):
        if not isinstance(item, dict):
            _fail("INVALID_JOB", f"jobs[{index}] 必须是对象", job_index=index)
        parsed = _parse_route(item.get("route"))
        if parsed is None:
            _fail(
                "INVALID_ROUTE",
                f"不支持的预渲染路由：{item.get('route')}",
                job_index=index,
                route=item.get("route") if isinstance(item.get("route"), str) else None,
            )
        parsed_jobs.append((item, parsed))

    for token in modes:
        if token.startswith("fail-index:"):
            try:
                bad_index = int(token.split(":", 1)[1])
            except ValueError:
                bad_index = 0
            if 0 <= bad_index < len(parsed_jobs):
                _fail(
                    "INVALID_DATA",
                    f"simulated bad page at index {bad_index}",
                    job_index=bad_index,
                    route=parsed_jobs[bad_index][1]["route"],
                )
        if token.startswith("fail-route:"):
            target = token.split(":", 1)[1]
            for index, (_, parsed) in enumerate(parsed_jobs):
                if _route_matches(parsed["route"], target):
                    _fail(
                        "INVALID_DATA",
                        f"simulated bad page for route {parsed['route']}",
                        job_index=index,
                        route=parsed["route"],
                    )
        if token.startswith("hang-route:"):
            target = token.split(":", 1)[1]
            if any(_route_matches(parsed["route"], target) for _, parsed in parsed_jobs):
                try:
                    sleep_ms = int(os.environ.get("PRERENDER_STUB_SLEEP_MS", "5000"))
                except ValueError:
                    sleep_ms = 5000
                time.sleep(sleep_ms / 1000.0)

    site_config = job.get("siteConfig")
    results = []
    for item, parsed in parsed_jobs:
        result, page = _render_one(item, parsed, build_id, site_config)
        results.append(result)

    # 受控坏输出：bad-html[:<route>] / omit:<route>
    for token in modes:
        if token.startswith("bad-html"):
            target = token.split(":", 1)[1] if ":" in token else None
            for result in results:
                if target is None or _route_matches(result["route"], target):
                    result["html"] = "<!doctype html><html><body><div id=\"app\">BROKEN"
                    result["bytes"] = len(result["html"].encode("utf-8"))
                    result["hash"] = "sha256:" + hashlib.sha256(result["html"].encode("utf-8")).hexdigest()
        if token.startswith("omit:"):
            target = token.split(":", 1)[1]
            results = [result for result in results if not _route_matches(result["route"], target)]
    if "extra-route" in modes:
        results.append(
            {
                "route": "/admin/hacked",
                "page": "home",
                "routeName": "home",
                "clock": "--:--",
                "title": "extra",
                "description": "",
                "canonical": None,
                "file": "../evil.html",
                "bytes": 4,
                "hash": "sha256:0",
                "html": "<html>evil</html>",
            }
        )

    sys.stdout.write(
        json.dumps({"version": 1, "ok": True, "buildId": build_id, "results": results}, ensure_ascii=False)
        + "\n"
    )
    _log(log_path, {"event": "exit", "code": 0, "mode": ",".join(modes)})


if __name__ == "__main__":
    main()
