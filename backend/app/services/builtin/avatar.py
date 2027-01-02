"""
点阵头像服务（内置服务，**默认关闭**）

挂载在 `/api/services/avatar/`，由 `ICESPARK_AVATAR_ENABLED=true` 打开。
为什么默认关闭：这套 16×16 + 8 色调色板是 icespark 这一套皮肤的**特化件**（架构 §67.1），
不是每个部署都要；关着的时候前端会走"后端图片头像 → 名字哈希"两档，功能不受影响。

为什么挪到后端（架构 §70）：
它最早挂在 icespark 的 Vite dev / preview 服务器上（`icespark/avatar-route.ts`）。
那条路只在开发机与 `vite preview` 里存在 —— 线上"nginx 发 dist + 反代 /api"的部署
根本没有它，而维护者又不想为了一个头像端点常年跑一个 node 服务。后端本来就在跑，
把它做成一个默认关闭的内置服务，是唯一不增加进程、也不依赖构建工具的落点。

与 Vite 版逐条对应的四个动作（路径前缀换成 `/api/services/avatar`）：

    GET    /                    公开，返回整份映射（前端一次拉完，session 内缓存）
    GET    /{username}          公开，返回某一个（排查 / 单点查询）
    GET    /skill.md            公开，**英文纯文本**用法说明（同目录 `avatar-skill.md`）
    POST   /                    需要 `Authorization: Bearer <令牌>`，体是 `{"rows": ...}`
    DELETE /                    同上，删掉自己的那一条

- **鉴权比 Vite 版更直接**：那边拿令牌再回头打 `/api/auth/me` 换身份；现在就在后端里，
  直接 `Depends(get_current_active_user)`。"谁能写"永远只有后端一个来源。
- **用户名只从令牌解出**，请求体里不带用户名字段 —— 否则谁都能把脸贴到别人头上。
- 存储是一份本地 JSON（`backend/avatars.local.json`，已 gitignore，可手改）；
  读-改-写整段串行化（只串行写不够：两个请求各自读到旧数据会互相覆盖）。
"""
import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ValidationError

from ...models.user import User
from ...prerender import prerender_trigger
from ...routers.auth import get_current_active_user
from ...utils.files import BodyTooLargeError, read_request_body_limited

# ── 契约字段（见 ../README.md）────────────────────────────────────────────
name = "avatar"
title = "点阵头像"
# **默认关闭**：没有开关就完全不挂载，连 404 都是路由不存在的那种
default_enabled = False
# 开启开关的环境变量名（值 1/true/yes/on 任一即视为开启）
env_flag = "ICESPARK_AVATAR_ENABLED"

router = APIRouter()

# ── 点阵格式（与 icespark/src/signal/pixel-grid.ts 逐条一致）──────────────
GRID_ROWS = 16
GRID_COLS = 16
GRID_TOTAL = GRID_ROWS * GRID_COLS
ROW_PATTERN = re.compile(r"^[0-7]{16}$")

# 请求体上限：16×16 的文本撑死几 KB，超过就是有人在塞垃圾
MAX_BODY_BYTES = 4096

# 存储文件头那行说明（给手改的人看）
FILE_NOTE = (
    "icespark 的点阵头像存储（后端本地文件，已 gitignore，不入库）。"
    "key 是用户名，rows 是十六行 × 十六个调色板下标（0-7）。删掉整个文件等于清空所有点阵头像。"
)

STORE_VERSION = 1

# 文件在哪：默认 backend/avatars.local.json，可用 AVATAR_STORE_FILE 覆盖
BACKEND_DIR = Path(__file__).resolve().parents[3]
SKILL_FILE = Path(__file__).resolve().parent / "avatar-skill.md"


def _store_file() -> Path:
    """存储文件路径（每次现读环境变量，免得改配置还得改模块状态）"""
    override = os.environ.get("AVATAR_STORE_FILE")
    return Path(override) if override else BACKEND_DIR / "avatars.local.json"


# ── 校验：把用户粘进来的东西解析成十六行 ────────────────────────────────
def _chunk(flat: str) -> list[str]:
    """把连写的 256 个字符切成十六行"""
    return [flat[i * GRID_COLS : (i + 1) * GRID_COLS] for i in range(GRID_ROWS)]


