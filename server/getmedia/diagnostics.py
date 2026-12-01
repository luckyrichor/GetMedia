"""提取失败上报（P2f）。

手机端把自己失败的条目回传，服务端只做归类查询：不改库、不重试、不自动下载。
诊断信息里**不允许**出现 Cookie、直链签名或设备标识——长度与字段都在入口裁剪。

上报除了给人看的一行摘要（`detail`），还可以带一段**诊断全文**（`log`）：手机端把
这次提取的每一行过程都记在本地档案里，失败时一并回传。全文不进库，落成
``<数据目录>/diagnostics/<日期>/<时间>-<平台>-<作品>-r<上报号>-<随机>.log``——
文件名带日期、上报号与随机后缀，同一秒内同一个作品上报多次也不会互相覆盖。
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from . import ratelimit
from .config import Settings

log = logging.getLogger("getmedia.diagnostics")

#: 一次上报的日志全文上限（与入口的 max_length 对齐）
MAX_LOG_CHARS = 20000


class ReportError(Exception):
    def __init__(self, code: str, detail: str, status: int = 400):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def _slug(part: str, limit: int = 24) -> str:
    """把平台名/作品号压成文件名安全的片段：只留 ASCII 字母数字与 ._-，其余变 -。"""
    kept = re.sub(r"[^0-9A-Za-z._-]+", "-", part or "").strip("-.")
    return kept[:limit] or "x"


def prune_logs(settings: Settings, cut: int) -> int:
    """删掉保留期之前的日志目录（按天建目录，整目录删掉即可）。返回删掉的文件数。"""
    root = Path(settings.diagnostics_dir)
    if not root.is_dir():
        return 0
    removed = 0
    for day in root.iterdir():
        if not day.is_dir() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day.name):
            continue
        try:
            stamp = time.mktime(time.strptime(day.name, "%Y-%m-%d"))
        except (ValueError, OverflowError):
            continue
        if stamp >= cut:
            continue
        for f in day.iterdir():
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
        try:
            day.rmdir()
        except OSError:
            pass
    return removed


class DiagnosticsService:
    def __init__(self, engine: Engine, settings: Settings, clock):
        self.engine, self.s, self.clock = engine, settings, clock

    def now(self) -> int:
        return int(self.clock())

    def record(self, user_id: str, *, platform: str, video_id: str, stage: str, error_code: str,
               detail: str = "", client_version: str = "", track_id: int | None = None,
               log_text: str = "") -> dict:
        now = self.now()
        # 限流单独一个短事务：被拒绝时不能连计数一起回滚（见 ratelimit 的说明）。
        with self.engine.begin() as c:
            ok, retry = ratelimit.hit(c, f"diag:acct:{user_id}", *self.s.diagnostics_report_limit, now)
        if not ok:
            raise ReportError("rate_limited", "上报太频繁，请稍后再试", 429)
        with self.engine.begin() as c:
            c.execute(text(
                "INSERT INTO extraction_failures(user_id, platform, video_id, track_id, stage, error_code,"
                " detail, client_version, created_at) VALUES(:u,:p,:v,:t,:s,:e,:d,:cv,:n)"),
                {"u": user_id, "p": platform[:32], "v": video_id[:64], "t": track_id, "s": stage[:32],
                 "e": error_code[:64], "d": detail[:2000], "cv": client_version[:32], "n": now})
            rid = int(c.execute(text("SELECT last_insert_rowid()")).scalar_one())
            rel = self._write_log(rid, platform, video_id, log_text, now)
            if rel:
                c.execute(text("UPDATE extraction_failures SET log_file=:f WHERE id=:i"),
                          {"f": rel, "i": rid})
        return self.get(user_id, rid)

    def _write_log(self, report_id: int, platform: str, video_id: str, body: str, now: int) -> str:
        """落一份日志全文，返回相对路径；写不进去就返回空串（上报本身不能因此失败）。"""
        body = (body or "").strip()
        if not body:
            return ""
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        stamp = time.strftime("%H%M%S", time.localtime(now))
        name = f"{stamp}-{_slug(platform)}-{_slug(video_id)}-r{report_id}-{uuid.uuid4().hex[:8]}.log"
        rel = f"{day}/{name}"
        header = (f"# GetMedia 提取失败上报 #{report_id}\n"
                  f"# 时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))}\n"
                  f"# 平台：{platform or '-'}　作品：{video_id or '-'}\n"
                  f"# 这段文字来自手机端本地诊断档案，不含 Cookie 与令牌。\n\n")
        try:
            path = Path(self.s.diagnostics_dir) / day / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(header + body[:MAX_LOG_CHARS], encoding="utf-8")
        except OSError:
            log.warning("失败上报日志写入失败 report=%s", report_id, exc_info=True)
            return ""
        return rel

    def read_log(self, report_id: int) -> str:
        """读回报上来的日志全文（只给管理员，见 diagnostics_api）。"""
        row = self.get(None, report_id)
        rel = row.get("log_file") or ""
        if not rel:
            raise ReportError("log_not_found", "这条上报没有附日志", 404)
        root = Path(self.s.diagnostics_dir).resolve()
        path = (root / rel).resolve()
        if not path.is_relative_to(root):
            raise ReportError("log_not_found", "日志路径不合法", 404)
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            raise ReportError("log_not_found", "日志文件已不存在（可能已过保留期）", 404) from None

    def list(self, user_id: str | None, *, limit: int = 100, platform: str | None = None) -> list[dict]:
        """``user_id=None`` 表示跨账号（只给管理员的库维护页用）。"""
        sql = ("SELECT id, platform, video_id, track_id, stage, error_code, detail, client_version,"
               " log_file, created_at FROM extraction_failures WHERE 1=1")
        params: dict = {"l": limit}
        if user_id is not None:
            sql += " AND user_id=:u"
            params["u"] = user_id
        if platform:
            sql += " AND platform=:p"
            params["p"] = platform
        sql += " ORDER BY id DESC LIMIT :l"
        with self.engine.begin() as c:
            return [dict(r._mapping) for r in c.execute(text(sql), params).all()]

    def get(self, user_id: str | None, report_id: int) -> dict:
        sql = ("SELECT id, platform, video_id, track_id, stage, error_code, detail, client_version,"
               " log_file, created_at FROM extraction_failures WHERE id=:i")
        params: dict = {"i": report_id}
        if user_id is not None:
            sql += " AND user_id=:u"
            params["u"] = user_id
        with self.engine.begin() as c:
            row = c.execute(text(sql), params).first()
        if row is None:
            raise ReportError("report_not_found", "上报记录不存在", 404)
        return dict(row._mapping)

    def summary(self, user_id: str | None, days: int = 7) -> list[dict]:
        cut = self.now() - days * 86400
        sql = ("SELECT platform, error_code, COUNT(*) n FROM extraction_failures"
               " WHERE created_at>=:c")
        params: dict = {"c": cut}
        if user_id is not None:
            sql += " AND user_id=:u"
            params["u"] = user_id
        sql += " GROUP BY platform, error_code ORDER BY n DESC"
        with self.engine.begin() as c:
            rows = c.execute(text(sql), params).all()
        return [dict(r._mapping) for r in rows]


__all__ = ["DiagnosticsService", "ReportError", "prune_logs", "MAX_LOG_CHARS"]
