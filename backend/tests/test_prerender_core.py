"""
独立 SEO 预渲染模块 · 核心单元测试（不依赖业务库）

覆盖：
- Settings 新配置项默认值 / 环境变量覆盖 / 钳制校验；旧名 SEO_ENABLED 不存在
- 路由白名单 / 中文与特殊字符编码 / 路径安全（防穿越、`//`、前导点、控制字符、超长）
- seo.siteUrl 规范化 / 空与非法值 / sitemap XML 与 robots.txt 生成
- manifest 读写 / 原子写 / 目录内路径校验 / 孤儿文件与临时文件清理
- 渲染 CLI 调用层（真实子进程桩）：契约解析、错误语义、超时杀进程组、无 shell 注入、脱敏
- 触发装饰器（成功后标脏、异常不触发、注册覆盖）与调度器间隔钳制/启停
- 开关关闭/业务库未就绪/渲染器未配置/输出目录不可用时的安全跳过
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.prerender import scheduler as scheduler_module
from app.prerender import trigger as trigger_module
from app.prerender.renderer import RendererClient, RendererError, extract_build_id
from app.prerender.routes import (
    PAGE_ABOUT,
    PAGE_HOME,
    PAGE_LINKS,
    PAGE_POST,
    PAGE_POSTS,
    STATIC_ROUTES,
    is_safe_rel_path,
    is_safe_segment,
    post_file,
    post_route,
    user_file,
    user_route,
)
from app.prerender.service import PrerenderService, resolve_output_dir
from app.prerender.sitemap import (
    build_robots,
    build_sitemap,
    extract_seo_settings,
    normalize_site_url,
    page_url,
    xml_escape,
)
from app.prerender.storage import (
    MANIFEST_NAME,
    atomic_write_bytes,
    cleanup_temp_files,
    file_matches,
    list_orphan_html,
    load_manifest,
    resolve_under,
    save_manifest,
    sha256_bytes,
)
from tests.prerender_test_helpers import (
    STUB_PATH,
    make_settings,
    read_jsonl,
    stub_command,
)


# ───────────────────────── Settings ─────────────────────────


def _clean_prerender_env(monkeypatch) -> None:
    for key in (
        "PRERENDER_OUTPUT_DIR",
        "PRERENDER_RENDERER_COMMAND",
        "PRERENDER_RENDERER_DIST_DIR",
        "PRERENDER_RENDERER_SSR_ENTRY",
        "PRERENDER_SCAN_INTERVAL_SECONDS",
        "PRERENDER_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(key, raising=False)


def test_settings_prerender_defaults_and_no_legacy_name(monkeypatch):
    _clean_prerender_env(monkeypatch)
    base = Settings(_env_file=None, SECRET_KEY="unit-secret")
    assert base.PRERENDER_OUTPUT_DIR == "./prerender"
    assert base.PRERENDER_RENDERER_COMMAND == "node ../icespark/ssr/cli.mjs"
    assert base.PRERENDER_RENDERER_DIST_DIR == ""
    assert base.PRERENDER_RENDERER_SSR_ENTRY == ""
    assert base.PRERENDER_SCAN_INTERVAL_SECONDS == 60
    assert base.PRERENDER_TIMEOUT_SECONDS == 60
    assert "SEO_ENABLED" not in Settings.model_fields
    assert not hasattr(base, "SEO_ENABLED")


def test_settings_prerender_env_overrides_and_validation(monkeypatch):
    _clean_prerender_env(monkeypatch)
    monkeypatch.setenv("PRERENDER_OUTPUT_DIR", "  /srv/prerender  ")
    monkeypatch.setenv("PRERENDER_RENDERER_COMMAND", "  node /opt/ssr/cli.mjs  ")
    monkeypatch.setenv("PRERENDER_RENDERER_DIST_DIR", "/opt/icespark/dist")
    monkeypatch.setenv("PRERENDER_RENDERER_SSR_ENTRY", "/opt/icespark/dist-ssr/entry-server.js")
    monkeypatch.setenv("PRERENDER_SCAN_INTERVAL_SECONDS", "15")
    monkeypatch.setenv("PRERENDER_TIMEOUT_SECONDS", "120")
    settings = Settings(_env_file=None, SECRET_KEY="unit-secret")
    assert settings.PRERENDER_OUTPUT_DIR == "/srv/prerender"
    assert settings.PRERENDER_RENDERER_COMMAND == "node /opt/ssr/cli.mjs"
    assert settings.PRERENDER_RENDERER_DIST_DIR == "/opt/icespark/dist"
    assert settings.PRERENDER_RENDERER_SSR_ENTRY == "/opt/icespark/dist-ssr/entry-server.js"
    assert settings.PRERENDER_SCAN_INTERVAL_SECONDS == 15
    assert settings.PRERENDER_TIMEOUT_SECONDS == 120


@pytest.mark.parametrize(
    "raw,expected",
    [("0", 1), ("-5", 1), ("1", 1), ("999999", 86400), ("60", 60)],
)
def test_settings_prerender_scan_interval_clamped(monkeypatch, raw, expected):
    _clean_prerender_env(monkeypatch)
    monkeypatch.setenv("PRERENDER_SCAN_INTERVAL_SECONDS", raw)
    assert Settings(_env_file=None, SECRET_KEY="unit-secret").PRERENDER_SCAN_INTERVAL_SECONDS == expected


@pytest.mark.parametrize(
    "raw,expected",
    [("0", 1), ("-1", 1), ("2", 2), ("999999", 600), ("30", 30)],
)
def test_settings_prerender_timeout_clamped(monkeypatch, raw, expected):
    _clean_prerender_env(monkeypatch)
    monkeypatch.setenv("PRERENDER_TIMEOUT_SECONDS", raw)
    assert Settings(_env_file=None, SECRET_KEY="unit-secret").PRERENDER_TIMEOUT_SECONDS == expected


def test_settings_prerender_blank_values_fall_back(monkeypatch):
    _clean_prerender_env(monkeypatch)
    monkeypatch.setenv("PRERENDER_OUTPUT_DIR", "   ")
    monkeypatch.setenv("PRERENDER_RENDERER_COMMAND", "   ")
    settings = Settings(_env_file=None, SECRET_KEY="unit-secret")
    assert settings.PRERENDER_OUTPUT_DIR == "./prerender"
    assert settings.PRERENDER_RENDERER_COMMAND == ""


# ───────────────────────── 路由与路径安全 ─────────────────────────


def test_static_route_whitelist():
    assert STATIC_ROUTES[PAGE_HOME] == ("/", "index.html")
    assert STATIC_ROUTES[PAGE_POSTS] == ("/posts", "posts.html")
    assert STATIC_ROUTES[PAGE_ABOUT] == ("/about", "about.html")
    assert STATIC_ROUTES[PAGE_LINKS] == ("/links", "links.html")
    # 不包含任何私有/查询页
    for page in STATIC_ROUTES:
        assert page not in ("profile", "admin", "tasks", "write", "search")


def test_segments_safe_and_unsafe():
    for value in ["alice", "中文-slug-1", "a;b", 'a"b', "a'b", "a$(x)", "a|b", "a.b", "a-b_c~d"]:
        assert is_safe_segment(value), value
    for value in [
        "", ".", "..", "../x", "a/b", "a\\b", "a\x00b", "a\nb", "a\tb", "a\x7fb",
        "a b", "a\u00a0b", "a\u3000b", "a\u2028b", "a\ufeffb", " a", "a ",
        ".hidden", "a%2fb", "%2e%2e", "a%b", "x" * 300, "中" * 90, 123, None,
    ]:
        assert not is_safe_segment(value), repr(value)


def test_route_encoding_handles_chinese_and_special_chars():
    assert post_route("把站点画成星座") == "/post/%E6%8A%8A%E7%AB%99%E7%82%B9%E7%94%BB%E6%88%90%E6%98%9F%E5%BA%A7"
    route = post_route('a;b$()|"q\'x')
    assert " " not in route and ";" not in route and "$" not in route and '"' not in route
    assert route.startswith("/post/a%3Bb%24%28%29%7C%22q%27x")
    assert user_route("用户;名") == "/user/%E7%94%A8%E6%88%B7%3B%E5%90%8D"
    assert post_file("中文") == "post/中文.html"
    assert post_file("../x") is None
    assert post_file("a/b") is None
    assert post_file("a b") is None
    assert post_file("中" * 90) is None
    assert user_file("alice") == "user/alice.html"
    assert user_file("..") is None
    assert user_file(".hidden") is None
    assert user_file("用户 名") is None


def test_safe_rel_path_whitelist():
    for rel in [
        "index.html", "posts.html", "about.html", "links.html",
        "post/中文.html", "user/alice.html", "post/a;b$()|.html",
    ]:
        assert is_safe_rel_path(rel), rel
    for rel in [
        "", "/abs/index.html", "../index.html", "post/../index.html", "post/../evil.html",
        "post/a/b.html", "post/x.txt", "post/.hidden.html", "post/a\\b.html", "post/a\x00.html",
        "post/a b.html", "user/user name.html",
        "manifest.json", "sitemap.xml", "robots.txt", "admin/index.html", "post/", "post/x.HTML",
        None, 123,
    ]:
        assert not is_safe_rel_path(rel), repr(rel)


# ───────────────────────── siteUrl / sitemap / robots ─────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://example.com", "https://example.com"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com///", "https://example.com"),
        ("https://example.com//", "https://example.com"),
        ("https://example.com/blog/", "https://example.com/blog"),
        ("http://localhost:8000/sub/path/", "http://localhost:8000/sub/path"),
        ("HTTPS://Example.COM/Path/", "HTTPS://Example.COM/Path"),
        ("  https://example.com  ", "https://example.com"),
    ],
)
def test_normalize_site_url_valid(raw, expected):
    assert normalize_site_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "example.com",
        "//example.com",
        "ftp://example.com",
        "javascript:alert(1)",
        "data:text/html,hi",
        "https://",
        "https://exa mple.com",
        "https://example.com/?x=1",
        "https://example.com/#frag",
        "https://example.com//x",
        "https://example.com/a/../b",
        "https://user:pass@example.com",
        "https://exam\nple.com",
        None,
        123,
    ],
)
def test_normalize_site_url_invalid_returns_empty(raw):
    assert normalize_site_url(raw) == ""


def test_extract_seo_settings_variants():
    assert extract_seo_settings(None) == (False, "")
    assert extract_seo_settings({}) == (False, "")
    assert extract_seo_settings({"seo": None}) == (False, "")
    assert extract_seo_settings({"seo": {"enabled": False, "siteUrl": "https://e.com"}}) == (False, "https://e.com")
    assert extract_seo_settings({"seo": {"enabled": True, "siteUrl": " https://e.com "}}) == (True, "https://e.com")
    assert extract_seo_settings({"seo": {"enabled": "true", "siteUrl": "https://e.com"}}) == (False, "https://e.com")
    assert extract_seo_settings({"seo": {"enabled": 1}}) == (False, "")
    assert extract_seo_settings({"seo": {"enabled": True, "siteUrl": 123}}) == (True, "")


def test_page_url_join_rules():
    assert page_url("https://example.com", "/") == "https://example.com/"
    assert page_url("https://example.com", "/posts") == "https://example.com/posts"
    assert page_url("https://example.com/blog", "/post/%E4%B8%AD") == "https://example.com/blog/post/%E4%B8%AD"
    assert "//" not in page_url("https://example.com/blog", "/about").replace("https://", "")


def test_xml_escape_and_sitemap_parse():
    assert xml_escape("a&b<c>d\"e'f") == "a&amp;b&lt;c&gt;d&quot;e&apos;f"
    entries = [
        {"route": "/", "lastmod": None},
        {"route": "/posts", "lastmod": None},
        {"route": "/about", "lastmod": None},
        {"route": "/links", "lastmod": None},
        {"route": "/post/%E6%8A%8A%E7%AB%99%E7%82%B9", "lastmod": "2027-01-02T03:04:05+00:00"},
        {"route": "/user/alice", "lastmod": None},
    ]
    text = build_sitemap("https://example.com/blog", entries)
    root = ET.fromstring(text)
    namespace = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = root.findall("s:url", namespace)
    assert len(urls) == 6
    locs = [url.find("s:loc", namespace).text for url in urls]
    assert locs == [
        "https://example.com/blog/",
        "https://example.com/blog/posts",
        "https://example.com/blog/about",
        "https://example.com/blog/links",
        "https://example.com/blog/post/%E6%8A%8A%E7%AB%99%E7%82%B9",
        "https://example.com/blog/user/alice",
    ]
    lastmods = [url.find("s:lastmod", namespace) for url in urls]
    assert all(item is None for item in lastmods[:4])
    assert lastmods[4].text == "2027-01-02T03:04:05+00:00"
    assert lastmods[5] is None
    # 同数据重复生成逐字节一致
    assert build_sitemap("https://example.com/blog", entries) == text


def test_sitemap_xml_escapes_special_url_chars():
    text = build_sitemap("https://example.com/a&b", [{"route": "/post/x", "lastmod": None}])
    assert "a&amp;b/post/x" in text
    ET.fromstring(text)


def test_robots_content_and_empty_site_url():
    robots = build_robots("https://example.com/blog")
    lines = robots.strip().splitlines()
    assert lines[0] == "User-agent: *"
    for expected in (
        "Disallow: /api/",
        "Disallow: /profile",
        "Disallow: /admin/",
        "Disallow: /tasks",
        "Disallow: /write",
        "Disallow: /search",
        "Disallow: /__prerender/",
    ):
        assert expected in lines
    assert "Sitemap: https://example.com/blog/sitemap.xml" in lines
    for public in ("/posts", "/post/", "/user/", "/about", "/links", "/assets/", "/fonts/"):
        assert f"Disallow: {public}" not in lines

    robots_empty = build_robots("")
    assert "Sitemap:" not in robots_empty
    assert "Disallow: /api/" in robots_empty
    assert build_robots("https://example.com") == build_robots("https://example.com")


# ───────────────────────── storage / manifest ─────────────────────────


def test_atomic_write_and_no_temp_leftovers(tmp_path):
    target = tmp_path / "post" / "中文.html"
    atomic_write_bytes(target, b"hello")
    assert target.read_bytes() == b"hello"
    assert oct(target.stat().st_mode & 0o777) == "0o644"
    assert list(target.parent.glob(".prerender-tmp-*")) == []
    atomic_write_bytes(target, "世界".encode("utf-8"))
    assert target.read_bytes() == "世界".encode("utf-8")
    assert list(target.parent.glob(".prerender-tmp-*")) == []
    # 目标路径是目录 → 替换失败且不残留临时文件
    bad = tmp_path / "dir-as-file"
    bad.mkdir()
    with pytest.raises(OSError):
        atomic_write_bytes(bad, b"x")
    assert list(tmp_path.glob(".prerender-tmp-*")) == []


def test_resolve_under_rejects_traversal(tmp_path):
    root = tmp_path / "out"
    root.mkdir()
    assert resolve_under(root, "index.html") == (root / "index.html").resolve()
    assert resolve_under(root, "post/中文.html") == (root / "post/中文.html").resolve()
    for rel in ("../evil.html", "post/../../evil.html", "/etc/passwd", "post/a/b.html", "manifest.json", "a\\b"):
        assert resolve_under(root, rel) is None, rel


def test_manifest_load_save_corrupt_and_safety(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    assert load_manifest(out)["pages"] == {}
    # 损坏 JSON → 空清单
    (out / MANIFEST_NAME).write_text("{bad json", encoding="utf-8")
    assert load_manifest(out)["pages"] == {}
    # 顶层非对象 → 空清单
    (out / MANIFEST_NAME).write_text("[]", encoding="utf-8")
    assert load_manifest(out)["pages"] == {}
    # 非法路径条目被丢弃；合法条目保留
    (out / MANIFEST_NAME).write_text(
        json.dumps(
            {
                "version": 1,
                "templateVersion": 1,
                "buildId": "/assets/a.js",
                "siteUrl": "https://example.com",
                "generatedAt": "2027-01-01T00:00:00+00:00",
                "pages": {
                    "index.html": {"path": "index.html", "hash": "sha256:x"},
                    "../evil.html": {"path": "../evil.html"},
                    "post/../../x.html": {"path": "x"},
                    "manifest.json": {"path": "manifest.json"},
                    "post/ok.html": {"path": "post/ok.html"},
                    "post/bad.txt": {},
                    "post/notdict.html": "x",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    manifest = load_manifest(out)
    assert set(manifest["pages"]) == {"index.html", "post/ok.html"}
    assert manifest["buildId"] == "/assets/a.js"

    manifest["pages"]["user/alice.html"] = {"path": "user/alice.html", "hash": "sha256:y"}
    manifest["pages"]["about.html"] = {"path": "about.html", "hash": "sha256:z"}
    save_manifest(out, manifest)
    saved = json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert list(saved["pages"]) == ["about.html", "index.html", "post/ok.html", "user/alice.html"]
    assert saved["version"] == 1 and saved["templateVersion"] == 1
    assert saved["siteUrl"] == "https://example.com"
    # 不残留临时文件
    assert list(out.glob(".prerender-tmp-*")) == []


def test_file_matches_and_orphans_and_temp_cleanup(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    target = out / "post" / "a.html"
    atomic_write_bytes(target, b"<html>ok</html>")
    data = target.read_bytes()
    entry = {"bytes": len(data), "hash": sha256_bytes(data)}
    assert file_matches(out, "post/a.html", entry) is True
    assert file_matches(out, "post/a.html", {"bytes": len(data), "hash": "sha256:bad"}) is False
    assert file_matches(out, "post/a.html", {"bytes": 1, "hash": sha256_bytes(data)}) is False
    assert file_matches(out, "post/missing.html", entry) is False
    # 符号链接视为不匹配（不跟随）
    link = out / "post" / "link.html"
    link.symlink_to(target)
    assert file_matches(out, "post/link.html", entry) is False

    (out / "user").mkdir()
    (out / "user" / "keep.html").write_text("x", encoding="utf-8")
    (out / "user" / "orphan.html").write_text("x", encoding="utf-8")
    (out / "user" / "note.txt").write_text("x", encoding="utf-8")
    (out / "stray.html").write_text("x", encoding="utf-8")
    ok = list_orphan_html(out, {"post/a.html", "user/keep.html"})
    assert ok == ["post/link.html", "user/orphan.html"]

    (out / ".prerender-tmp-abc").write_text("x", encoding="utf-8")
    (out / "post" / ".prerender-tmp-def").write_text("x", encoding="utf-8")
    cleanup_temp_files(out)
    assert list(out.rglob(".prerender-tmp-*")) == []


def test_resolve_output_dir_relative_to_backend(tmp_path):
    settings = SimpleNamespace(PRERENDER_OUTPUT_DIR="./prerender")
    resolved = resolve_output_dir(settings)
    assert resolved.is_absolute()
    assert resolved.name == "prerender"
    assert resolved.parent.name == "backend"
    custom = tmp_path / "custom"
    assert resolve_output_dir(SimpleNamespace(PRERENDER_OUTPUT_DIR=str(custom))) == custom.resolve()
    assert resolve_output_dir(SimpleNamespace(PRERENDER_OUTPUT_DIR="  ")).name == "prerender"


# ───────────────────────── RendererClient（真实子进程桩） ─────────────────────────


def test_extract_build_id_variants():
    assert extract_build_id('<script type="module" crossorigin src="/assets/index-abc.js"></script>') == "/assets/index-abc.js"
    assert extract_build_id("<script src='/assets/other.js'></script>") is None
    assert extract_build_id('<script src="/x.js"></script><script type="module" src="/assets/m.js"></script>') == "/assets/m.js"
    assert extract_build_id("") is None
    assert extract_build_id(None) is None


def test_renderer_detect_build_id_from_cli_layout_and_override(tmp_path):
    icespark = tmp_path / "icespark"
    (icespark / "ssr").mkdir(parents=True)
    (icespark / "dist").mkdir()
    cli = icespark / "ssr" / "cli.mjs"
    cli.write_text("// fake cli\n", encoding="utf-8")
    (icespark / "dist" / "index.html").write_text(
        '<!doctype html><html><head>'
        '<link rel="stylesheet" crossorigin href="/assets/index-old.css">'
        '<script type="module" crossorigin src="/assets/index-old.js"></script>'
        "</head></html>",
        encoding="utf-8",
    )
    settings = make_settings(tmp_path, command=f"python {STUB_PATH} {cli}")
    client = RendererClient(settings_getter=lambda: settings)
    assert client.detect_build_id() == "/assets/index-old.js"

    # 显式配置 dist（目录本身或站点根目录）
    other = tmp_path / "build"
    (other / "dist").mkdir(parents=True)
    (other / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/index-new.css">'
        '<script type="module" src="/assets/index-new.js"></script>',
        encoding="utf-8",
    )
    settings2 = make_settings(tmp_path, command=f"python {STUB_PATH}", dist_dir=str(other))
    client2 = RendererClient(settings_getter=lambda: settings2)
    assert client2.detect_build_id() == "/assets/index-new.js"
    assert client2.dist_dir() == (other / "dist").resolve()
    settings3 = make_settings(tmp_path, command=f"python {STUB_PATH}", dist_dir=str(other / "dist"))
    client3 = RendererClient(settings_getter=lambda: settings3)
    assert client3.detect_build_id() == "/assets/index-new.js"
    assert client3.dist_dir() == (other / "dist").resolve()
    # 找不到 dist / index.html → None（不抛）
    settings4 = make_settings(tmp_path, command=f"python {STUB_PATH}", dist_dir=str(tmp_path / "nope"))
    assert RendererClient(settings_getter=lambda: settings4).detect_build_id() is None
    assert RendererClient(settings_getter=lambda: make_settings(tmp_path)).detect_build_id() is None

    # 站点根目录（根同时有源码 index.html 与 dist/）：优先取 <root>/dist，不误读源码入口
    srcroot = tmp_path / "srcroot"
    (srcroot / "dist").mkdir(parents=True)
    (srcroot / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/src/main.ts"></script></head></html>',
        encoding="utf-8",
    )
    (srcroot / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/index-src.css">'
        '<script type="module" src="/assets/index-src.js"></script>',
        encoding="utf-8",
    )
    settings5 = make_settings(tmp_path, command=f"python {STUB_PATH}", dist_dir=str(srcroot))
    client5 = RendererClient(settings_getter=lambda: settings5)
    assert client5.dist_dir() == (srcroot / "dist").resolve()
    assert client5.detect_build_id() == "/assets/index-src.js"

    # 只有源码 index.html、未构建 dist → 不把 /src/main.ts 当构建号
    unbuilt = tmp_path / "unbuilt"
    unbuilt.mkdir()
    (unbuilt / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/src/main.ts"></script></head></html>',
        encoding="utf-8",
    )
    settings6 = make_settings(tmp_path, command=f"python {STUB_PATH}", dist_dir=str(unbuilt))
    assert RendererClient(settings_getter=lambda: settings6).detect_build_id() is None

    # 部署根目录（仅含 dist/、根无 index.html）→ 取 <root>/dist
    deploy = tmp_path / "deploy"
    (deploy / "dist").mkdir(parents=True)
    (deploy / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/index-deploy.css">'
        '<script type="module" src="/assets/index-deploy.js"></script>',
        encoding="utf-8",
    )
    settings7 = make_settings(tmp_path, command=f"python {STUB_PATH}", dist_dir=str(deploy))
    client7 = RendererClient(settings_getter=lambda: settings7)
    assert client7.dist_dir() == (deploy / "dist").resolve()
    assert client7.detect_build_id() == "/assets/index-deploy.js"


def test_renderer_dist_override_passes_resolved_dist_to_cli(tmp_path, monkeypatch):
    log_path = tmp_path / "stub.jsonl"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    payload = {"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/", "data": {}}]}

    def run(dist_override: str) -> list[str]:
        if log_path.exists():
            log_path.unlink()
        settings = make_settings(tmp_path, command=stub_command(), dist_dir=dist_override)
        client = RendererClient(settings_getter=lambda: settings)
        asyncio.run(client.render(payload))
        entries = [item for item in read_jsonl(log_path) if item["event"] == "invoke"]
        return entries[0]["argv"]

    # 部署根目录（仅含 dist/）→ --dist 必须是 <root>/dist
    deploy = tmp_path / "deploy"
    (deploy / "dist").mkdir(parents=True)
    (deploy / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/a.css"><script type="module" src="/assets/a.js"></script>',
        encoding="utf-8",
    )
    argv = run(str(deploy))
    assert argv[argv.index("--dist") + 1] == str((deploy / "dist").resolve())

    # icespark 源码根（根有源码 index.html + dist/）→ --dist 必须是 <root>/dist
    srcroot = tmp_path / "srcroot"
    (srcroot / "dist").mkdir(parents=True)
    (srcroot / "index.html").write_text(
        '<script type="module" src="/src/main.ts"></script>', encoding="utf-8"
    )
    (srcroot / "dist" / "index.html").write_text(
        '<link rel="stylesheet" href="/assets/b.css"><script type="module" src="/assets/b.js"></script>',
        encoding="utf-8",
    )
    argv = run(str(srcroot))
    assert argv[argv.index("--dist") + 1] == str((srcroot / "dist").resolve())

    # 直接指向构建目录（dist 本身）→ --dist 原样（解析为绝对路径）
    argv = run(str(srcroot / "dist"))
    assert argv[argv.index("--dist") + 1] == str((srcroot / "dist").resolve())

    # 未配置 override → 不传 --dist（沿用 CLI 自身默认 / 包装脚本转发）
    argv = run("")
    assert "--dist" not in argv


def test_renderer_command_parsing_and_overrides(tmp_path):
    empty = make_settings(tmp_path, command="   ")
    assert RendererClient(settings_getter=lambda: empty).command_argv() is None
    bad_quote = make_settings(tmp_path, command="node 'unclosed")
    assert RendererClient(settings_getter=lambda: bad_quote).command_argv() is None
    settings = make_settings(tmp_path, command="node /opt/cli.mjs", dist_dir="/opt/dist", ssr_entry="/opt/entry.js")
    client = RendererClient(settings_getter=lambda: settings)
    assert client.command_argv() == ["node", "/opt/cli.mjs"]
    assert client.timeout_seconds() == 30
    assert RendererClient(settings_getter=lambda: make_settings(tmp_path, timeout=0)).timeout_seconds() == 1
    assert RendererClient(settings_getter=lambda: make_settings(tmp_path, timeout=99999)).timeout_seconds() == 600


def test_renderer_success_stub_contract(tmp_path, monkeypatch):
    log_path = tmp_path / "stub.jsonl"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    monkeypatch.setenv("PRERENDER_STUB_BUILD_ID", "/assets/index-xyz.js")
    settings = make_settings(tmp_path, command=stub_command(), dist_dir=str(tmp_path / "dist"), ssr_entry=str(tmp_path / "entry.js"))
    client = RendererClient(settings_getter=lambda: settings)
    payload = {
        "version": 1,
        "siteConfig": {"seo": {"enabled": True, "siteUrl": "https://example.com"}},
        "avatars": {"map": {}, "state": "unavailable"},
        "jobs": [
            {"route": "/", "data": {"posts": [], "total": 0, "stats": {"agent_count": 0, "post_count": 0, "total_views": 0}, "groups": [], "tags": []}},
            {"route": "/about", "data": {}},
        ],
    }
    output = asyncio.run(client.render(payload))
    assert output.build_id == "/assets/index-xyz.js"
    assert [item["route"] for item in output.results] == ["/", "/about"]
    assert output.results[0]["page"] == "home" and output.results[0]["file"] == "index.html"
    assert "<html" in output.results[0]["html"]

    entries = [item for item in read_jsonl(log_path) if item["event"] == "invoke"]
    assert len(entries) == 1
    argv = entries[0]["argv"]
    assert argv[argv.index("--job") + 1].endswith("job.json")
    assert argv[argv.index("--dist") + 1] == str((tmp_path / "dist").resolve())
    assert argv[argv.index("--ssr") + 1] == str((tmp_path / "entry.js").resolve())
    assert entries[0]["job"] == payload
    # 作业临时目录已清理
    assert not Path(argv[argv.index("--job") + 1]).exists()


def test_renderer_error_semantics_and_redaction(tmp_path, monkeypatch):
    settings = make_settings(tmp_path, command=stub_command())
    client = RendererClient(settings_getter=lambda: settings)

    monkeypatch.setenv("PRERENDER_STUB_MODE", "fail-route:/about")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(client.render({"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/about", "data": {}}]}))
    error = exc_info.value
    assert error.code == "INVALID_DATA" and error.exit_code == 1
    assert error.job_index == 0 and error.route == "/about"

    monkeypatch.setenv("PRERENDER_STUB_MODE", "global-fail")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(client.render({"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/", "data": {}}]}))
    assert exc_info.value.code == "DIST_NOT_FOUND" and exc_info.value.exit_code == 2

    monkeypatch.setenv("PRERENDER_STUB_MODE", "leak-message")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(client.render({"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/", "data": {}}]}))
    message = exc_info.value.message
    assert "topsecret" not in message and "abc123" not in message
    assert "***" in message

    monkeypatch.setenv("PRERENDER_STUB_MODE", "bad-json")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(client.render({"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/", "data": {}}]}))
    assert exc_info.value.code == "INVALID_OUTPUT"

    monkeypatch.setenv("PRERENDER_STUB_MODE", "no-output")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(client.render({"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/", "data": {}}]}))
    assert exc_info.value.code == "INVALID_OUTPUT"

    monkeypatch.setenv("PRERENDER_STUB_MODE", "ok-false")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(client.render({"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": "/", "data": {}}]}))
    assert exc_info.value.code == "STUB_OK_FALSE"

    # 不存在的可执行文件
    missing = make_settings(tmp_path, command="definitely-not-a-real-command-xyz")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(RendererClient(settings_getter=lambda: missing).render({"jobs": [{"route": "/", "data": {}}]}))
    assert exc_info.value.code == "COMMAND_FAILED"

    # 未配置命令
    empty = make_settings(tmp_path, command="")
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(RendererClient(settings_getter=lambda: empty).render({"jobs": []}))
    assert exc_info.value.code == "RENDERER_UNCONFIGURED"


def test_renderer_timeout_kills_process_group(tmp_path, monkeypatch):
    log_path = tmp_path / "stub.jsonl"
    pid_file = tmp_path / "pids.txt"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    monkeypatch.setenv("PRERENDER_STUB_PID_FILE", str(pid_file))
    monkeypatch.setenv("PRERENDER_STUB_MODE", "hang-route:/about")
    monkeypatch.setenv("PRERENDER_STUB_SLEEP_MS", "5000")
    settings = make_settings(tmp_path, command=stub_command(), timeout=1)
    client = RendererClient(settings_getter=lambda: settings)
    started = time.monotonic()
    with pytest.raises(RendererError) as exc_info:
        asyncio.run(
            client.render(
                {
                    "version": 1,
                    "siteConfig": None,
                    "avatars": None,
                    "jobs": [{"route": "/about", "data": {}}],
                }
            )
        )
    elapsed = time.monotonic() - started
    assert exc_info.value.code == "TIMEOUT" and exc_info.value.timed_out is True
    assert elapsed < 4.0
    pids = [int(line) for line in pid_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert pids
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        alive = []
        for pid in pids:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except ProcessLookupError:
                pass
            except PermissionError:
                alive.append(pid)
        if not alive:
            break
        asyncio.run(asyncio.sleep(0.05))
    assert not alive, f"超时子进程仍存活: {alive}"


def test_renderer_argv_has_no_shell_injection(tmp_path, monkeypatch):
    log_path = tmp_path / "stub.jsonl"
    monkeypatch.setenv("PRERENDER_STUB_LOG", str(log_path))
    settings = make_settings(tmp_path, command=stub_command())
    client = RendererClient(settings_getter=lambda: settings)
    marker = Path(__file__).resolve().parents[1] / "pwned-by-shell-injection"
    if marker.exists():
        marker.unlink()
    route = post_route("x; touch pwned-by-shell-injection; $(touch pwned-by-shell-injection) | cat")
    payload = {"version": 1, "siteConfig": None, "avatars": None, "jobs": [{"route": route, "data": {}}]}
    output = asyncio.run(client.render(payload))
    assert output.results[0]["route"] == route
    assert not marker.exists()
    entries = [item for item in read_jsonl(log_path) if item["event"] == "invoke"]
    argv = entries[0]["argv"]
    assert all(";" not in token and "$(" not in token for token in argv)
    assert entries[0]["job"]["jobs"][0]["route"] == route


# ───────────────────────── 触发装饰器与注册覆盖 ─────────────────────────


def test_trigger_decorator_marks_after_success_only(monkeypatch):
    marks: list[str] = []
    monkeypatch.setattr(trigger_module, "mark_prerender_dirty", lambda scope="all": marks.append(scope))

    @trigger_module.prerender_trigger("posts")
    async def ok_handler(value: int, flag: bool = False) -> int:
        return value + (1 if flag else 0)

    @trigger_module.prerender_trigger("users")
    async def failing_handler() -> None:
        raise ValueError("boom")

    assert ok_handler.__prerender_trigger__ == "posts"
    assert failing_handler.__prerender_trigger__ == "users"
    sig = inspect.signature(ok_handler)
    assert list(sig.parameters) == ["value", "flag"]
    assert ok_handler.__name__ == "ok_handler"

    assert asyncio.run(ok_handler(1, flag=True)) == 2
    assert marks == ["posts"]
    with pytest.raises(ValueError):
        asyncio.run(failing_handler())
    assert marks == ["posts"]

    @trigger_module.prerender_trigger("sync")
    def sync_handler() -> str:
        return "ok"

    assert sync_handler() == "ok"
    assert marks == ["posts", "sync"]
    assert sync_handler.__prerender_trigger__ == "sync"


def test_trigger_registration_covers_public_write_paths():
    from app.routers import groups, links, posts, site_config, tags, upload, users
    from app.services.builtin import avatar as avatar_service
    from app import task_board

    expected = {
        posts.create_post: "posts",
        posts.update_post: "posts",
        posts.unpublish_post: "posts",
        posts.delete_post: "posts",
        posts.publish_post: "posts",
        users.update_user_me: "users",
        users.delete_user: "users",
        upload.upload_avatar: "users",
        site_config.update_site_config: "site_config",
        groups.create_group: "groups",
        groups.update_group: "groups",
        groups.delete_group: "groups",
        groups.reorder_groups: "groups",
        tags.create_tag: "tags",
        tags.update_tag: "tags",
        tags.delete_tag: "tags",
        links.create_link: "links",
        links.update_link: "links",
        links.delete_link: "links",
        avatar_service.save_avatar: "avatars",
        avatar_service.delete_avatar: "avatars",
        task_board.complete_task: "posts",
    }
    for func, scope in expected.items():
        assert getattr(func, "__prerender_trigger__", None) == scope, func
    # 只读/其他写入口不应被误标为触发（草稿评论/点赞不触发公开页重建）
    from app.routers import comments, likes
    assert not hasattr(comments.create_comment, "__prerender_trigger__")
    assert not hasattr(likes.like_post, "__prerender_trigger__")


def test_mark_dirty_does_not_spawn_tasks_before_service_start():
    from app.prerender.service import prerender_service

    async def scenario():
        prerender_service.clear_dirty()
        before = len([task for task in asyncio.all_tasks() if task.get_name() == "prerender-trigger"])
        trigger_module.mark_prerender_dirty("posts")
        trigger_module.mark_prerender_dirty("users")
        after = len([task for task in asyncio.all_tasks() if task.get_name() == "prerender-trigger"])
        assert before == 0 and after == 0
        assert prerender_service.dirty_scopes() == ["posts", "users"]
        assert prerender_service._flush_task is None
        prerender_service.clear_dirty()

    asyncio.run(scenario())


# ───────────────────────── 调度器 ─────────────────────────


def test_scheduler_interval_clamp_and_override(monkeypatch):
    scheduler = scheduler_module.PrerenderScheduler()
    settings = scheduler_module.get_settings()
    monkeypatch.setattr(settings, "PRERENDER_SCAN_INTERVAL_SECONDS", 60)
    assert scheduler.interval_seconds() == 60
    monkeypatch.setattr(settings, "PRERENDER_SCAN_INTERVAL_SECONDS", 0)
    assert scheduler.interval_seconds() == 1
    monkeypatch.setattr(settings, "PRERENDER_SCAN_INTERVAL_SECONDS", 999999)
    assert scheduler.interval_seconds() == 86400
    monkeypatch.setattr(settings, "PRERENDER_SCAN_INTERVAL_SECONDS", "bad")
    assert scheduler.interval_seconds() == 60
    assert scheduler_module.PrerenderScheduler(interval_override=0).interval_seconds() == 1
    assert scheduler_module.PrerenderScheduler(interval_override=7).interval_seconds() == 7
    assert scheduler_module.PrerenderScheduler(interval_override=999999).interval_seconds() == 86400
    assert scheduler_module.PrerenderScheduler(interval_override="x").interval_seconds() == 60


def test_scheduler_start_stop_and_run_once_uses_nonblocking_scan():
    class FakeService:
        def __init__(self):
            self.calls: list[dict] = []
            self.gate = asyncio.Event()

        async def run_scan(self, **kwargs):
            self.calls.append(kwargs)
            await self.gate.wait()
            return SimpleNamespace(rebuilt=0, failed=0, removed=0, sitemap_written=False, robots_written=False)

    async def scenario():
        service = FakeService()
        scheduler = scheduler_module.PrerenderScheduler(service=service, interval_override=3600)
        scheduler.start()
        assert scheduler.is_running is True
        first_task = scheduler._task
        scheduler.start()
        assert scheduler._task is first_task
        await asyncio.sleep(0)
        assert len(service.calls) == 1
        assert service.calls[0]["wait_for_lock"] is False
        assert service.calls[0]["triggered_by"] == ["periodic"]
        service.gate.set()
        await scheduler.stop()
        assert scheduler.is_running is False
        await scheduler.stop()

    asyncio.run(scenario())


# ───────────────────────── 服务安全跳过路径（无业务库） ─────────────────────────


def _make_service(tmp_path, *, config, adapter=None, settings=None, renderer=None, debounce=0.0):
    settings = settings or make_settings(tmp_path)
    calls: list[str] = []

    async def config_provider():
        return config() if callable(config) else config

    def adapter_provider():
        if adapter is None:
            return None
        return adapter() if callable(adapter) else adapter

    service = PrerenderService(
        settings_getter=lambda: settings,
        config_provider=config_provider,
        adapter_provider=adapter_provider,
        avatars_provider=lambda: {"map": {}, "state": "unavailable"},
        renderer=renderer,
        now_fn=lambda: __import__("datetime").datetime(2027, 1, 2, 12, 0, tzinfo=__import__("datetime").timezone.utc),
        debounce_seconds=debounce,
    )
    return service, settings, calls


def test_service_skips_when_seo_disabled_and_keeps_existing_files(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "index.html"
    existing.write_text("old-home", encoding="utf-8")
    manifest_before = (out / MANIFEST_NAME) if (out / MANIFEST_NAME).exists() else None
    assert manifest_before is None
    stat_before = existing.stat()

    class ExplodingRenderer:
        def command_argv(self):
            raise AssertionError("SEO 关闭时不应读取/调用渲染器")

    adapter = SimpleNamespace()
    service, settings, _ = _make_service(
        tmp_path, config={"seo": {"enabled": False, "siteUrl": "https://example.com"}},
        adapter=lambda: adapter, settings=make_settings(tmp_path, output_dir=out), renderer=ExplodingRenderer(),
    )
    summary = asyncio.run(service.run_scan())
    assert summary.skipped == "seo_disabled" and summary.enabled is False
    assert existing.read_text(encoding="utf-8") == "old-home"
    assert existing.stat().st_mtime_ns == stat_before.st_mtime_ns
    assert sorted(p.name for p in out.iterdir()) == ["index.html"]
    # 配置缺失/类型异常同样按关闭处理且不崩
    for bad_config in ({}, {"seo": {}}, {"seo": {"enabled": "true"}}, {"seo": None}, ["x"]):
        svc, _, _ = _make_service(tmp_path, config=bad_config, adapter=lambda: adapter, renderer=ExplodingRenderer())
        assert asyncio.run(svc.run_scan()).skipped == "seo_disabled"


def test_service_handles_config_provider_failure_as_disabled(tmp_path):
    async def bad_config():
        raise RuntimeError("config db broken")

    service = PrerenderService(
        settings_getter=lambda: make_settings(tmp_path),
        config_provider=bad_config,
        adapter_provider=lambda: None,
        avatars_provider=lambda: {"map": {}, "state": "unavailable"},
    )
    summary = asyncio.run(service.run_scan())
    assert summary.skipped == "seo_disabled"


def test_service_skips_when_biz_db_not_ready(tmp_path):
    service, _, _ = _make_service(
        tmp_path,
        config={"seo": {"enabled": True, "siteUrl": "https://example.com"}},
        adapter=None,
    )
    summary = asyncio.run(service.run_scan())
    assert summary.skipped == "biz_db_not_ready"
    assert summary.enabled is True
    assert not (tmp_path / "prerender-out").exists() or not any((tmp_path / "prerender-out").iterdir())


def test_service_skips_when_renderer_unconfigured(tmp_path):
    out = tmp_path / "out"
    adapter = SimpleNamespace()
    settings = make_settings(tmp_path, output_dir=out, command="   ")
    service, _, _ = _make_service(
        tmp_path,
        config={"seo": {"enabled": True, "siteUrl": "https://example.com"}},
        adapter=lambda: adapter,
        settings=settings,
    )
    summary = asyncio.run(service.run_scan())
    assert summary.skipped == "renderer_unconfigured"
    assert not (out / "index.html").exists()


def test_service_skips_when_output_dir_unusable(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("file", encoding="utf-8")
    adapter = SimpleNamespace()
    settings = make_settings(tmp_path, output_dir=blocker / "sub", command=stub_command())
    service, _, _ = _make_service(
        tmp_path,
        config={"seo": {"enabled": True, "siteUrl": "https://example.com"}},
        adapter=lambda: adapter,
        settings=settings,
    )
    summary = asyncio.run(service.run_scan())
    assert summary.skipped == "output_dir_error"
    assert "error" in summary.to_dict()
