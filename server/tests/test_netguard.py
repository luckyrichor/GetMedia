"""出站地址校验（netguard）：挡住 SSRF 目标。

用户自带密钥的 base_url 会被服务端拿去发请求，所以这一层的失败模式是"多拒了"而不是
"漏放了"——下面每条都对应一个真实可用的 SSRF 写法。
"""
from __future__ import annotations

import pytest

from getmedia import netguard


# ---------------------------------------------------------------- 语法与字面量

@pytest.mark.parametrize("url", [
    "https://127.0.0.1/v1",              # 回环
    "https://127.0.0.2/v1",              # 整个 127/8
    "https://0.0.0.0/v1",                # 未指定地址
    "https://10.0.0.8/v1",               # 私网 A
    "https://172.16.0.9/v1",             # 私网 B
    "https://192.168.1.1/v1",            # 私网 C
    "https://169.254.169.254/latest",    # 云厂商元数据
    "https://100.64.1.1/v1",             # CGNAT（is_private 判不出来）
    "https://255.255.255.255/v1",        # 广播
    "https://[::1]/v1",                  # IPv6 回环
    "https://[fd00::1]/v1",              # IPv6 唯一本地
    "https://[fe80::1]/v1",              # IPv6 链路本地
    "https://[::ffff:127.0.0.1]/v1",     # IPv4-mapped 回环
])
def test_check_url_rejects_non_public_ip_literals(url):
    with pytest.raises(netguard.UnsafeUrl) as ei:
        netguard.check_url(url)
    assert "内网" in str(ei.value)


@pytest.mark.parametrize("url", [
    "https://localhost/v1",
    "https://LOCALHOST/v1",              # 大小写无关
    "https://api.localhost/v1",
    "https://api.internal/v1",
    "https://llm.intranet/v1",
    "https://box.local/v1",
    "https://metadata.google.internal/v1",
    "https://metadata.tencentyun.com/v1",
    "https://db/v1",                     # 单标签主机名只可能由内网 DNS 解析
])
def test_check_url_rejects_internal_hostnames(url):
    with pytest.raises(netguard.UnsafeUrl):
        netguard.check_url(url)


@pytest.mark.parametrize("url", [
    "http://api.openai.com/v1",          # 只有 https
    "https://account:fixture@" "provider.invalid/v1",  # 不能带账号密码
    "https://api.openai.com/v1?x=1",     # 不能带查询串
    "https://api.openai.com/v1#frag",
    "https://api.openai.com:abc/v1",     # 端口不是数字
])
def test_check_url_rejects_bad_shape(url):
    with pytest.raises(netguard.UnsafeUrl):
        netguard.check_url(url)


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1",
    "https://api.deepseek.com/v1",
    "https://8.8.8.8/v1",
    "https://[2606:4700::1111]/v1",
    "https://api.openai.com./v1",        # 结尾的点（FQDN 写法）
])
def test_check_url_accepts_public(url):
    assert netguard.check_url(url) == url


# ---------------------------------------------------------------- 解析后校验

def test_assert_public_rejects_hostname_resolving_to_private(monkeypatch):
    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["10.1.2.3"])
    with pytest.raises(netguard.UnsafeUrl) as ei:
        netguard.assert_public("https://gateway.example.com/v1")
    assert "内网" in str(ei.value)


def test_assert_public_rejects_if_any_record_is_private(monkeypatch):
    """多 A 记录里只要有一条是内网就拒，否则等于给攻击者留了一条路。"""
    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["1.1.1.1", "127.0.0.1"])
    with pytest.raises(netguard.UnsafeUrl):
        netguard.assert_public("https://gateway.example.com/v1")


def test_assert_public_accepts_public_records(monkeypatch):
    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["1.1.1.1", "8.8.8.8"])
    assert netguard.assert_public("https://gateway.example.com/v1")


def test_assert_public_reports_dns_failure_separately(monkeypatch):
    def boom(host, port):
        raise OSError("no such host")

    monkeypatch.setattr(netguard, "_RESOLVER", boom)
    with pytest.raises(netguard.DnsLookupFailed) as ei:
        netguard.assert_public("https://gateway.example.com/v1")
    assert "解析" in str(ei.value)


def test_assert_public_skips_dns_for_ip_literal(monkeypatch):
    """IP 字面量不必解析（也就不会被假解析器绕过去）。"""
    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["127.0.0.1"])
    assert netguard.assert_public("https://1.1.1.1/v1") == "https://1.1.1.1/v1"
    with pytest.raises(netguard.UnsafeUrl):
        netguard.assert_public("https://127.0.0.1/v1")


@pytest.mark.parametrize("raw,ok", [
    ("1.1.1.1", True), ("8.8.8.8", True), ("2606:4700::1111", True),
    ("::ffff:8.8.8.8", True),
    # 198.18/15 是线上 fake-IP 代理给所有域名分配的占位地址，必须放行，
    # 否则 DeepSeek / 火山 / 百炼这些正规平台会被判成"内网"（踩过）。
    ("198.18.0.126", True), ("198.19.255.1", True),
    ("127.0.0.1", False), ("::1", False), ("::ffff:127.0.0.1", False),
    ("10.0.0.1", False), ("169.254.169.254", False), ("100.64.0.1", False),
    ("192.168.1.1", False), ("172.16.0.1", False), ("0.0.0.0", False),
    ("224.0.0.1", False), ("not-an-ip", False),
])
def test_is_allowed_ip(raw, ok):
    assert netguard.is_allowed_ip(raw) is ok
