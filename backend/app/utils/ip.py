"""
客户端 IP 获取工具

统一各路由的 IP 获取逻辑（原先 admin.py 与 likes.py 各有一份实现），
供评论/点赞等需要 IP 落库与限流的接口复用。

默认不信任任何转发头：只有直连对端地址属于配置项 TRUSTED_PROXIES
（逗号分隔 IP/CIDR）时，才解析 X-Forwarded-For / X-Real-IP；
转发头内容用 ipaddress 严格校验，非法时回退直连 IP 并记录 warning。
"""
import ipaddress
import logging
from functools import lru_cache
from typing import Optional, Tuple, Union

from fastapi import Request

from ..config import get_settings

logger = logging.getLogger(__name__)

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]
IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


def _parse_ip(value: Optional[str]) -> Optional[IPAddress]:
    """严格解析单个 IP（支持 IPv4 / IPv6）；非法返回 None"""
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip())
    except (ValueError, AttributeError, TypeError):
        return None


def _normalize_ip(addr: IPAddress) -> str:
    """规范化 IP 字符串：IPv4-mapped IPv6（::ffff:a.b.c.d）还原为 IPv4"""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


@lru_cache(maxsize=16)
def _parse_trusted_proxies(raw: str) -> Tuple[IPNetwork, ...]:
    """解析 TRUSTED_PROXIES 配置（逗号分隔 IP/CIDR）；非法项忽略并警告"""
    networks = []
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning("[IP] TRUSTED_PROXIES 配置项非法，已忽略: %r", item[:100])
    return tuple(networks)


def _is_trusted_proxy(addr: IPAddress, raw_config) -> bool:
    """判断直连对端是否属于可信代理（按地址族匹配，兼容 IPv4-mapped IPv6）"""
    normalized = addr.ipv4_mapped if (
        isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None
    ) else addr
    if not isinstance(raw_config, str):
        # 容错：配置被注入为列表/元组等可迭代形式时同样按逗号规则展开
        if isinstance(raw_config, (list, tuple, set)):
            raw_config = ",".join(str(item) for item in raw_config)
        else:
            raw_config = str(raw_config or "")
    for network in _parse_trusted_proxies(raw_config):
        if normalized.version == network.version and normalized in network:
            return True
    return False


def _get_forwarded_ip(request: Request) -> Optional[str]:
    """
    从可信代理转发头提取客户端 IP

    - X-Forwarded-For 取第一个地址；X-Real-IP 作为后备
    - 严格校验，非法时记录 warning 并返回 None（调用方回退直连 IP）
    """
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        raw = forwarded.split(",")[0].strip()
        parsed = _parse_ip(raw)
        if parsed is None:
            logger.warning("[IP] 可信代理转发的 X-Forwarded-For 非法，回退直连 IP: %r", raw[:100])
            return None
        return _normalize_ip(parsed)

    real_ip = request.headers.get("X-Real-IP")
    if real_ip:
        parsed = _parse_ip(real_ip)
        if parsed is None:
            logger.warning("[IP] 可信代理转发的 X-Real-IP 非法，回退直连 IP: %r", real_ip[:100])
            return None
        return _normalize_ip(parsed)

    return None


def get_client_ip(request: Request) -> str:
    """
    获取客户端 IP 地址

    默认只使用直连对端地址（request.client.host），忽略客户端可伪造的
    X-Forwarded-For / X-Real-IP；仅当直连对端属于 TRUSTED_PROXIES 时才解析转发头。
    拿到非法地址时回退直连 IP 并记录 warning，绝不抛 500；
    连直连地址也拿不到时返回 "unknown"。
    """
    direct_host = request.client.host if request.client else ""
    direct_addr = _parse_ip(direct_host)
    if direct_addr is None:
        if direct_host:
            logger.warning("[IP] 直连对端地址非法，按 unknown 处理: %r", direct_host[:100])
        return "unknown"

    direct_ip = _normalize_ip(direct_addr)
    try:
        trusted_raw = get_settings().TRUSTED_PROXIES or ""
    except Exception:
        trusted_raw = ""

    if _is_trusted_proxy(direct_addr, trusted_raw):
        forwarded_ip = _get_forwarded_ip(request)
        if forwarded_ip:
            return forwarded_ip

    return direct_ip
