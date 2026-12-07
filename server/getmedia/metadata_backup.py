"""曲库清单备份（元数据快照）的存储与校验。

设计见 docs/metadata-backup-design.md（v2）。三件事必须守住：

1. **服务器不解释内容**：表里只存 gzip 原样 BLOB + 用于列表页的少量元信息
   （字节数、sha256、counts、版本、机型）。恢复时把原字节原样发回去，客户端自己解析。
2. **校验全部通过后才计限频**：格式错的请求不该白白占掉一次 10 秒额度（§3.2）。
3. **注销即删**：提交注销时立即删（§3.5），不等冻结期。
"""
from __future__ import annotations

import hashlib
import json
import math
import secrets
import zlib
from typing import Any

from sqlalchemy import text

from .errors import ApiError

# ---- 上限（§3.4）----
GZIP_MAX = 512 * 1024          # 单份 gzip 后；nginx 的 client_max_body_size 是 1m，留了余量
RAW_MAX = 16 * 1024 * 1024     # 解压后，防解压炸弹
MAX_TRACKS = 8000
MAX_CATEGORIES = 500
MAX_PLAYLISTS = 200
MAX_PLAYLIST_ITEMS = 40000

# 单字段上限：客户端按 §2.1 组装时远低于这些值；超了说明组装有 bug 或有人伪造，
# 直接拒收比悄悄截断安全——截断会让恢复端拿到的数据与上传端不一致。
TITLE_MAX = 300
UPLOADER_MAX = 120
URL_MAX = 2048

KEEP = 3                        # 每个有效 Android 会话的最新一份之外，再保留最近 3 份
UPLOAD_INTERVAL_SECONDS = 10    # 同账号的各设备共用

_COUNT_KEYS = ("tracks", "categories", "playlists", "playlist_items")


def new_id() -> str:
    return "bkp_" + secrets.token_hex(8)


# 内容指纹里要剔掉的字段：快照每次上传都不一样、但都不代表"清单变了"。
#
# 顶层两个是客户端写进去的元信息（秒级时间戳、App 版本）；track 里的两个是**本机文件属性**，
# 云端同步下来的行入库时是 ``bytes=null / format=""``，文件真下载完才被回填
# （`TrackDao.markFilePresent` / `RedownloadRunner`）。它们一变，字节就变，但用户眼里的
# 清单一个字都没动。
_VOLATILE_KEYS = ("generated_at", "app_version")
_FILE_KEYS = ("bytes", "format")


def content_hash(data: dict) -> str:
    """按「清单内容」算指纹，与上传时刻、客户端版本、本机文件属性无关。

    不能直接用 `sha256(body)`：gzip 里装着秒级的 ``generated_at``，同一份清单每次的字节
    都不同，按字节去重等于没去重（这正是 0.1.64 之前那条 dedupe 从没命中的原因）。
    """
    body = {k: v for k, v in data.items() if k not in _VOLATILE_KEYS}
    tracks = body.get("tracks")
    if isinstance(tracks, list):
        body["tracks"] = [
            {k: v for k, v in t.items() if k not in _FILE_KEYS} if isinstance(t, dict) else t
            for t in tracks
        ]
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _invalid(detail: str = "备份内容不符合格式要求") -> ApiError:
    return ApiError(422, "backup_invalid", detail)


def _gunzip(body: bytes) -> bytes:
    """按流速解压并卡住上限：超了立刻停，不会先把 16 MiB 之外的内容读进内存。"""
    obj = zlib.decompressobj(16 + zlib.MAX_WBITS)  # 16+ 表示 gzip 容器
    try:
        out = obj.decompress(body, RAW_MAX + 1)
    except zlib.error:
        raise _invalid("备份内容不是有效的 gzip") from None
    if len(out) > RAW_MAX or obj.unconsumed_tail:
        raise ApiError(413, "backup_too_large", "备份内容过大")
    if not obj.eof:
        # 没读到 gzip 的 trailer：上传在传输中被截断了。放过去的话库里会存一份
        # "看起来合法、实际少了后半段"的快照，恢复时才发现不对。
        raise _invalid("备份内容不完整（gzip 流被截断）")
    if obj.unused_data:
        # gzip 流结束后还有字节：不是我们生成的格式，拒收而不是猜。
        raise _invalid("备份内容在 gzip 流之后还有多余数据")
    return out


def _text_field(item: dict, key: str, limit: int) -> str:
    value = item.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _invalid(f"{key} 必须是字符串")
    if len(value) > limit:
        raise _invalid(f"{key} 超过 {limit} 个字符")
    return value


def _require_list(data: dict, key: str) -> list:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise _invalid(f"{key} 必须是数组")
    return value