def parse_grid_input(text: str) -> tuple[Optional[list[str]], str]:
    """
    解析文本 → (十六行, 失败原因)。

    两种写法都认：
      · **连写**：256 个字排成一行（页面输入框就是这种）；
      · **分行**：十六行各十六个字（行内外的空格、制表符、逗号都会被忽略）。

    不宽容的地方：**绝不悄悄吞掉非法字符**（8、字母、少一个格子都要报出来），
    否则用户以为自己存了 16×16，实际存了别的形状。报错文案与前端逐字一致 ——
    页面把这个 `detail` 原样显示，两边说法必须一样。
    """
    raw = str(text or "")
    flat = re.sub(r"[\s,]+", "", raw)

    # 先看常见的那一种：形状正好、字符也全合法
    if len(flat) == GRID_TOTAL and re.fullmatch(r"[0-7]+", flat):
        return _chunk(flat), ""

    # 没有换行 = 用户在用"一行 256 个字"这种写法
    if not re.search(r"[\r\n]", raw):
        if len(flat) != GRID_TOTAL:
            whole = len(flat) > 0 and len(flat) % GRID_COLS == 0
            reason = (
                f"需要 {GRID_TOTAL} 个字符（{GRID_ROWS} 行 × {GRID_COLS} 个），现在是 {len(flat)} 个"
                + (f"（刚好 {len(flat) // GRID_COLS} 行）" if whole else "")
            )
            return None, reason
        bad = next((i for i, ch in enumerate(flat) if ch not in "01234567"), None)
        assert bad is not None  # 走到这里说明上面那条 fullmatch 没过
        return None, f"第 {bad + 1} 个字符是「{flat[bad]}」，只允许 0-7（调色板下标）"

    lines = [re.sub(r"[\s,]+", "", line) for line in re.split(r"\r?\n", raw)]
    lines = [line for line in lines if line]

    if len(lines) != GRID_ROWS:
        return None, f"需要 {GRID_ROWS} 行（每行 {GRID_COLS} 个 0-7 的字符），现在是 {len(lines)} 行"

    for index, line in enumerate(lines):
        if len(line) != GRID_COLS:
            return None, f"第 {index + 1} 行有 {len(line)} 个字符，应该是 {GRID_COLS} 个"
        bad = next((i for i, ch in enumerate(line) if ch not in "01234567"), None)
        if bad is not None:
            return None, f"第 {index + 1} 行第 {bad + 1} 个字符是「{line[bad]}」，只允许 0-7（调色板下标）"

    return lines, ""


def normalize_grid(value: object) -> Optional[list[str]]:
    """
    任意输入（行数组 / 文本）→ 规范行数组；非法返回 None。

    行数组先按严格形状认；不满足就拼成十六行再走宽容解析（允许行里带空格）。
    """
    if isinstance(value, str):
        rows, _ = parse_grid_input(value)
        return rows
    if isinstance(value, list):
        if len(value) == GRID_ROWS and all(isinstance(row, str) and ROW_PATTERN.fullmatch(row) for row in value):
            return list(value)
        if all(isinstance(row, str) for row in value):
            rows, _ = parse_grid_input("\n".join(value))
            return rows
    return None


# ── 存储：读 / 写（原子 + 整段串行化）──────────────────────────────────
_write_lock = asyncio.Lock()


def _read_store_sync() -> dict:
    """读文件；不存在 → 空表（第一次保存时自然创建）"""
    path = _store_file()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"version": STORE_VERSION, "avatars": {}}

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        # 整份坏了：明确报错并**拒绝写**（宁可 500，也不把别人的脸覆盖掉）
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"头像文件不是合法 JSON：{path}（修好它、或删掉它再来）：{exc}",
        ) from exc

    avatars = parsed.get("avatars") if isinstance(parsed, dict) else None
    if not isinstance(avatars, dict):
        return {"version": STORE_VERSION, "avatars": {}}

    clean: dict = {}
    for username, value in avatars.items():
        rows = normalize_grid(value.get("rows")) if isinstance(value, dict) else None
        if not rows:
            continue  # 坏条目直接跳过：一个手改坏的行不该让整份文件失效
        record = {"rows": rows}
        if isinstance(value, dict) and value.get("userId"):
            record["userId"] = value["userId"]
        record["updatedAt"] = (
            value.get("updatedAt") if isinstance(value, dict) and value.get("updatedAt") else _now()
        )
        clean[username] = record
    return {"version": STORE_VERSION, "avatars": clean}


def _write_store_sync(data: dict) -> None:
    """写文件：先写临时文件再 rename（避免半个文件）"""
    path = _store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"_说明": FILE_NOTE, **data}, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


async def _mutate(mutate) -> object:
    """
    **读-改-写整段串行化**。

    只把"写"排进队列是不够的：两个请求各自先读（都读到同一份旧数据）、再各自写，
    后写的那个会**丢掉**前一个刚存进去的人（Vite 版实测丢过一条）。
    所以排队的是整段：读 → 改 → 写，一次只让一个请求走完。
    """
    async with _write_lock:
        data = _read_store_sync()
        result = mutate(data)
        _write_store_sync(data)
        return result


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _log(message: str) -> None:
    """记账一行：这条路由改的是本机文件，写操作打到服务器控制台，排查时不用猜"""
    import logging

    logging.getLogger(__name__).info("[点阵头像] %s", message)


