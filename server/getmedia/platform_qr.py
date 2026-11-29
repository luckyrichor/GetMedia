"""扫码登录（B 站）：把"手机 App 扫一下"接成一条能落库的授权链路。

为什么需要它：原来网页上那个「手机网页登录授权」按钮只建了一个 ``pending`` 会话，
服务端根本没有"登录完把 Cookie 交回来"的实现，点了等于没点。扫码这条路走的是
B 站自己的登录二维码接口：

1. ``qrcode/generate`` 拿一个 ``qrcode_key`` 与扫码地址（用户手机扫的是这个地址）；
2. ``qrcode/poll`` 轮询状态：86101 未扫码 / 86090 已扫码未确认 / 86038 已失效 / 0 成功；
3. 成功时 ``data.url`` 的查询串**就是**登录后的 Cookie（SESSDATA、bili_jct、DedeUserID…），
   原样取出后交给 ``PlatformAuthService`` 现有的加密落盘路径。

两条口径：
- 查询串**不做 URL 解码**：B 站 Cookie 的值本身就带 ``%2C`` 这类转义，解码反而会坏掉登录态。
- 抖音不支持：它要 Argus 签名（``X-Bogus``/``a_bogus``）才算得出可用的登录请求，
  硬凑只会得到"看起来成功、实际立刻失效"的 Cookie，所以这里如实报"不支持"。

网络失败一律翻成 ``QrError``，不让 httpx 的异常冒到 HTTP 层变成 500。
"""
from __future__ import annotations

import base64
import io
import logging
from urllib.parse import urlparse

import httpx
import segno

log = logging.getLogger("getmedia.platform_qr")

GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://www.bilibili.com/", "Origin": "https://www.bilibili.com"}

# 只列真的能扫的平台；抖音的登录接口要 Argus 签名，做不到就不假装能做
SUPPORTED: frozenset[str] = frozenset({"bilibili"})

# B 站轮询返回的 data.code
STATE = {0: "done", 86101: "waiting", 86090: "scanned", 86038: "expired"}
# 成功跳转里混着的非 Cookie 参数
_NOT_COOKIE = frozenset({"gourl"})


class QrError(Exception):
    def __init__(self, code: str, detail: str, status: int = 502):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def qr_png_data_uri(url: str, *, scale: int = 6, border: int = 2) -> str:
    """把扫码地址画成 PNG 的 data URI：网页直接 ``<img src>``，不额外要静态资源。"""
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="png", scale=scale, border=border)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def cookie_from_redirect(url: str) -> dict[str, str]:
    """从 ``?SESSDATA=…&bili_jct=…`` 里取 Cookie；**不解码**，保持服务端需要的原样。

    ``gourl`` 是跳转地址不是 Cookie，剔掉免得写进 Netscape 文件里变成噪音。
    """
    query = urlparse(url).query or url.partition("?")[2]
    jar: dict[str, str] = {}
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key and value and key not in _NOT_COOKIE:
            jar[key] = value
    return jar


class QrLogin:
    """B 站扫码登录的客户端。``fetch`` 可注入，测试里不碰网络。"""

    def __init__(self, *, fetch=None, timeout: float = 10.0):
        self._fetch = fetch or self._http_get
        self.timeout = timeout

    def _http_get(self, url: str, params: dict | None = None) -> tuple[dict, dict[str, str]]:
        """返回 ``(json, cookies)``。cookies 来自 ``Set-Cookie``——扫码成功时的登录凭据
        有两种给法，见 ``poll()``。"""
        try:
            resp = httpx.get(url, params=params, headers=HEADERS, timeout=self.timeout, follow_redirects=False)
            return resp.json(), dict(resp.cookies)
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("扫码登录请求失败：%s", exc)
            raise QrError("qr_upstream_failed", "暂时连不上平台的登录服务，请稍后再试或改用导入 Cookie") from exc

    @staticmethod
    def supports(platform: str) -> bool:
        return platform in SUPPORTED

    def generate(self, platform: str) -> dict:
        if not self.supports(platform):
            raise QrError("qr_unsupported", "这个平台暂不支持扫码登录，请用导入 Cookie", 400)
        data, _cookies = self._fetch(GENERATE_URL)
        if not isinstance(data, dict) or data.get("code") != 0:
            raise QrError("qr_generate_failed", "平台没有给出登录二维码，请稍后再试")
        d = data.get("data") or {}
        key, url = d.get("qrcode_key"), d.get("url")
        if not key or not url:
            raise QrError("qr_generate_failed", "平台返回的二维码不完整，请稍后再试")
        return {"qrcode_key": key, "url": url, "image": qr_png_data_uri(url)}

    def poll(self, platform: str, qrcode_key: str) -> dict:
        """返回 ``{"state": waiting|scanned|expired|done, "cookie": {...}, "cookie_source": ...}``。

        **登录凭据可能在哪：**B 站的扫码成功响应有两种给法，都要认——
        ① ``data.url`` 的查询串（``…?SESSDATA=…&bili_jct=…``，老版跨域跳转的写法）；
        ② ``Set-Cookie`` 响应头（新版直接种 Cookie）。
        只认 ① 的后果是：拿到成功响应却"没有 SESSDATA"，报错的同时这次二维码已经被平台
        消费掉了，下一次轮询只会得到"已失效"，用户看到的就是"扫码后显示已过期"。
        """
        data, cookies = self._fetch(POLL_URL, {"qrcode_key": qrcode_key})
        if not isinstance(data, dict) or data.get("code") != 0:
            raise QrError("qr_poll_failed", "查询扫码状态失败，请稍后再试")
        d = data.get("data") or {}
        raw = d.get("code")
        state = STATE.get(raw, "waiting")
        if state != "done":
            return {"state": state, "cookie": {}, "cookie_source": None}
        from_url = cookie_from_redirect(str(d.get("url") or ""))
        jar = {**cookies, **from_url}          # url 里的优先，Set-Cookie 补缺
        source = "url" if from_url else ("set-cookie" if cookies else None)
        log.info("qr done: source=%s url_params=%d set_cookie=%d", source, len(from_url), len(cookies))
        return {"state": "done", "cookie": jar, "cookie_source": source}


__all__ = ["QrLogin", "QrError", "SUPPORTED", "STATE", "qr_png_data_uri", "cookie_from_redirect"]