def parse(body: bytes) -> tuple[dict[str, Any], dict[str, int], bytes]:
    """解析并逐项校验；返回 (数据, counts, 解压后字节数)。任何不合法都抛 ApiError。"""
    if not body:
        raise _invalid("备份内容为空")
    if len(body) > GZIP_MAX:
        raise ApiError(413, "backup_too_large", "备份内容过大")
    raw = _gunzip(body)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _invalid("备份内容不是有效的 JSON") from None
    if not isinstance(data, dict):
        raise _invalid()
    if data.get("v") != 1:
        # 未知版本直接拒收，不做兼容猜测（§3.2 第 2 条）
        raise _invalid("不支持的备份版本")

    tracks = _require_list(data, "tracks")
    categories = _require_list(data, "categories")
    playlists = _require_list(data, "playlists")

    items = 0
    for track in tracks:
        if not isinstance(track, dict):
            raise _invalid("tracks 里存在非对象条目")
        # 去重键：缺了恢复时会撞 id（§3.2 第 5 条）
        if not _text_field(track, "platform", 32).strip():
            raise _invalid("track 缺少 platform")
        if not _text_field(track, "video_id", 128).strip():
            raise _invalid("track 缺少 video_id")
        _text_field(track, "title", TITLE_MAX)
        _text_field(track, "uploader", UPLOADER_MAX)
        _text_field(track, "source_url", URL_MAX)
        nested = track.get("playlists")
        if nested is not None and not isinstance(nested, list):
            raise _invalid("track.playlists 必须是数组")
        items += len(nested or [])

    if len(tracks) > MAX_TRACKS or len(categories) > MAX_CATEGORIES or len(playlists) > MAX_PLAYLISTS:
        raise ApiError(413, "backup_too_large", "备份条目过多")
    if items > MAX_PLAYLIST_ITEMS:
        raise ApiError(413, "backup_too_large", "备份条目过多")

    counts = {"tracks": len(tracks), "categories": len(categories),
              "playlists": len(playlists), "playlist_items": items}
    claimed = data.get("counts")
    if not isinstance(claimed, dict):
        raise _invalid("缺少 counts")
    for key in _COUNT_KEYS:
        value = claimed.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            raise _invalid("counts 格式不正确")
        if value != counts[key]:
            # 不一致 = 客户端组装有 bug，拒收比存一份自相矛盾的快照好
            raise _invalid("counts 与实际条目数不一致")
    return data, counts, raw


