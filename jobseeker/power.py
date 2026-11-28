"""Keep the machine awake for the duration of a scan.

This exists because of a measured failure mode, not for tidiness. On this Mac
the battery profile has ``sleep 1`` — the machine suspends **one minute** after
going idle. A full scan takes minutes, so macOS suspends it repeatedly and the
per-source watchdog then expires the moment the machine wakes: every source was
abandoned with zero jobs, and the log showed a 300s budget consuming 16 minutes
of wall time per source.

Each platform gets its own mechanism:

* **macOS** — ``caffeinate -i -s -m -w <pid>``. Plain ``-i`` proved insufficient
  on this machine: it only blocks *idle* sleep, and the battery profile also
  suspends the disk and the system. ``-s`` asks for the system-sleep assertion
  (honoured on AC power only) and ``-m`` blocks disk idle sleep.
* **Windows** — ``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)``
  via ``ctypes``, cleared again afterwards.
* **Linux** — left alone (headless servers rarely idle-suspend).

None of these can defeat a closed lid or a manual sleep, so the per-source
watchdog remains the backstop. The helper is a no-op when the platform has no
mechanism, when the tool is missing, or when the process is already inside a
keep-awake session (``JOBSEEKER_CAFFEINATED``), so wrapping a scan twice is
harmless.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from typing import Any, Iterator, Optional

_MARKER = "JOBSEEKER_CAFFEINATED"


def on_battery() -> Optional[bool]:
    """True when macOS reports battery power. None when it cannot be read.

    This matters more than it looks: ``sleep 1`` on the battery profile suspends
    the machine one minute after it goes idle, and a scan spends most of its time
    waiting on the network, so macOS considers it idle. Two consecutive scheduled
    runs lost 6 and 7 sources to timeouts while every failing API answered in
    under a second from the shell.
    """
    if sys.platform != "darwin" or not shutil.which("pmset"):
        return None
    try:
        out = subprocess.run(
            ["pmset", "-g", "ps"], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - host dependent
        return None
    if "Battery Power" in out:
        return True
    if "AC Power" in out:
        return False
    return None


def _child_env() -> dict:
    env = dict(os.environ)
    env[_MARKER] = "1"
    return env


#: SetThreadExecutionState flags (Windows).
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _win_hold() -> bool:
    """Ask Windows to stay awake. Returns True when the call was made."""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
        return True
    except Exception:  # noqa: BLE001 - never let this break a scan
        return False


def _win_release() -> None:
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
    except Exception:  # noqa: BLE001
        pass


@contextlib.contextmanager
def keep_awake(logger=None) -> Iterator[Optional[Any]]:
    """Hold off idle sleep while the block runs. Never raises."""
    proc: Optional[subprocess.Popen] = None
    win_held = False
    already = os.environ.get(_MARKER) == "1"

    if not already:
        if sys.platform == "darwin" and shutil.which("caffeinate"):
            try:
                proc = subprocess.Popen(
                    ["caffeinate", "-i", "-s", "-m", "-w", str(os.getpid())],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=_child_env(),
                )
                if logger:
                    # INFO, not DEBUG: whether the wake-lock engaged is exactly
                    # what you need to know when a scan mysteriously times out.
                    logger.info("已启用 caffeinate（-i -s -m），扫描期间阻止休眠")
                battery = on_battery()
                if battery and logger:
                    logger.warning(
                        "当前在用电池供电。电池模式下系统空闲 1 分钟即休眠，"
                        "扫描仍可能被挂起并导致部分来源超时——建议接通电源运行。"
                    )
            except OSError as exc:  # pragma: no cover - depends on the host
                if logger:
                    logger.debug("caffeinate 启动失败: %s", exc)
                proc = None
        elif sys.platform == "win32":
            win_held = _win_hold()
            if logger and win_held:
                logger.debug("已请求 Windows 阻止空闲休眠")

    try:
        yield proc
    finally:
        if proc is not None:
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=5)
        if win_held:
            _win_release()
