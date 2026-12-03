"""概览页那 5 项运行上限：网页上改完直接落到服务器，并在当前进程里立即生效。

为什么另开一个文件而不是复用 ``runtime.json``：注册开关那份由管理 CLI 原子改写，
它的 ``write()`` 只认 ``registration_open`` / ``invite_required`` / ``maintenance`` 三个键，
把上限塞进去会被 CLI 下一次改写顺手抹掉。所以上限单独落 ``limits.json``（同在数据目录）。

生效方式：``Settings`` 是 frozen dataclass，各服务在启动时拿到的是**同一个实例**
（``MediaStore.s``、``CreatorJobs.s``、``creator_rt`` 的代理都指向它）。改上限时
①写文件（重启后仍然有效）；②``apply_live`` 就地改那个实例的字段，于是配额、
缓存时长、批量上限在下一个请求就按新值算，不需要重启 API。

安全边界：这里只管**数值上限**，不碰密钥、路径、开关这类启动期配置；文件里出现
未知键或越界值时忽略并记日志，坏文件不会让服务起不来。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .config import Settings

log = logging.getLogger("getmedia.limits")

GIB = 1024 ** 3


@dataclass(frozen=True)
class LimitSpec:
    """一项可改上限：Settings 字段名 + 界面文案 + 允许区间（按存储口径）。"""
    field: str
    label: str
    minimum: int
    maximum: int
    #: 界面上的范围说明，直接回给前端，避免两边各写一套口径
    hint: str

    def problem(self, value: int) -> str | None:
        """越界时返回一句能直接展示的话；合法返回 None。"""
        if not isinstance(value, int) or isinstance(value, bool):
            return f"{self.label}必须是整数"
        if not self.minimum <= value <= self.maximum:
            return f"{self.label}只能在 {self.hint} 之间"
        return None


SPECS: tuple[LimitSpec, ...] = (
    # 单条提取的临时缓存保留时长：1 小时 – 30 天
    LimitSpec("cache_ttl_seconds", "媒体缓存时间", 3600, 30 * 86400, "1 小时到 30 天"),
    # 两个池子都允许 0（= 关闭该存放方式），上限 50 GB
    LimitSpec("cache_quota_bytes", "媒体缓存上限", 0, 50 * GIB, "0 到 50 GB"),
    LimitSpec("archive_quota_bytes", "媒体存储上限", 0, 50 * GIB, "0 到 50 GB"),
    LimitSpec("creator_max_items", "最近 N 条上限", 1, 200, "1 到 200 条"),
    LimitSpec("creator_max_start", "提取起点上限", 1, 2000, "1 到 2000 条"),
    # Agent 页面：完整版账号用**服务端密钥**时每天能调用多少次（管理员不限次；
    # 用户自带密钥也不计次）。0 = 关闭完整版调用。
    LimitSpec("llm_daily_cap", "Agent 每日调用上限", 0, 100000, "0 到 100000 次"),
)

BY_FIELD = {s.field: s for s in SPECS}


def current_values(settings: Settings) -> dict[str, int]:
    """当前生效的 5 个值（已含网页改过的部分）。"""
    return {s.field: int(getattr(settings, s.field)) for s in SPECS}


def ranges() -> dict[str, dict]:
    """回给前端的允许区间，口径与 ``Settings`` 字段一致（秒 / 字节 / 条）。"""
    return {s.field: {"min": s.minimum, "max": s.maximum, "hint": s.hint} for s in SPECS}


class LimitsStore:
    """``limits.json``：只存网页改过的那几项，没写到的沿用环境变量。"""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> dict[str, int]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            log.error("limits.json 无法解析，按环境变量里的值处理")
            return {}
        if not isinstance(raw, dict):
            log.error("limits.json 不是对象，按环境变量里的值处理")
            return {}
        out: dict[str, int] = {}
        for spec in SPECS:
            value = raw.get(spec.field)
            if value is None:
                continue
            problem = spec.problem(value)
            if problem:
                log.error("limits.json 里的 %s 不合法（%s），忽略", spec.field, problem)
                continue
            out[spec.field] = int(value)
        return out

    def save(self, values: dict[str, int], *, updated_by: str = "") -> dict[str, int]:
        """合并写入并原子替换；返回合并后的全部覆盖项。"""
        with self._lock:
            merged = {**self.load(), **values}
            payload = dict(merged)
            payload["updated_at"] = int(time.time())
            payload["updated_by"] = updated_by[:64]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
            return merged

    def apply(self, settings: Settings) -> Settings:
        """启动时用文件里的覆盖值构造 Settings（服务在拿到它之后才构造）。"""
        overrides = self.load()
        if not overrides:
            return settings
        log.info("按 limits.json 覆盖运行上限：%s", ", ".join(f"{k}={v}" for k, v in sorted(overrides.items())))
        return replace(settings, **overrides)


def apply_live(settings: Settings, values: dict[str, int]) -> None:
    """把改动写进正在被各服务共用的 Settings 实例。

    frozen dataclass 只是挡住普通赋值；这里就地换字段，是因为各服务持有的就是
    这一个对象（换一个新实例它们看不见）。仅用于上面 ``SPECS`` 登记过的数值项。
    """
    for field, value in values.items():
        if field not in BY_FIELD:
            raise KeyError(field)
        object.__setattr__(settings, field, int(value))
