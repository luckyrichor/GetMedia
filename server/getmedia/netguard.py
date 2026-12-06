"""出站地址校验：挡住指向本机 / 内网 / 云元数据的 SSRF 目标。

为什么需要这一层：用户可以在 Agent 页面自己填 OpenAI 兼容地址，服务端会拿它去发请求
（``GET {base}/models``、``POST {base}/chat/completions``）。只校验 https 远远不够——
``https://127.0.0.1/``、``https://10.0.0.8/``、``https://169.254.169.254/``（云厂商元数据）
都能让服务端替用户去访问内网资源，返回内容再通过"模型回答"或错误信息漏回给用户。

检查分三层，越往后越贵：

1. **语法与字面量**（:func:`check_url`）：scheme 必须是 https；不能带账号密码、查询串、
   fragment；host 是 IP 字面量时直接按 :mod:`ipaddress` 判；主机名撞上 ``localhost`` /
   ``*.internal`` 这类内部名直接拒；**单标签主机名**（没有点，例如 ``https://db/``）只可能
   由内网 DNS 解析，也拒。这一步不碰网络。
2. **解析后校验**（:func:`assert_public`）：把域名解析一遍，**每一条** A/AAAA 记录都必须是
   公网地址。这一步挡住"域名指向 10.x / 127.x"、十进制 IP（``https://2130706433/``）这类写法。
3. **连接固定地址**（:func:`pinned_target`）：每次请求重查并直接连已验 IP，HTTP Host 与 TLS
   SNI 使用原主机名。客户端不跟随重定向，也不从环境读取额外代理配置。

判据用**显式危险网段黑名单**，而不是 ``ip.is_global``：这台服务器的出网走 mihomo TUN +
fake-IP，任何域名都解析成 ``198.18.0.x``（benchmark 保留段），用 ``is_global`` 会把 DeepSeek、
火山、百炼这些正规平台全判成"内网"，功能直接不可用。黑名单只拦真正能摸到内网的段
（回环、私网、链路本地含云元数据、CGNAT、组播、保留），代价是放过 ``198.18/15`` 这种
不可路由的保留段——它在本机只是代理的占位地址，连不到任何东西。
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

__all__ = ["UnsafeUrl", "DnsLookupFailed", "check_url", "assert_public", "pinned_target", "is_allowed_ip"]

#: 内部域名后缀（小写、带前导点）。
_INTERNAL_SUFFIXES = (
    ".localhost", ".local", ".localdomain", ".internal", ".intranet", ".lan",
    ".home.arpa", ".in-addr.arpa", ".ip6.arpa",
)
#: 云厂商元数据 / 集群内部服务常用的裸主机名。
_INTERNAL_NAMES = frozenset({
    "localhost", "metadata", "instance-data",
    "metadata.google.internal", "metadata.tencentyun.com", "kubernetes.default",
})


class UnsafeUrl(ValueError):
    """地址不安全；``str(exc)`` 可直接展示给用户。"""


class DnsLookupFailed(RuntimeError):
    """域名解析失败（与"解析到了内网"区分开：前者可能是临时故障）。"""


def _resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    out: list[str] = []
    for info in infos:
        ip = str(info[4][0])
        if ip not in out:
            out.append(ip)
    return out


#: 解析器钩子：测试里替换成假实现，免得单测依赖真 DNS。
_RESOLVER = _resolve

#: 危险网段（IPv4）。不用 ``is_global`` 的原因见模块注释：线上是 fake-IP 代理，
#: 域名一律解析到 ``198.18.0.x``，``is_global`` 会把正规平台全误杀。
_BLOCKED_V4 = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8",        # 本网络 / 未指定地址
    "10.0.0.0/8",       # 私网 A
    "100.64.0.0/10",    # 运营商级 NAT
    "127.0.0.0/8",      # 回环
    "169.254.0.0/16",   # 链路本地（含云元数据 169.254.169.254）
    "172.16.0.0/12",    # 私网 B
    "192.0.0.0/24",     # IETF 协议保留
    "192.0.2.0/24",     # TEST-NET-1
    "192.168.0.0/16",   # 私网 C
    "198.51.100.0/24",  # TEST-NET-2
    "203.0.113.0/24",   # TEST-NET-3
    "224.0.0.0/4",      # 组播
    "240.0.0.0/4",      # 保留 + 广播（含 255.255.255.255）
))
_BLOCKED_V6 = tuple(ipaddress.ip_network(n) for n in (
    "::/128",           # 未指定
    "::1/128",          # 回环
    "fc00::/7",         # 唯一本地（私网）
    "fe80::/10",        # 链路本地
    "ff00::/8",         # 组播
))


def is_allowed_ip(raw: str) -> bool:
    """不在危险网段内才算通过。解析不成 IP 的一律不通过。"""
    try:
        ip = ipaddress.ip_address(str(raw).strip())
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:          # ::ffff:127.0.0.1 → 按 127.0.0.1 判
        ip = mapped
    nets = _BLOCKED_V6 if ip.version == 6 else _BLOCKED_V4
    return not any(ip in net for net in nets)


def check_url(url: str) -> str:
    """只做语法与字面量检查（不解析 DNS）。不安全抛 :class:`UnsafeUrl`。"""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UnsafeUrl("接口地址必须以 https:// 开头")
    if not parts.netloc:
        raise UnsafeUrl("接口地址不完整")
    if parts.username or parts.password:
        raise UnsafeUrl("接口地址里不要带账号密码")
    if parts.query or parts.fragment:
        raise UnsafeUrl("接口地址不要带查询参数")
    try:
        host = (parts.hostname or "").strip().rstrip(".").lower()
        parts.port                    # 端口写成非数字时这里会抛
    except ValueError:
        raise UnsafeUrl("接口地址的端口不合法") from None
    if not host:
        raise UnsafeUrl("接口地址不完整")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:                             # IP 字面量：不必解析，直接判
        if not is_allowed_ip(host):
            raise UnsafeUrl("接口地址不能指向本机或内网")
        return url

    if host in _INTERNAL_NAMES or host.endswith(_INTERNAL_SUFFIXES):
        raise UnsafeUrl("接口地址不能指向本机或内网")
    if "." not in host:
        # 单标签主机名（db、llm-gateway…）只能由内网 DNS 解析出来
        raise UnsafeUrl("接口地址要用公网域名，不能是内网主机名")
    return url


def _public_addresses(url: str) -> tuple[str, list[str]]:
    check_url(url)
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            ips = _RESOLVER(host, parts.port or 443)
        except OSError:
            raise DnsLookupFailed("接口地址的域名解析不了，请检查是否写错") from None
        if not ips:
            raise DnsLookupFailed("接口地址的域名解析不了，请检查是否写错")
    else:
        ips = [host]
    if not all(is_allowed_ip(ip) for ip in ips):
        raise UnsafeUrl("接口地址解析到了本机或内网，不能使用")
    return host, ips


def assert_public(url: str) -> str:
    _public_addresses(url)
    return url


def pinned_target(url: str) -> tuple[str, dict, dict]:
    """Connect to a checked IP while verifying TLS and routing HTTP for the original host."""
    host, ips = _public_addresses(url)
    parts = urlsplit(url)
    ip = ips[0]
    authority = f"[{ip}]" if ":" in ip else ip
    if parts.port is not None:
        authority += f":{parts.port}"
    return urlunsplit((parts.scheme, authority, parts.path, "", "")), {"Host": parts.netloc}, {"sni_hostname": host}
