#!/usr/bin/env python3
"""权限矩阵报告：匿名 / free / full / admin × 全部受等级保护的路由。

与 `server/tests/test_permissions.py` 同源，但输出一张可贴进验收文件的表，
并在有违反时以非 0 退出。full 与 admin 路由分开验证，管理员必须能使用全部
完整版能力；另外抽样免费代表路由，确认 free/full/admin 都不会被等级挡住。
只读：用临时目录建库，不碰任何真实数据。

用法（仓库根）：
    /tmp/gm-venv/bin/python tools/permission_matrix.py
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "server" / "tests"))

from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from getmedia.alerts import RecordingAlertSink  # noqa: E402
from getmedia.api import create_app  # noqa: E402
from getmedia.config import testing_settings  # noqa: E402
from getmedia.tiers import FREE_ROUTES, _tiers_of, unprotected_routes  # noqa: E402

PARAM = re.compile(r"\{[^}]+\}")

# 免费代表路由抽样：验证 free 白名单里的代表性接口对匿名 / free / full / admin
# 都符合预期，full 与 admin 也必须能通过（不只验证受等级保护的路由）。
# kind："public" = 匿名可读；"login" = 必须登录，但任何等级都可用。
FREE_PROBES: tuple[tuple[str, str, str], ...] = (
    ("GET", "/v2/config", "public"),
    ("GET", "/v2/legal", "public"),
    ("GET", "/account/me", "login"),
    ("GET", "/account/devices", "login"),
    ("GET", "/account/metadata-backups", "login"),
)


def build(tmp: Path):
    legal = tmp / "legal"
    legal.mkdir()
    for name in ("user-agreement.md", "privacy-policy.md"):
        (legal / name).write_bytes((ROOT / "docs" / "legal" / name).read_bytes())
    settings = testing_settings(tmp, legal)

    class Clock:
        def __init__(self):
            self.t = 1_800_000_000.0

        def __call__(self):
            return self.t

        def advance(self, s):
            self.t += s

    clock = Clock()
    app = create_app(settings, clock=clock, alerts=RecordingAlertSink())
    return app, clock


def legal_body(client):
    docs = client.get("/v2/legal").json()["documents"]
    return {k: {"version": docs[k]["version"], "sha256": docs[k]["sha256"]}
            for k in ("user_agreement", "privacy_policy")}


def register(client, name):
    body = {"login_name": name, "password": "correct horse 1",
            "consent": legal_body(client),
            "client": {"channel": "android", "app_version": "0.1.0", "os": "Android 14", "device": "Pixel"}}
    return client.post("/account/register", json=body).json()["session"]["token"]


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        app, _clock = build(Path(td))
        app.state.runtime.write(registration_open=True)
        client = TestClient(app, base_url="https://testserver")

        free_token = register(client, "free_user")
        full_token = register(client, "full_user")
        # 特殊管理页还要求这个既有指定登录名；其它管理接口则只靠 admin 等级。
        admin_token = register(client, "luckyrichor")
        for token, tier in ((full_token, "full"), (admin_token, "admin")):
            me = client.get("/account/me", headers={"X-GetMedia-Session": token}).json()
            with app.state.engine.begin() as c:
                c.execute(text("UPDATE users SET tier=:t WHERE id=:u"), {"t": tier, "u": me["id"]})

        routes = []
        for r in app.routes:
            if not isinstance(r, APIRoute):
                continue
            tiers = _tiers_of(r) or set()
            if "full" in tiers:
                kind = "full"
            elif tiers == {"admin"}:
                kind = "admin"
            else:
                continue
            for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                routes.append((m, r.path, kind))
        routes.sort(key=lambda x: (x[1], x[0]))

        def call(method, path, token):
            headers = {"X-GetMedia-Session": token} if token else {}
            kwargs = {"headers": headers}
            if method in ("POST", "PUT", "PATCH"):
                kwargs["json"] = {}
            return client.request(method, PARAM.sub("x", path), **kwargs)

        rows, bad = [], []
        for method, path, kind in routes:
            responses = {
                "anonymous": call(method, path, None),
                "free": call(method, path, free_token),
                "full": call(method, path, full_token),
                "admin": call(method, path, admin_token),
            }
            anon, free, full, admin = (responses[k] for k in ("anonymous", "free", "full", "admin"))
            def passed_auth(response):
                return response.status_code not in (401, 403)

            ok = anon.status_code == 401 and free.status_code == 403 and passed_auth(admin)
            ok = ok and (passed_auth(full) if kind == "full" else full.status_code == 403)
            if free.status_code == 403 and free.json().get("code") != "forbidden_tier":
                ok = False
            if kind == "admin" and full.status_code == 403 and full.json().get("code") != "forbidden_tier":
                ok = False
            codes = tuple(responses[k].status_code for k in ("anonymous", "free", "full", "admin"))
            rows.append((method, path, kind, *codes, ok))
            if not ok:
                bad.append(f"{method} {path} ({kind}): anon={anon.status_code} free={free.status_code} "
                           f"full={full.status_code} admin={admin.status_code}")

        full_count = sum(kind == "full" for _, _, kind in routes)
        admin_count = len(routes) - full_count

        # 免费代表路由：四种身份走一遍，确认 free 白名单没有被等级误伤，
        # 同时证明 full / admin 在免费接口上同样能通过。
        def free_probe_ok(kind, codes):
            anon, free, full, admin = codes
            if kind == "public":
                return (anon, free, full, admin) == (200, 200, 200, 200)
            return anon == 401 and (free, full, admin) == (200, 200, 200)

        free_rows = []
        for method, path, kind in FREE_PROBES:
            if (method, path) not in FREE_ROUTES:
                bad.append(f"{method} {path}（免费代表路由未登记在 FREE_ROUTES）")
            responses = {
                "anonymous": call(method, path, None),
                "free": call(method, path, free_token),
                "full": call(method, path, full_token),
                "admin": call(method, path, admin_token),
            }
            codes = tuple(responses[k].status_code for k in ("anonymous", "free", "full", "admin"))
            ok = free_probe_ok(kind, codes)
            free_rows.append((method, path, kind, *codes, ok))
            if not ok:
                bad.append(f"{method} {path} (free/{kind}): anon={codes[0]} free={codes[1]} "
                           f"full={codes[2]} admin={codes[3]}")

        print("权限矩阵（服务端内部路径；对外为 /getmedia/api 前缀）")
        print(f"完整版路由 {full_count} 条；管理员路由 {admin_count} 条；免费代表路由 {len(free_rows)} 条；"
              f"免费白名单 {len(FREE_ROUTES)} 条；启动自检未防护路由 {len(unprotected_routes(app))} 条")
        print()
        header = (f"{'METHOD':7} {'PATH':48} {'KIND':6} {'匿名':>6} {'FREE':>6} "
                  f"{'FULL':>6} {'ADMIN':>6}  判定")
        rule = "-" * 108
        print(header)
        print(rule)
        for method, path, kind, a, f, fu, ad, ok in rows:
            print(f"{method:7} {path:48} {kind:6} {a:>6} {f:>6} {fu:>6} {ad:>6}  {'OK' if ok else 'FAIL'}")
        print(rule)
        print("免费代表路由（免费白名单抽样；public=匿名可读，login=需登录）")
        print(header)
        print(rule)
        for method, path, kind, a, f, fu, ad, ok in free_rows:
            print(f"{method:7} {path:48} {kind:6} {a:>6} {f:>6} {fu:>6} {ad:>6}  {'OK' if ok else 'FAIL'}")
        print(rule)
        tools = app.state.agent_runtime
        visible = {tier: {item["function"]["name"] for item in tools.tools_for(tier)}
                   for tier in ("free", "full", "admin")}
        route_results = {(method, path): (a, f, fu, ad)
                         for method, path, _, a, f, fu, ad, _ in rows + free_rows}
        print("Agent 工具矩阵（可见性 / 对应路由鉴权状态）")
        for tool in tools.registry.values():
            actual = tuple("是" if tool.name in visible[tier] else "否" for tier in ("free", "full", "admin"))
            expected = ("否", "否" if tool.tier == "admin" else "是", "是")
            codes = route_results.get((tool.method, tool.path))
            verdict = "OK" if actual == expected else "FAIL"
            if verdict == "FAIL":
                bad.append(f"Agent 工具可见性 {tool.name}: {actual}")
            print(f"{tool.name:38} {' / '.join(actual)}   {codes or '内置或登录路由'}  {verdict}")
        print()
        print(f"违反项：{len(bad)}")
        for b in bad:
            print("  " + b)
        if unprotected_routes(app):
            print("未防护路由：", unprotected_routes(app))
            return 1
        return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
