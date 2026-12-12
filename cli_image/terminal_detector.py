"""Fast foreground terminal detection + UI Automation IDE terminal detection."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import time
from dataclasses import dataclass
from typing import Literal

from cli_image.config import AppConfig

logger = logging.getLogger(__name__)

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.GetWindowRect.restype = wt.BOOL

_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE,
    wt.DWORD,
    wt.LPWSTR,
    ctypes.POINTER(wt.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL

_IDE_TERMINAL_KEYWORDS = (
    "terminal",
    "xterm",
    "jediterm",
    "jbterminal",
    "git bash",
    "powershell",
    "pwsh",
    "command prompt",
)


@dataclass(frozen=True)
class WindowRect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass(frozen=True)
class ForegroundInfo:
    hwnd: int
    process_name: str
    rect: WindowRect
    category: Literal["standalone", "ide", "other"]

    @property
    def is_git_bash(self) -> bool:
        return self.process_name.lower() == "mintty.exe"


class TerminalDetector:
    """Identifies standalone terminals quickly and IDE integrated terminals via UIA."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._proc_cache: dict[int, tuple[float, str]] = {}
        self._uia_instance = None
        self._uia_init_attempted = False

    def _terminal_set(self) -> set[str]:
        return {p.lower() for p in self._config.terminal_processes}

    def _ide_set(self) -> set[str]:
        return {p.lower() for p in self._config.ide_processes}

    def _get_process_name(self, hwnd: int) -> str:
        now = time.monotonic()
        cached = self._proc_cache.get(hwnd)
        if cached and (now - cached[0]) < 2.0:
            return cached[1]

        pid = wt.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""

        proc_name = ""
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                buf_len = wt.DWORD(512)
                buf = ctypes.create_unicode_buffer(512)
                if _kernel32.QueryFullProcessImageNameW(
                    handle, 0, buf, ctypes.byref(buf_len)
                ):
                    proc_name = os.path.basename(buf.value)
            finally:
                _kernel32.CloseHandle(handle)

        # Keep cache bounded
        if len(self._proc_cache) > 64:
            self._proc_cache.clear()
        self._proc_cache[hwnd] = (now, proc_name)
        return proc_name

    def _get_window_rect(self, hwnd: int) -> WindowRect:
        rect = wt.RECT()
        if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return WindowRect(rect.left, rect.top, rect.right, rect.bottom)
        return WindowRect(0, 0, 1280, 720)

    def get_foreground_info(self) -> ForegroundInfo | None:
        """Fast Win32 lookup (<0.3ms), safe to call inside WH_KEYBOARD_LL."""
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return None
        proc = self._get_process_name(hwnd)
        proc_lower = proc.lower()
        if proc_lower in self._terminal_set():
            category: Literal["standalone", "ide", "other"] = "standalone"
        elif proc_lower in self._ide_set():
            category = "ide"
        else:
            category = "other"
        rect = self._get_window_rect(hwnd)
        return ForegroundInfo(hwnd=int(hwnd), process_name=proc, rect=rect, category=category)

    def _get_uia(self):
        if self._uia_instance is not None:
            return self._uia_instance
        if self._uia_init_attempted:
            return None
        self._uia_init_attempted = True
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            self._uia_instance = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=uia_mod.IUIAutomation,
            )
            return self._uia_instance
        except Exception as exc:
            logger.warning("UI Automation initialization failed: %s", exc)
            return None

    def is_ide_terminal_focused(self) -> bool:
        """Run on worker thread to verify an IDE's focused control is its integrated terminal."""
        uia = self._get_uia()
        if uia is None:
            return False
        try:
            focused = uia.GetFocusedElement()
            if not focused:
                return False

            walker = uia.RawViewWalker
            el = focused
            saw_opaque_swing = False
            for depth in range(8):
                if not el:
                    break
                name = (getattr(el, "CurrentName", "") or "").lower()
                cls_name = (getattr(el, "CurrentClassName", "") or "").lower()
                auto_id = (getattr(el, "CurrentAutomationId", "") or "").lower()
                combined = f"{name} {cls_name} {auto_id}"
                if depth == 0:
                    logger.debug(
                        "UIA focused element: name=%r class=%r auto_id=%r",
                        name,
                        cls_name,
                        auto_id,
                    )
                    if cls_name in ("sunawtframe", "sunawtdialog"):
                        saw_opaque_swing = True
                if any(kw in combined for kw in _IDE_TERMINAL_KEYWORDS):
                    logger.debug(
                        "IDE terminal matched via UIA: name=%r class=%r auto_id=%r",
                        name,
                        cls_name,
                        auto_id,
                    )
                    return True
                try:
                    el = walker.GetParentElement(el)
                except Exception:
                    break
            if saw_opaque_swing and self._config.allow_opaque_ide_windows:
                logger.debug(
                    "IDE uses opaque Swing frame (SunAwtFrame); allowing image paste"
                )
                return True
            return False
        except Exception as exc:
            logger.debug("UIA focus inspection failed: %s", exc)
            return False
