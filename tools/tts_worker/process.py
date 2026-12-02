"""Subprocess execution with whole-process-tree cancellation.

On Windows a Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` is the
primary mechanism: if the worker crashes, the OS closes the handle and every
child (including 8-bit worker processes spawned by Applio) is terminated.  If
job assignment is not possible we fall back to ``taskkill /PID <pid> /T /F``.

On POSIX (only used by the unit tests) the child gets its own session and the
whole process group is signalled.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from .paths import ensure_dir
from .progress import JobLog, ProgressParser

IS_WINDOWS = os.name == "nt"
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


@dataclass
class ProcessResult:
    argv: list[str]
    returncode: int
    cancelled: bool = False
    timed_out: bool = False
    duration: float = 0.0
    tail: str = ""
    last_progress: float | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.cancelled and not self.timed_out


def taskkill_argv(pid: int) -> list[str]:
    """The exact fallback command; no shell, no user-supplied arguments."""

    return ["taskkill", "/PID", str(int(pid)), "/T", "/F"]


class _WindowsJob:
    """Minimal wrapper around a kill-on-close Windows Job Object."""

    def __init__(self) -> None:
        self.handle = None
        self.error: str | None = None
        if not IS_WINDOWS:
            self.error = "not windows"
            return
        try:
            self.handle = _create_kill_on_close_job()
        except OSError as exc:  # pragma: no cover - Windows only
            self.error = str(exc)

    def assign(self, process: subprocess.Popen) -> bool:
        if self.handle is None:
            return False
        try:  # pragma: no cover - Windows only
            _assign_process(self.handle, process)
            return True
        except OSError as exc:
            self.error = str(exc)
            return False

    def terminate(self, exit_code: int = 1) -> bool:
        if self.handle is None:
            return False
        try:  # pragma: no cover - Windows only
            _terminate_job(self.handle, exit_code)
            return True
        except OSError:
            return False

    def close(self) -> None:
        if self.handle is not None:
            try:  # pragma: no cover - Windows only
                _close_handle(self.handle)
            finally:
                self.handle = None

    def __enter__(self) -> "_WindowsJob":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


if IS_WINDOWS:  # pragma: no cover - Windows only

    class _LARGE_INTEGER(ctypes.Union):
        _fields_ = [
            ("LowPart", ctypes.c_uint32),
            ("HighPart", ctypes.c_int32),
            ("QuadPart", ctypes.c_int64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", _LARGE_INTEGER),
            ("PerJobUserTimeLimit", _LARGE_INTEGER),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    _kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    _kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    _kernel32.SetInformationJobObject.restype = ctypes.c_int
    _kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    _kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _kernel32.TerminateJobObject.restype = ctypes.c_int
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_int

    def _create_kill_on_close_job() -> int:
        handle = _kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            code = ctypes.get_last_error()
            _kernel32.CloseHandle(handle)
            raise ctypes.WinError(code)
        return int(handle)

    def _assign_process(handle: int, process: subprocess.Popen) -> None:
        # Popen exposes the process handle on Windows as _handle.
        process_handle = int(getattr(process, "_handle"))
        if not _kernel32.AssignProcessToJobObject(handle, process_handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def _terminate_job(handle: int, exit_code: int) -> None:
        if not _kernel32.TerminateJobObject(handle, exit_code):
            raise ctypes.WinError(ctypes.get_last_error())

    def _close_handle(handle: int) -> None:
        _kernel32.CloseHandle(handle)

else:

    def _create_kill_on_close_job() -> int:  # pragma: no cover
        raise OSError("Windows job objects are unavailable")

    def _assign_process(handle: int, process: subprocess.Popen) -> None:  # pragma: no cover
        raise OSError("Windows job objects are unavailable")

    def _terminate_job(handle: int, exit_code: int) -> None:  # pragma: no cover
        raise OSError("Windows job objects are unavailable")

    def _close_handle(handle: int) -> None:  # pragma: no cover
        return None


class ProcessRunner:
    """Run one fixed argv, stream its log, and support tree cancellation.

    ``argv`` must already be a list of trusted, separately validated
    arguments; this class never uses a shell and never parses user text into a
    command line.
    """

    def __init__(
        self,
        *,
        log_path: Path,
        tail_chars: int = 32768,
        progress_callback: Callable[[float | None, str], None] | None = None,
        phase: str = "running",
        cancel_event: threading.Event | None = None,
        poll_interval: float = 0.15,
        total_epochs: int | None = None,
        progress_passes: int = 1,
    ):
        self.log_path = Path(log_path)
        self.tail_chars = tail_chars
        self.progress_callback = progress_callback
        self.phase = phase
        self.cancel_event = cancel_event
        self.poll_interval = poll_interval
        self._parser = ProgressParser(total_epochs, passes=progress_passes)
        self._last_reported = -1.0

    def run(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float | None = None,
    ) -> ProcessResult:
        ensure_dir(Path(cwd))
        started = time.monotonic()
        creationflags = 0
        popen_kwargs: dict[str, object] = {}
        if IS_WINDOWS:
            creationflags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
            popen_kwargs["creationflags"] = creationflags
        else:
            popen_kwargs["start_new_session"] = True

        with JobLog(self.log_path, tail_chars=self.tail_chars) as log:
            log.note(f"$ {' '.join(argv)}\n")
            try:
                process = subprocess.Popen(
                    argv,
                    cwd=str(cwd),
                    env=dict(env),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=0,
                    **popen_kwargs,
                )
            except OSError as exc:
                log.note(f"failed to start: {exc}\n")
                return ProcessResult(
                    argv=list(argv),
                    returncode=127,
                    duration=time.monotonic() - started,
                    tail=log.tail.text(),
                    error=str(exc),
                )

            job = _WindowsJob()
            if job.handle is None or not job.assign(process):
                log.note(f"job object unavailable: {job.error or 'unknown'}\n")
                job.close()

            reader = threading.Thread(
                target=self._drain,
                args=(process.stdout, log),
                name="tts-subprocess-reader",
                daemon=True,
            )
            reader.start()

            cancelled = False
            timed_out = False
            try:
                while process.poll() is None:
                    if self.cancel_event is not None and self.cancel_event.is_set():
                        cancelled = True
                        self._terminate(process, job)
                        break
                    if timeout is not None and time.monotonic() - started > timeout:
                        timed_out = True
                        self._terminate(process, job)
                        break
                    time.sleep(self.poll_interval)
            finally:
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                    process.kill()
                    process.wait(timeout=10)
                reader.join(timeout=10)
                # Closing the job after the process exits also kills any
                # grandchildren that outlived their parent.
                job.close()

            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            duration = time.monotonic() - started
            if cancelled:
                log.note("cancelled by request\n")
            elif timed_out:
                log.note(f"timed out after {timeout:.0f}s\n")
            else:
                log.note(f"exit code {process.returncode}\n")
            return ProcessResult(
                argv=list(argv),
                returncode=int(process.returncode if process.returncode is not None else -1),
                cancelled=cancelled,
                timed_out=timed_out,
                duration=duration,
                tail=log.tail.text(),
                last_progress=self._parser.percent,
            )

    def _drain(self, stream, log: JobLog) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                for line in log.write(chunk):
                    self._report(line)
        except (OSError, ValueError):
            return
        finally:
            for line in log._lines.flush():  # noqa: SLF001 - same module family
                self._report(line)

    def _report(self, line: str) -> None:
        value = self._parser.observe(line)
        if self.progress_callback is None:
            return
        if value is not None and value > self._last_reported:
            self._last_reported = value
        self.progress_callback(self._last_reported if self._last_reported >= 0 else None, self.phase)

    @staticmethod
    def _terminate(process: subprocess.Popen, job: _WindowsJob) -> None:
        if IS_WINDOWS:
            if job.terminate():
                return
            try:
                subprocess.run(
                    taskkill_argv(process.pid),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                    creationflags=CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            try:
                process.terminate()
            except OSError:
                pass
            return
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                process.terminate()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            try:
                process.kill()
            except OSError:
                pass
