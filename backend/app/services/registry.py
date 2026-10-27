"""
服务注册表：自动发现并挂载服务

两个来源，同一个契约：
- `builtin/`：**随仓库发布**的内置服务（入库）。默认**关闭**，由模块自己声明
  `default_enabled = False` + `env_flag = "XXX_ENABLED"`；把该环境变量置 true 才挂载。
  它们走包导入（`app.services.builtin.<模块名>`），因此模块内可以用相对导入。
- `impl/`：部署者自己写的服务（**gitignored**，不入库），默认开启，按文件路径加载。

服务契约（模块级变量）：
- name: str        唯一ID，仅允许小写字母/数字/短横线，决定挂载URL /api/services/{name}/
- title: str       显示名称
- router: APIRouter 业务接口
- static_dir: str  可选，UI静态目录，解析顺序：模块同名子目录（impl/{模块名}/{static_dir}）→ 模块所在目录（impl/{static_dir}）
- default_enabled: bool  可选，缺省 True；False 表示**默认关闭**（内置服务用）
- env_flag: str          可选，开启开关的环境变量名；default_enabled=False 时只有它置 true 才挂载

挂载顺序（关键）：
1. 先 include_router 挂 API 路由（精确匹配优先）
2. 再 app.mount 挂 StaticFiles（html=True，其余路径兜底，根路径自动返回 index.html）
"""
import importlib
import importlib.util
import logging
import os
import re
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

# 内置服务目录（入库；默认关闭，靠 env_flag 开启）
BUILTIN_DIR = Path(__file__).parent / "builtin"

# 服务实现目录（gitignored，部署者自行编写服务）
IMPL_DIR = Path(__file__).parent / "impl"

# 开关环境变量的「真值」写法
_TRUE_VALUES = {"1", "true", "yes", "on"}

# name 字段的合法格式：小写字母/数字/短横线
_NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _load_module(module_path: Path) -> Optional[object]:
    """按文件路径加载一个 Python 模块"""
    module_name = f"synthspark_service_{module_path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        logger.warning("[服务挂载] 无法加载模块: %s", module_path)
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        return module
    except Exception as e:
        logger.warning("[服务挂载] 模块 %s 导入失败: %s", module_path.name, e)
        return None


def _load_package_module(stem: str) -> Optional[object]:
    """
    按**包路径**导入内置服务（`app.services.builtin.<stem>`）。

    内置服务与 impl/ 的加载方式必须分开：`impl/` 用 spec_from_file_location 加载独立模块，
    `__package__` 是空的，模块里不能写相对导入；内置服务是我们自己的包，走 import_module
    才能 `from ...routers.auth import ...` 这样引用后端已有能力。
    """
    try:
        return importlib.import_module(f"{__package__}.builtin.{stem}")
    except Exception as e:
        logger.warning("[服务挂载] 内置模块 %s 导入失败: %s", stem, e)
        return None


def _truthy(value: Optional[str]) -> bool:
    """环境变量开关的真值判定（1/true/yes/on，大小写不敏感）"""
    return (value or "").strip().lower() in _TRUE_VALUES


def _validate_module(module: object) -> tuple:
    """校验服务契约，返回 (契约dict, 错误信息)"""
    name = getattr(module, "name", None)
    title = getattr(module, "title", None)
    router = getattr(module, "router", None)

    if not name or not title or not router:
        return None, f"缺少契约字段（需要 name/title/router，参考 examples/hello_service.py）"
    if not isinstance(name, str) or not _NAME_PATTERN.fullmatch(name):
        return None, f"name 非法（仅允许小写字母/数字/短横线）: {name}"
    if not isinstance(title, str):
        return None, f"title 必须是字符串: {title}"
    if not isinstance(router, APIRouter):
        return None, f"router 必须是 APIRouter 实例"

    static_dir = getattr(module, "static_dir", None)
    default_enabled = getattr(module, "default_enabled", True)
    env_flag = getattr(module, "env_flag", None)
    return {
        "name": name,
        "title": title,
        "router": router,
        "static_dir": static_dir,
        "module_path": Path(module.__file__).resolve().parent,
        "default_enabled": bool(default_enabled),
        # 只认字符串；写错类型当作没写（不影响默认关闭的语义）
        "env_flag": env_flag if isinstance(env_flag, str) and env_flag else None,
    }, None


def register_services(app: FastAPI) -> List[dict]:
    """
    扫描 `builtin/` 与 `impl/` 并挂载合法服务

    Args:
        app: FastAPI 应用实例（直接挂载到 app 上，前缀 /api/services/{name}）

    Returns:
        已注册服务元数据列表
    """
    registered: List[dict] = []
    seen_names: set = set()

    # 先内置、后 impl：同名时内置先占位，impl 会被判重复（内置是仓库自带的口径，优先）
    sources = [
        ("builtin", BUILTIN_DIR, True),
        ("impl", IMPL_DIR, False),
    ]

    for label, directory, is_builtin in sources:
        if not directory.exists():
            # 目录不存在（未配置任何服务）时正常跳过，不是错误
            logger.info("[服务挂载] 未发现 %s 目录，跳过", directory.name)
            continue

        for module_path in sorted(directory.glob("*.py")):
            if module_path.name.startswith("_"):
                continue

            module = _load_package_module(module_path.stem) if is_builtin else _load_module(module_path)
            if module is None:
                continue

            contract, error = _validate_module(module)
            if error:
                logger.warning("[服务挂载] 跳过 %s: %s", module_path.name, error)
                continue

            name = contract["name"]

            # 默认关闭的服务：只有开关环境变量置真值才挂载。
            # 关闭是**正常状态**不是错误，所以用 info 而不是 warning。
            if not contract["default_enabled"]:
                flag = contract["env_flag"]
                if not (flag and _truthy(os.environ.get(flag))):
                    logger.info(
                        "[服务挂载] 跳过内置服务 %s：默认关闭%s",
                        name,
                        f"（设 {flag}=true 启用）" if flag else "",
                    )
                    continue

            if name in seen_names:
                logger.warning("[服务挂载] 跳过 %s: name 与已有服务重复 (%s)", module_path.name, name)
                continue
            seen_names.add(name)

            prefix = f"/api/services/{name}"
            base_dir = contract["module_path"]
            static_dir = contract["static_dir"]

            # 1. 先挂 API 路由（精确匹配优先于静态挂载）
            app.include_router(contract["router"], prefix=prefix, tags=[f"服务-{contract['title']}"])
            logger.info("[服务挂载] 已挂载服务 API: %s -> %s（来源 %s）", name, prefix, label)

            # 2. 再挂静态 UI 目录（可选，根路径自动返回 index.html）
            if static_dir:
                # 优先解析为模块同名子目录（{目录}/{stem}/{static_dir}），
                # 其次才是模块所在目录（{目录}/{static_dir}），避免多服务共享目录冲突
                candidates = [
                    base_dir / module_path.stem / static_dir,
                    base_dir / static_dir,
                ]
                static_path = next((p for p in candidates if p.is_dir()), None)
                if static_path:
                    app.mount(f"{prefix}/", StaticFiles(directory=static_path, html=True))
                    logger.info("[服务挂载] 已挂载服务 UI: %s -> %s", name, static_path)
                else:
                    logger.warning(
                        "[服务挂载] 服务 %s 的 static_dir 未找到（查找: %s），跳过 UI 挂载",
                        name,
                        "、".join(str(p) for p in candidates),
                    )

            registered.append({"name": name, "title": contract["title"], "url": f"{prefix}/"})

    return registered
