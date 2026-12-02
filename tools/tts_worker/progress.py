"""Bounded log tail and progress parsing for long-running subprocesses."""

from __future__ import annotations

import re
import time
from collections import deque
from pathlib import Path
from typing import Callable

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PERCENT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*%")
_FRACTION_RE = re.compile(r"(?<![\d.])(\d{1,7})\s*/\s*(\d{1,7})(?![\d.])")
_EPOCH_RE = re.compile(r"(?:epoch|Epoch|EPOCH)\s*[:#]?\s*(\d{1,7})\s*/\s*(\d{1,7})")
_LOSS_RE = re.compile(r"(?:loss|Loss)\s*[=:]\s*([0-9.]+)")


def strip_ansi(text: str) -> str:
    text = _ANSI_RE.sub("", text)
    text = text.replace("\x08", "")
    return _CONTROL_RE.sub("", text)


class LineBuffer:
    """Turn arbitrary byte chunks into lines split on CR, LF or CRLF.

    tqdm writes progress updates with ``\\r``; treating those as line breaks is
    what makes the parser see every update instead of one giant line.
    """

    def __init__(self, max_line: int = 8192):
        self.max_line = max_line
        self._buf = ""

    def feed(self, data: bytes) -> list[str]:
        text = data.decode("utf-8", "replace")
        self._buf += text
        lines: list[str] = []
        start = 0
        for index, char in enumerate(self._buf):
            if char in "\r\n":
                piece = self._buf[start:index]
                if piece:
                    lines.append(piece[: self.max_line])
                start = index + 1
        self._buf = self._buf[start:]
        if len(self._buf) > self.max_line:
            lines.append(self._buf[: self.max_line])
            self._buf = ""
        return lines

    def flush(self) -> list[str]:
        if not self._buf:
            return []
        piece = self._buf[: self.max_line]
        self._buf = ""
        return [piece] if piece else []


class LogTail:
    """Keep the last N characters of a job log for event payloads."""

    def __init__(self, max_chars: int = 32768):
        self.max_chars = max(1024, int(max_chars))
        self._chunks: deque[str] = deque()
        self._size = 0

    def append(self, text: str) -> None:
        if not text:
            return
        text = strip_ansi(text)
        self._chunks.append(text)
        self._size += len(text)
        while self._size > self.max_chars and self._chunks:
            head = self._chunks[0]
            overflow = self._size - self.max_chars
            if len(head) <= overflow:
                self._chunks.popleft()
                self._size -= len(head)
            else:
                self._chunks[0] = head[overflow:]
                self._size -= overflow
                break

    def text(self) -> str:
        return "".join(self._chunks)

    def clear(self) -> None:
        self._chunks.clear()
        self._size = 0


class JobLog:
    """Append-only on-disk log plus a bounded in-memory tail."""

    def __init__(self, path: Path, *, tail_chars: int = 32768):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.tail = LogTail(tail_chars)
        self._fh = open(self.path, "ab", buffering=0)
        self._lines = LineBuffer()
        self._progress = ProgressParser()

    def write(self, data: bytes) -> list[str]:
        if not data:
            return []
        self._fh.write(data)
        plain = data.decode("utf-8", "replace")
        self.tail.append(plain)
        lines = self._lines.feed(data)
        for line in lines:
            self._progress.observe(line)
        return lines

    def note(self, message: str) -> None:
        try:
            self.write((message.rstrip("\n") + "\n").encode("utf-8"))
        except OSError:
            pass

    def close(self) -> None:
        try:
            for line in self._lines.flush():
                self._progress.observe(line)
                self.tail.append(line)
            self._fh.close()
        except OSError:
            pass

    def __enter__(self) -> "JobLog":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def last_progress(self) -> float | None:
        return self._progress.percent


class ProgressParser:
    """Best-effort parser for tqdm/Applio/audio-separator output.

    It does not invent progress: ``None`` means "no measurable progress yet".
    """

    def __init__(self, total_epochs: int | None = None, *, passes: int = 1) -> None:
        self.total_epochs = total_epochs
        self.percent: float | None = None
        self.epoch: tuple[int, int] | None = None
        self.last_loss: float | None = None
        self.last_line: str = ""
        self.last_update: float = 0.0
        self._passes = passes
        self._pass_number = 0
        self._pass_progress = 0.0

    def observe(self, line: str) -> float | None:
        cleaned = strip_ansi(line).strip()
        if not cleaned:
            return None
        self.last_line = cleaned[:500]
        value: float | None = None

        applio_epoch = re.search(r"\bepoch=(\d+)\b(?:.*?\bbatch=(\d+)/(\d+))?", cleaned)
        if applio_epoch and self.total_epochs:
            current = int(applio_epoch[1])
            batch, count = (int(applio_epoch[2]), int(applio_epoch[3])) if applio_epoch[2] else (1, 1)
            self.epoch = (current, self.total_epochs)
            value = 100 * (current - 1 + batch / max(count, 1)) / self.total_epochs
        epoch = _EPOCH_RE.search(cleaned)
        if epoch:
            current, total = int(epoch.group(1)), int(epoch.group(2))
            if total > 0:
                self.epoch = (current, total)
                value = min(100.0, max(0.0, current * 100.0 / total))
        if value is None and not self.total_epochs:
            percent = _PERCENT_RE.search(cleaned)
            if percent:
                value = float(percent.group(1))
        if value is None and not self.total_epochs:
            fraction = _FRACTION_RE.search(cleaned)
            if fraction:
                current, total = int(fraction.group(1)), int(fraction.group(2))
                if total > 0 and current <= total:
                    value = current * 100.0 / total
        loss = _LOSS_RE.search(cleaned)
        if loss:
            try:
                self.last_loss = float(loss.group(1))
            except ValueError:
                pass

        if value is not None:
            value = max(0.0, min(100.0, value))
            if self._passes > 1:
                if self._pass_progress >= 99 and value <= 10 and self._pass_number < self._passes - 1:
                    self._pass_number += 1
                    self._pass_progress = 0.0
                self._pass_progress = max(self._pass_progress, value)
                value = (100 * self._pass_number + self._pass_progress) / self._passes
            self.percent = value
            self.last_update = time.monotonic()
        return value


class PhaseProgress:
    """Map a subprocess's 0-100 progress into a slice of the job's 0-100."""

    def __init__(
        self,
        start: float,
        end: float,
        callback: Callable[[float | None, str], None],
        *,
        phase: str,
    ):
        self.start = start
        self.end = end
        self.callback = callback
        self.phase = phase
        self._last = -1.0

    def __call__(self, local: float | None, parser: ProgressParser | None = None) -> None:
        if local is None:
            return
        global_value = self.start + (self.end - self.start) * (local / 100.0)
        if global_value <= self._last:
            return
        self._last = global_value
        self.callback(global_value, self.phase)

    def announce(self, message: str = "") -> None:
        self.callback(self.start if self._last < 0 else self._last, self.phase)


class ThrottledReporter:
    """At most one callback per interval, but always allow the final value."""

    def __init__(self, callback: Callable[[float | None, str], None], interval: float = 0.8):
        self.callback = callback
        self.interval = interval
        self._last_time = 0.0
        self._last_value = -1.0
        self._last_phase = ""

    def __call__(self, value: float | None, phase: str) -> None:
        now = time.monotonic()
        changed = phase != self._last_phase
        advanced = value is not None and value - self._last_value >= 0.5
        if changed or (advanced and now - self._last_time >= self.interval):
            self.callback(value, phase)
            self._last_time = now
            self._last_value = value if value is not None else self._last_value
            self._last_phase = phase
