"""账号服务：注册、登录、会话/设备、恢复、同意。所有限流计数在独立短事务里落库。"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from . import ratelimit
from .config import Settings
from .errors import ApiError
from .legal import LegalStore
from .names import login_name_problem, normalize_login_name, password_problem
from .runtime import RuntimeStore
from .security import (PasswordHasher, invite_hash, new_id, new_recovery_code, new_token, recovery_hmac,
                       token_hash)
from .tiers import TIER_ADMIN, TIER_FREE, TIER_FULL

import calendar
import hmac as _hmac
from datetime import datetime, timedelta, timezone

log = logging.getLogger("getmedia.service")

INVALID_CREDENTIALS = ApiError(401, "invalid_credentials", "登录名或密码不正确")
_TOUCH_AFTER = 60  # 秒；会话"最近使用"的写入节流
_CN = timezone(timedelta(hours=8))  # 自然月按北京时间算（无夏令时）
FULL_MONTHS = 6  # 邀请码 / 管理员授予"完整版"的默认时长


@dataclass(frozen=True)
class AuthCtx:
    user_id: str
    session_id: str
    channel: str
    tier: str
    login_name: str


def stat_day(now: int) -> str:
    """统计日按北京时间（UTC+8）划分。"""
    return (datetime.fromtimestamp(now, timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def effective_tier(tier: str, expires_at: int | None, now: int) -> str:
    if tier == TIER_ADMIN:
        return TIER_ADMIN
    return TIER_FREE if expires_at is not None and expires_at <= now else tier


def add_months(ts: int, months: int) -> int:
    """按北京时间加自然月；日号超出目标月天数时收敛到月末（8-31 +6 → 2-28/29）。"""
    dt = datetime.fromtimestamp(ts, _CN)
    y = dt.year + (dt.month - 1 + months) // 12
    m = (dt.month - 1 + months) % 12 + 1
    d = min(dt.day, calendar.monthrange(y, m)[1])
    return int(dt.replace(year=y, month=m, day=d).timestamp())


class AccountService:
    def __init__(self, engine: Engine, settings: Settings, hasher: PasswordHasher, legal: LegalStore,
                 runtime: RuntimeStore, clock=time.time):
        self.engine, self.s, self.hasher, self.legal, self.runtime, self.clock = engine, settings, hasher, legal, runtime, clock

    def now(self) -> int:
        return int(self.clock())

    # ---------- 基础 ----------
    def audit(self, conn, event: str, user_id: str | None, ip: str, path: str, result: str) -> None:
        conn.execute(text("INSERT INTO audit(ts,event,user_id,ip,path,result) VALUES(:t,:e,:u,:i,:p,:r)"),
                     {"t": self.now(), "e": event, "u": user_id, "i": ip[:64], "p": path[:128], "r": result[:64]})

    def _audit_own(self, event, user_id, ip, path, result):
        with self.engine.begin() as c:
            self.audit(c, event, user_id, ip, path, result)

    def _hit(self, key: str, limit_cfg: tuple) -> None:
        limit, window = limit_cfg
        with self.engine.begin() as c:
            ok, retry = ratelimit.hit(c, key, limit, window, self.now())
        if not ok:
            raise ApiError(429, "rate_limited", "操作太频繁，请稍后再试", headers={"Retry-After": str(retry)})

    def _retry_after(self, window: int) -> int:
        n = self.now()
        return max(1, n - n % window + window - n)

    # ---------- 协议 ----------
    def _consent_state(self, c, user_id: str, cur: dict) -> tuple[bool, dict]:
        # cur 必须在开事务之前取（legal.current() 可能写库登记新版本，嵌套会锁死）
        row = c.execute(text("SELECT ua_version,ua_sha256,pp_version,pp_sha256 FROM consents WHERE user_id=:u ORDER BY id DESC LIMIT 1"),
                        {"u": user_id}).first()
        ua, pp = cur["user_agreement"], cur["privacy_policy"]
        required = row is None or (row[0], row[1], row[2], row[3]) != (ua.version, ua.sha256, pp.version, pp.sha256)
        return required, {"user_agreement": ua.version, "privacy_policy": pp.version}

    def _check_consent(self, consent) -> None:
        cur = self.legal.current()
        for key, got in (("user_agreement", consent.user_agreement), ("privacy_policy", consent.privacy_policy)):
            want = cur[key]
            if got.version != want.version or got.sha256 != want.sha256:
                raise ApiError(409, "legal_outdated", "协议已更新，请阅读最新版本后重新同意")

    def _insert_consent(self, c, user_id: str, consent, now: int) -> None:
        c.execute(text("INSERT INTO consents(user_id,ua_version,ua_sha256,pp_version,pp_sha256,consented_at) VALUES(:u,:a,:b,:c,:d,:t)"),
                  {"u": user_id, "a": consent.user_agreement.version, "b": consent.user_agreement.sha256,
                   "c": consent.privacy_policy.version, "d": consent.privacy_policy.sha256, "t": now})

    # ---------- 会话 ----------
    def _devices(self, c, user_id: str, now: int, channel: str | None = None, current: str | None = None) -> list[dict]:
        q = ("SELECT id,channel,device_name,app_version,created_at,last_used_at FROM sessions "
             "WHERE user_id=:u AND revoked_at IS NULL AND expires_at>:n")
        args = {"u": user_id, "n": now}
        if channel:
            q += " AND channel=:ch"; args["ch"] = channel
        rows = c.execute(text(q + " ORDER BY last_used_at DESC"), args).all()
        return [{"id": r[0], "channel": r[1], "device": r[2], "app_version": r[3], "created_at": r[4],
                 "last_used_at": r[5], "current": r[0] == current} for r in rows]

    def _create_session(self, c, user_id: str, client, ip: str, now: int, evict_id: str | None = None) -> dict:
        limit = self.s.max_web_devices if client.channel == "web" else self.s.max_app_devices
        active = self._devices(c, user_id, now, client.channel)
        if len(active) >= limit:
            ids = {d["id"] for d in active}
            if evict_id and evict_id in ids:
                # 踢掉最久未用的以外，用户选定的那个；超出多个时依次保留最近使用
                c.execute(text("UPDATE sessions SET revoked_at=:n WHERE id=:i"), {"n": now, "i": evict_id})
            else:
                raise ApiError(409, "device_limit", "已登录的设备数量已达上限，请选择一台退出后继续",
                               extra={"devices": active})
        days = self.s.web_session_days if client.channel == "web" else self.s.app_session_days
        token, sid = new_token(), new_id("dev")
        exp = now + days * 86400
        c.execute(text("INSERT INTO sessions(id,user_id,token_hash,channel,device_name,app_version,created_at,last_used_at,expires_at,last_ip) "
                       "VALUES(:i,:u,:h,:ch,:d,:v,:n,:n,:e,:ip)"),
                  {"i": sid, "u": user_id, "h": token_hash(token), "ch": client.channel, "d": client.device, "v": client.app_version,
                   "n": now, "e": exp, "ip": ip[:64]})
        return {"token": token, "device_id": sid, "expires_at": exp}

    def authenticate(self, token: str, ip: str) -> AuthCtx | None:
        now = self.now()
        with self.engine.begin() as c:
            r = c.execute(text(
                "SELECT s.id,s.user_id,s.channel,s.last_used_at,u.tier,u.tier_expires_at,u.login_name "
                "FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=:h AND s.revoked_at IS NULL AND s.expires_at>:n AND u.status='active'"),
                {"h": token_hash(token), "n": now}).first()
            if r is None:
                return None
            if now - r[3] > _TOUCH_AFTER:
                days = self.s.web_session_days if r[2] == "web" else self.s.app_session_days
                c.execute(text("UPDATE sessions SET last_used_at=:n, expires_at=:e, last_ip=:ip WHERE id=:i"),
                          {"n": now, "e": now + days * 86400, "ip": ip[:64], "i": r[0]})
            return AuthCtx(r[1], r[0], r[2], effective_tier(r[4], r[5], now), r[6])

    def logout(self, ctx: AuthCtx, ip: str, path: str) -> None:
        with self.engine.begin() as c:
            c.execute(text("UPDATE sessions SET revoked_at=:n WHERE id=:i"), {"n": self.now(), "i": ctx.session_id})
            self.audit(c, "logout", ctx.user_id, ip, path, "ok")

    # ---------- 注册 ----------
    def register(self, req, ip: str, path: str = "/account/register") -> dict:
        self._hit(f"register:ip:{ip}", self.s.register_ip_limit)
        now = self.now()
        rt = self.runtime.get()
        need_invite = (not rt.registration_open) or rt.invite_required
        closed_err = ApiError(403, "registration_closed", "注册暂未开放")

        ihash = invite_hash(self.s.secret_key, req.invite_code) if req.invite_code else None
        invite_id = None
        # 注册关闸时必须带码；注册开放时带了码也要校验——否则用户以为升级了其实没有
        if need_invite or req.invite_code:
            with self.engine.begin() as c:
                r = c.execute(text("SELECT id FROM invites WHERE code_hash=:h AND used_by IS NULL AND (expires_at IS NULL OR expires_at>:n)"),
                              {"h": ihash or "", "n": now}).first()
            if r is None:
                raise closed_err if not rt.registration_open else ApiError(403, "invite_invalid", "邀请码无效或已使用")
            invite_id = r[0]
        upgrade_exp = add_months(now, FULL_MONTHS) if invite_id is not None else None

        norm = normalize_login_name(req.login_name)
        p = login_name_problem(norm)
        if p:
            raise ApiError(422, "invalid_login_name", p)
        p = password_problem(req.password, norm)
        if p:
            raise ApiError(422, "weak_password", p)
        self._check_consent(req.consent)
        with self.engine.begin() as c:
            if c.execute(text("SELECT 1 FROM users WHERE login_name_norm=:n"), {"n": norm}).first():
                raise ApiError(409, "name_taken", "该登录名已被使用")

        pw_hash = self.hasher.hash(req.password)  # 在事务之外做，避免长时间占住写锁
        uid, code = new_id("acct"), new_recovery_code()
        try:
            with self.engine.begin() as c:
                c.execute(text("INSERT INTO users(id,login_name,login_name_norm,password_hash,tier,tier_expires_at,registered_channel,registered_version,created_at) "
                               "VALUES(:i,:n,:nn,:p,:t,:e,:ch,:v,:ts)"),
                          {"i": uid, "n": norm, "nn": norm, "p": pw_hash,
                           "t": TIER_FULL if invite_id is not None else TIER_FREE, "e": upgrade_exp,
                           "ch": req.client.channel, "v": req.client.app_version, "ts": now})
                c.execute(text("INSERT INTO recovery_codes(user_id,code_hmac,rotated_at) VALUES(:u,:h,:t)"),
                          {"u": uid, "h": recovery_hmac(self.s.secret_key, code), "t": now})
                self._insert_consent(c, uid, req.consent, now)
                if invite_id is not None:
                    n = c.execute(text("UPDATE invites SET used_by=:u, used_at=:t WHERE id=:i AND used_by IS NULL"),
                                  {"u": uid, "t": now, "i": invite_id}).rowcount
                    if n != 1:
                        raise ApiError(403, "invite_invalid", "邀请码无效或已使用")
                sess = self._create_session(c, uid, req.client, ip, now)
                c.execute(text("INSERT INTO daily_stats(day,registrations) VALUES(:d,1) ON CONFLICT(day) DO UPDATE SET registrations=registrations+1"),
                          {"d": stat_day(now)})
                self.audit(c, "register", uid, ip, path, "ok")
        except IntegrityError:
            raise ApiError(409, "name_taken", "该登录名已被使用") from None
        return {"session": sess,
                "account": {"id": uid, "login_name": norm,
                            "tier": TIER_FULL if invite_id is not None else TIER_FREE,
                            "tier_expires_at": upgrade_exp},
                "recovery_code": code}

    # ---------- 登录 ----------
    def login(self, req, ip: str, path: str = "/account/login") -> dict:
        norm = normalize_login_name(req.login_name)[:64]
        self._hit(f"login:ip:{ip}", self.s.login_ip_limit)
        fail_key = f"login:fail:{norm}"
        flimit, fwin = self.s.login_name_fail_limit
        with self.engine.begin() as c:
            fails = ratelimit.count(c, fail_key, fwin, self.now())
        if fails >= flimit:
            raise ApiError(429, "rate_limited", "操作太频繁，请稍后再试", headers={"Retry-After": str(self._retry_after(fwin))})

        with self.engine.begin() as c:
            u = c.execute(text("SELECT id,password_hash,status,tier,tier_expires_at,recovery_confirmed_at FROM users WHERE login_name_norm=:n"),
                          {"n": norm}).first()
        found = u is not None
        valid = self.hasher.verify(u[1] if found else self.hasher.fake_hash, req.password)  # 恒定做一次哈希
        if not (found and valid):
            with self.engine.begin() as c:
                ratelimit.hit(c, fail_key, flimit, fwin, self.now())
                self.audit(c, "login_fail", u[0] if u else None, ip, path, "bad_credentials")
            raise INVALID_CREDENTIALS
        if u[2] != "active":
            # 只有密码校验通过才会走到这里：对知道密码的人说明原因，不知道密码的人探不到账号状态
            with self.engine.begin() as c:
                self.audit(c, "login_blocked", u[0], ip, path, u[2])
            if u[2] == "disabled":
                raise ApiError(403, "account_disabled", "该账号已被停用")
            raise ApiError(403, "account_pending_deletion", "该账号正在注销中")

        now = self.now()
        cur_legal = self.legal.current()
        with self.engine.begin() as c:
            sess = self._create_session(c, u[0], req.client, ip, now, req.evict_device_id)
            required, versions = self._consent_state(c, u[0], cur_legal)
            self.audit(c, "login_ok", u[0], ip, path, req.client.channel)
        effective = effective_tier(u[3], u[4], now)
        return {"session": sess,
                "account": {"id": u[0], "login_name": norm, "tier": effective,
                            "tier_expires_at": u[4] if effective == TIER_FULL else None},
                "consent_required": required, "legal_versions": versions,
                "recovery_confirmed": u[5] is not None}

    # ---------- 账号信息 ----------
    def me(self, ctx: AuthCtx) -> dict:
        cur_legal = self.legal.current()
        with self.engine.begin() as c:
            u = c.execute(text("SELECT tier_expires_at,recovery_confirmed_at,status FROM users WHERE id=:i"), {"i": ctx.user_id}).first()
            required, versions = self._consent_state(c, ctx.user_id, cur_legal)
        return {"id": ctx.user_id, "login_name": ctx.login_name, "tier": ctx.tier,
                "tier_expires_at": u[0] if ctx.tier == TIER_FULL else None,
                "consent_required": required, "legal_versions": versions,
                "recovery_confirmed": u[1] is not None, "status": u[2]}

    def consent(self, ctx: AuthCtx, consent, ip: str, path: str) -> None:
        self._check_consent(consent)
        with self.engine.begin() as c:
            self._insert_consent(c, ctx.user_id, consent, self.now())
            self.audit(c, "consent", ctx.user_id, ip, path, "ok")

    def recovery_ack(self, ctx: AuthCtx, ip: str, path: str) -> None:
        with self.engine.begin() as c:
            c.execute(text("UPDATE users SET recovery_confirmed_at=:n WHERE id=:i"), {"n": self.now(), "i": ctx.user_id})
            self.audit(c, "recovery_ack", ctx.user_id, ip, path, "ok")

    # ---------- 设备 ----------
    def list_devices(self, ctx: AuthCtx) -> list[dict]:
        with self.engine.begin() as c:
            return self._devices(c, ctx.user_id, self.now(), None, ctx.session_id)

    def revoke_device(self, ctx: AuthCtx, device_id: str, ip: str, path: str) -> None:
        with self.engine.begin() as c:
            n = c.execute(text("UPDATE sessions SET revoked_at=:n WHERE id=:i AND user_id=:u AND revoked_at IS NULL"),
                          {"n": self.now(), "i": device_id, "u": ctx.user_id}).rowcount
            if n != 1:
                raise ApiError(404, "not_found", "未找到")  # 他人的设备一律 404
            self.audit(c, "device_revoke", ctx.user_id, ip, path, "ok")

    def revoke_others(self, ctx: AuthCtx, ip: str, path: str) -> int:
        with self.engine.begin() as c:
            n = c.execute(text("UPDATE sessions SET revoked_at=:n WHERE user_id=:u AND id<>:i AND revoked_at IS NULL"),
                          {"n": self.now(), "u": ctx.user_id, "i": ctx.session_id}).rowcount
            self.audit(c, "revoke_others", ctx.user_id, ip, path, str(n))
        return n

    # ---------- 改密 / 恢复 ----------
    def change_password(self, ctx: AuthCtx, old: str, new: str, ip: str, path: str) -> None:
        self._hit(f"pwchange:{ctx.user_id}", (10, 3600))
        with self.engine.begin() as c:
            stored = c.execute(text("SELECT password_hash,login_name_norm FROM users WHERE id=:i"), {"i": ctx.user_id}).first()
        if not self.hasher.verify(stored[0], old):
            self._audit_own("password_change", ctx.user_id, ip, path, "bad_old")
            raise ApiError(401, "invalid_credentials", "当前密码不正确")
        p = password_problem(new, stored[1])
        if p:
            raise ApiError(422, "weak_password", p)
        new_hash = self.hasher.hash(new)
        with self.engine.begin() as c:
            c.execute(text("UPDATE users SET password_hash=:p WHERE id=:i"), {"p": new_hash, "i": ctx.user_id})
            c.execute(text("UPDATE sessions SET revoked_at=:n WHERE user_id=:u AND id<>:i AND revoked_at IS NULL"),
                      {"n": self.now(), "u": ctx.user_id, "i": ctx.session_id})
            self.audit(c, "password_change", ctx.user_id, ip, path, "ok")

    def recover(self, login_name: str, recovery_code: str, new_password: str, ip: str, path: str = "/account/recover") -> dict:
        norm = normalize_login_name(login_name)[:64]
        self._hit(f"recover:acct:{norm}", self.s.recover_account_limit)
        self._hit(f"recover:ip:{ip}", (20, 3600))
        with self.engine.begin() as c:
            u = c.execute(text("SELECT u.id,u.status,r.code_hmac FROM users u LEFT JOIN recovery_codes r ON r.user_id=u.id WHERE u.login_name_norm=:n"),
                          {"n": norm}).first()
        want = u[2] if u and u[1] == "active" and u[2] else "0" * 64
        good = _hmac.compare_digest(want, recovery_hmac(self.s.secret_key, recovery_code))
        if not (u and u[1] == "active" and good):
            self.hasher.verify(self.hasher.fake_hash, "x")  # 与成功路径耗时接近
            self._audit_own("recover", u[0] if u else None, ip, path, "bad_code")
            raise ApiError(401, "invalid_recovery", "登录名或恢复码不正确")
        p = password_problem(new_password, norm)
        if p:
            raise ApiError(422, "weak_password", p)
        new_hash = self.hasher.hash(new_password)
        code, now = new_recovery_code(), self.now()
        with self.engine.begin() as c:
            c.execute(text("UPDATE users SET password_hash=:p, recovery_confirmed_at=NULL WHERE id=:i"), {"p": new_hash, "i": u[0]})
            c.execute(text("UPDATE recovery_codes SET code_hmac=:h, rotated_at=:n WHERE user_id=:i"),
                      {"h": recovery_hmac(self.s.secret_key, code), "n": now, "i": u[0]})
            c.execute(text("UPDATE sessions SET revoked_at=:n WHERE user_id=:i AND revoked_at IS NULL"), {"n": now, "i": u[0]})
            self.audit(c, "recover", u[0], ip, path, "ok")
        return {"recovery_code": code}

    # ---------- 注销 ----------
    def delete_account(self, ctx: AuthCtx, password: str, ip: str, path: str) -> int:
        """停用 + 吊销全部会话 + 进入冻结期；返回执行时间。管理员在任何副作用之前拒绝。"""
        if ctx.tier == TIER_ADMIN:
            raise ApiError(403, "admin_cannot_delete", "这是管理员账号，不能注销。")
        with self.engine.begin() as c:
            row = c.execute(text("SELECT password_hash,tier FROM users WHERE id=:u AND status='active'"),
                            {"u": ctx.user_id}).first()
        if row is not None and row[1] == TIER_ADMIN:
            raise ApiError(403, "admin_cannot_delete", "这是管理员账号，不能注销。")
        self._hit(f"delete:acct:{ctx.user_id}", (5, 3600))
        if row is None or not self.hasher.verify(row[0], password):
            self._audit_own("delete_fail", ctx.user_id, ip, path, "bad_password")
            raise ApiError(401, "invalid_credentials", "密码不正确")
        now = self.now()
        at = now + self.s.deletion_cooldown_days * 86400
        with self.engine.begin() as c:
            changed = c.execute(text("UPDATE users SET status='pending_deletion'"
                                     " WHERE id=:u AND status='active' AND tier<>'admin'"), {"u": ctx.user_id}).rowcount
            if not changed:
                tier = c.execute(text("SELECT tier FROM users WHERE id=:u"), {"u": ctx.user_id}).scalar()
                if tier == TIER_ADMIN:
                    raise ApiError(403, "admin_cannot_delete", "这是管理员账号，不能注销。")
                raise ApiError(401, "invalid_credentials", "账号状态已变更，请重新登录")
            c.execute(text("UPDATE sessions SET revoked_at=:n WHERE user_id=:u AND revoked_at IS NULL"), {"n": now, "u": ctx.user_id})
            # 云端备份立即删，不等冻结期（design §3.5）。代价：冻结期内恢复账号时备份已经没了。
            c.execute(text("DELETE FROM metadata_backups WHERE user_id=:u"), {"u": ctx.user_id})
            c.execute(text("INSERT OR REPLACE INTO deletion_requests(user_id,requested_at,execute_at) VALUES(:u,:n,:a)"),
                      {"u": ctx.user_id, "n": now, "a": at})
            self.audit(c, "delete_request", ctx.user_id, ip, path, "ok")
        return at

    # ---------- 心跳 ----------
    def heartbeat(self, ctx: AuthCtx, client) -> None:
        """每个设备（会话）每天最多记一次；同一账号当天首次出现才计入活跃数。多余的静默成功。"""
        now = self.now()
        day = stat_day(now)
        with self.engine.begin() as c:
            seen_user = c.execute(text("SELECT 1 FROM heartbeats WHERE day=:d AND user_id=:u LIMIT 1"), {"d": day, "u": ctx.user_id}).first()
            n = c.execute(text("INSERT OR IGNORE INTO heartbeats(day,session_id,user_id,channel,app_version,os,device) VALUES(:d,:s,:u,:ch,:v,:o,:dv)"),
                          {"d": day, "s": ctx.session_id, "u": ctx.user_id, "ch": ctx.channel,
                           "v": client.app_version, "o": client.os, "dv": client.device}).rowcount
            if n and not seen_user:
                c.execute(text("INSERT INTO daily_stats(day,active) VALUES(:d,1) ON CONFLICT(day) DO UPDATE SET active=active+1"), {"d": day})

    # ---------- 邀请码：只有一种用途，把 free 升级为 full（6 个自然月） ----------
    def create_invites(self, count: int = 1, days: int = 1) -> list[str]:
        """批量生成升级券（默认 1 个、1 天有效）。明文只在返回里出现一次，库里只有 HMAC。"""
        from .security import new_invite_code
        now = self.now()
        codes = [new_invite_code() for _ in range(max(1, min(int(count), 50)))]
        exp = now + max(1, int(days)) * 86400
        with self.engine.begin() as c:
            for code in codes:
                c.execute(text("INSERT INTO invites(code_hash,purpose,created_at,expires_at) VALUES(:h,:p,:n,:e)"),
                          {"h": invite_hash(self.s.secret_key, code), "p": TIER_FULL, "n": now, "e": exp})
        return codes

    def redeem_invite(self, ctx: AuthCtx, code: str, ip: str, path: str = "/account/redeem-invite") -> dict:
        """已登录账号兑换升级券；一码一人，已到期/未升级的从现在算，未到期的在原到期日上叠加。

        永久完整版（`tier='full'` 且 `tier_expires_at IS NULL`）直接拒绝：那种账号
        在这里会被算成 `base=now`，兑换一次就从"永久"缩水成"6 个月后到期"。
        拒绝时**不消耗**邀请码，码还能给别人用。
        """
        self._hit(f"invite:acct:{ctx.user_id}", (20, 3600))
        if ctx.tier == TIER_ADMIN:
            raise ApiError(409, "already_admin", "管理员账号无需兑换邀请码")
        now = self.now()
        with self.engine.begin() as c:
            u = c.execute(text("SELECT tier,tier_expires_at FROM users WHERE id=:u"), {"u": ctx.user_id}).first()
        if u is not None and u[0] == TIER_FULL and u[1] is None:
            self._audit_own("invite_redeem", ctx.user_id, ip, path, "permanent")
            raise ApiError(409, "already_permanent", "当前账号已是永久完整版，无需兑换邀请码")
        ih = invite_hash(self.s.secret_key, code.strip())
        with self.engine.begin() as c:
            row = c.execute(text("SELECT id FROM invites WHERE code_hash=:h AND used_by IS NULL "
                                 "AND (expires_at IS NULL OR expires_at>:n)"), {"h": ih, "n": now}).first()
        if row is None:
            self._audit_own("invite_redeem", ctx.user_id, ip, path, "invalid")
            raise ApiError(404, "invite_invalid", "邀请码无效或已使用")
        with self.engine.begin() as c:
            u = c.execute(text("SELECT tier,tier_expires_at FROM users WHERE id=:u"), {"u": ctx.user_id}).first()
            if u[0] == TIER_ADMIN:
                raise ApiError(409, "already_admin", "管理员账号无需兑换邀请码")
            base = u[1] if (u[0] == TIER_FULL and u[1] and u[1] > now) else now
            exp = add_months(base, FULL_MONTHS)
            n = c.execute(text("UPDATE invites SET used_by=:u, used_at=:t WHERE id=:i AND used_by IS NULL"),
                          {"u": ctx.user_id, "t": now, "i": row[0]}).rowcount
            if n != 1:  # 并发抢用：另一个请求先消费掉了
                raise ApiError(409, "invite_used", "邀请码已被使用")
            c.execute(text("UPDATE users SET tier=:f, tier_expires_at=:e WHERE id=:u"),
                      {"f": TIER_FULL, "e": exp, "u": ctx.user_id})
            self.audit(c, "invite_redeem", ctx.user_id, ip, path, "ok")
        return {"tier": TIER_FULL, "tier_expires_at": exp}

    def sweep_expired_tiers(self) -> int:
        """把已过期的 full 刷成 free（admin 不动）。读路径本来就会即时降级，这里只是让库里账实一致。"""
        now = self.now()
        with self.engine.begin() as c:
            rows = c.execute(text("SELECT id,tier_expires_at FROM users WHERE tier=:f AND tier_expires_at IS NOT NULL "
                                  "AND tier_expires_at<=:n"), {"f": TIER_FULL, "n": now}).all()
            for uid, exp in rows:
                c.execute(text("UPDATE users SET tier='free', tier_expires_at=NULL WHERE id=:u AND tier='full'"),
                          {"u": uid})
                self.audit(c, "tier_expired", uid, "ops", "", str(exp))
        return len(rows)

    def sweep_invites(self) -> int:
        """过期 1 天/已使用 1 天以上的邀请码物理删除（不保留使用记录）。"""
        cut = self.now() - 86400
        with self.engine.begin() as c:
            return c.execute(text(
                "DELETE FROM invites WHERE (used_by IS NULL AND expires_at IS NOT NULL AND expires_at<:c) "
                "OR (used_by IS NOT NULL AND used_at IS NOT NULL AND used_at<:c)"), {"c": cut}).rowcount