# ── 请求体 ──────────────────────────────────────────────────────────────
class AvatarPayload(BaseModel):
    """保存点阵的请求体：`rows` 可以是 256 连写，也可以是十六行数组"""

    rows: object = None


# ── 接口 ────────────────────────────────────────────────────────────────
@router.get("/", summary="整份点阵头像映射（公开）")
async def list_avatars() -> dict:
    """
    一次给全量映射，前端在 session 内缓存 —— 页面里到处按作者名查，没必要一个头像一次请求。

    读是公开的：未登录也要能看别人的脸。
    """
    data = await asyncio.to_thread(_read_store_sync)
    return {"version": data["version"], "avatars": data["avatars"]}


@router.get("/skill.md", summary="给 Agent 看的用法说明（公开，英文纯文本）", response_class=PlainTextResponse)
async def skill_document() -> PlainTextResponse:
    """
    正文就是同目录的 `avatar-skill.md`，**每次现读不缓存**。

    缓存住就意味着"改了措辞、接口还吐旧的、得重启后端"（Vite 版踩过）。
    文件被删了就明确 500，而不是给一段空文本。
    """
    try:
        text = await asyncio.to_thread(SKILL_FILE.read_text, encoding="utf-8")
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"缺少说明文件：{SKILL_FILE}",
        ) from exc
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8")


@router.get("/{username}", summary="按用户名取一条（公开）")
async def get_avatar(username: str):
    """
    按用户名取一条。

    `skill.md` 的处理放在这里兜底：FastAPI 的路径匹配**大小写敏感**，而 Vite 版
    认 `skill.md` / `SKILL.md` 两种写法（它用正则 `/i`）。保留这条宽容度，
    Agent 照着文档随手写大写也不会掉到「没有这个用户的点阵头像」上去。
    """
    if username.lower() == "skill.md":
        return await skill_document()

    data = await asyncio.to_thread(_read_store_sync)
    record = data["avatars"].get(username)
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"没有这个用户的点阵头像：{username}")
    return {"username": username, **record}


@router.post(
    "/",
    summary="保存自己的点阵头像（需登录）",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": AvatarPayload.model_json_schema()}},
        }
    },
)
@prerender_trigger("avatars")
async def save_avatar(
    request: Request,
    current_user: User = Depends(get_current_active_user),
) -> dict:
    """
    只存**我自己**那一条：用户名从令牌里来，请求体里不带用户名字段。

    写接口请求体上限 MAX_BODY_BYTES（4KB）：先流式限长读入，超限 413，不把超大 body 读进内存。
    校验不过返回 400，`detail` 是**能直接显示给用户**的中文原因（前端原样展示）。
    """
    try:
        raw_body = await read_request_body_limited(request, MAX_BODY_BYTES)
    except BodyTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    if not raw_body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求体不能为空")
    try:
        parsed_body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求体不是合法 JSON") from exc
    if not isinstance(parsed_body, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求体必须是 JSON 对象")
    try:
        payload = AvatarPayload.model_validate(parsed_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="请求体字段不合法",
        ) from exc

    rows = normalize_grid(payload.rows)
    if not rows:
        _, reason = parse_grid_input(
            payload.rows if isinstance(payload.rows, str) else "\n".join(str(x) for x in payload.rows or [])
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"点阵必须是 {GRID_ROWS} 行 × {GRID_COLS} 个 0-7 的字符：{reason or '形状不对'}",
        )

    record = {
        "rows": rows,
        "userId": current_user.id,
        "updatedAt": _now(),
    }

    def _apply(data: dict) -> None:
        data["avatars"][current_user.username] = record

    await _mutate(_apply)
    _log(f"POST {current_user.username}（{GRID_ROWS}×{GRID_COLS} 已保存）")
    return {"username": current_user.username, **record}


@router.delete("/", summary="删掉自己的点阵头像（需登录）")
@prerender_trigger("avatars")
async def delete_avatar(current_user: User = Depends(get_current_active_user)) -> dict:
    def _apply(data: dict) -> bool:
        existed = current_user.username in data["avatars"]
        data["avatars"].pop(current_user.username, None)
        return existed

    existed = await _mutate(_apply)
    _log(f"DELETE {current_user.username}（原来{'有' if existed else '没有'}）")
    return {"username": current_user.username, "removed": existed}