class MetadataBackupService:
    def __init__(self, engine, clock):
        self.engine = engine
        self.now = clock

    # ---------- 查询 ----------
    def list(self, user_id: str) -> dict:
        with self.engine.begin() as c:
            rows = c.execute(text(
                "SELECT id,bytes,counts_json,app_version,device,created_at "
                "FROM metadata_backups WHERE user_id=:u ORDER BY created_at DESC, rowid DESC"),
                {"u": user_id}).all()
        backups = [self._row(r) for r in rows]
        return {"backups": backups, "total_bytes": sum(b["bytes"] for b in backups), "keep": KEEP}

    def payload(self, user_id: str, backup_id: str) -> tuple[bytes, str]:
        with self.engine.begin() as c:
            row = c.execute(text(
                "SELECT payload,sha256 FROM metadata_backups WHERE id=:i AND user_id=:u"),
                {"i": backup_id, "u": user_id}).first()
        if row is None:
            # 别人的备份与不存在的备份回同一个 404，不做存在性区分
            raise ApiError(404, "backup_not_found", "备份不存在")
        return bytes(row[0]), row[1]

    # ---------- 上传 ----------
    def create(self, user_id: str, body: bytes, app_version: str = "", device: str = "",
               session_id: str | None = None) -> dict:
        data, counts, raw = parse(body)   # 先校验
        self._hit(user_id)             # 全部通过后才计限频
        backup_id, created_at = new_id(), int(self.now())
        digest = hashlib.sha256(body).hexdigest()
        chash = content_hash(data)
        with self.engine.begin() as c:
            # Android 按已认证会话独立去重；网页、手动调用及迁移前的老行共用 NULL 桶。
            # 不同设备即使清单相同也各留一份，不能用另一台设备的行作为本机的备份回执。
            #
            # 0.1.65 起按 `content_hash` 而不是 `sha256(body)` 比：后者含秒级时间戳，
            # 永远不可能命中，这条去重实际一直是死的。
            self._backfill_hashes(c, user_id)
            scope = "device_session_id IS NULL" if session_id is None else "device_session_id=:s"
            args = {"u": user_id, "h": chash}
            if session_id is not None:
                args["s"] = session_id
            same = c.execute(text(
                "SELECT id,created_at FROM metadata_backups WHERE user_id=:u AND content_hash=:h "
                f"AND {scope} ORDER BY created_at DESC, rowid DESC LIMIT 1"), args).first()
            if same is not None:
                return {"id": same[0], "created_at": same[1], "pruned": [], "duplicate": True}
            c.execute(text(
                "INSERT INTO metadata_backups(id,user_id,bytes,raw_bytes,sha256,counts_json,"
                "app_version,device,payload,created_at,content_hash,device_session_id) "
                "VALUES(:i,:u,:b,:r,:h,:c,:v,:d,:p,:t,:ch,:s)"),
                {"i": backup_id, "u": user_id, "b": len(body), "r": len(raw), "h": digest,
                 "c": json.dumps(counts, sort_keys=True), "v": app_version[:32], "d": device[:64],
                 "p": body, "t": created_at, "ch": chash, "s": session_id})
            pruned = self._prune(c, user_id)
        return {"id": backup_id, "created_at": created_at, "pruned": pruned, "duplicate": False}

    def _backfill_hashes(self, conn, user_id: str) -> None:
        """把老行的 `content_hash` 补上（每账号最多 3 行，只在有 NULL 时才动）。

        不补的话，升级后第一次上传会把"昨天那份内容相同的老备份"当成不存在，
        又多插一份——正好是这次要修的现象。
        """
        rows = conn.execute(text(
            "SELECT id,payload FROM metadata_backups WHERE user_id=:u AND content_hash IS NULL"),
            {"u": user_id}).all()
        for row in rows:
            try:
                data = json.loads(_gunzip(bytes(row[1])).decode("utf-8"))
                if not isinstance(data, dict):
                    continue
                conn.execute(text("UPDATE metadata_backups SET content_hash=:h WHERE id=:i"),
                             {"h": content_hash(data), "i": row[0]})
            except (ApiError, zlib.error, UnicodeDecodeError, json.JSONDecodeError):
                # 老行内容不合法（理论上不该有）：留着 NULL，不影响新上传
                continue


    def _prune(self, conn, user_id: str) -> list[str]:
        """保留每个有效 Android 会话的最新一份，再保留其他快照中最近 KEEP 份。

        NULL 桶、已吊销或已过期会话的快照都参加普通轮转。created_at 相同时用 rowid
        决定先后，保证同一批数据每次剪掉的行一致。
        """
        rows = conn.execute(text(
            "SELECT id,device_session_id FROM metadata_backups WHERE user_id=:u "
            "ORDER BY created_at DESC, rowid DESC"), {"u": user_id}).all()
        active = {r[0] for r in conn.execute(text(
            "SELECT id FROM sessions WHERE user_id=:u AND channel='android' "
            "AND revoked_at IS NULL AND expires_at>:n"),
            {"u": user_id, "n": int(self.now())})}
        protected_sessions: set[str] = set()
        ordinary: list[str] = []
        for backup_id, session_id in rows:
            if session_id in active and session_id not in protected_sessions:
                protected_sessions.add(session_id)
            else:
                ordinary.append(backup_id)
        stale = ordinary[KEEP:]
        for backup_id in stale:
            conn.execute(text("DELETE FROM metadata_backups WHERE id=:i"), {"i": backup_id})
        return stale

    def _hit(self, user_id: str) -> None:
        now = self.now()
        key = {"key": f"meta-backup:{user_id}"}
        with self.engine.begin() as c:
            last = c.execute(text("SELECT MAX(window_start) FROM rate_limits WHERE key=:key"), key).scalar_one()
            if last is not None and now < last + UPLOAD_INTERVAL_SECONDS:
                retry = math.ceil(last + UPLOAD_INTERVAL_SECONDS - now)
                raise ApiError(429, "rate_limited", "备份太频繁，请稍后再试",
                               headers={"Retry-After": str(retry)})
            c.execute(text("DELETE FROM rate_limits WHERE key=:key"), key)
            c.execute(text("INSERT INTO rate_limits(key,window_start,count) VALUES(:key,:now,1)"),
                      {**key, "now": now})

    # ---------- 删除 ----------
    def delete(self, user_id: str, backup_id: str) -> int:
        with self.engine.begin() as c:
            return c.execute(text("DELETE FROM metadata_backups WHERE id=:i AND user_id=:u"),
                             {"i": backup_id, "u": user_id}).rowcount

    def delete_all(self, user_id: str) -> int:
        with self.engine.begin() as c:
            return c.execute(text("DELETE FROM metadata_backups WHERE user_id=:u"),
                             {"u": user_id}).rowcount

    # ---------- 注销 ----------
    def delete_for_user(self, conn, user_id: str) -> None:
        """给注销流程用：传进来的是事务连接，和停用账号在同一个事务里。"""
        conn.execute(text("DELETE FROM metadata_backups WHERE user_id=:u"), {"u": user_id})

    @staticmethod
    def _row(row) -> dict:
        try:
            counts = json.loads(row[2])
        except (TypeError, ValueError):
            counts = {}
        return {"id": row[0], "bytes": row[1], "counts": counts,
                "app_version": row[3], "device": row[4], "created_at": row[5]}


__all__ = ["MetadataBackupService", "parse", "content_hash", "GZIP_MAX", "RAW_MAX", "KEEP", "UPLOAD_INTERVAL_SECONDS"]
