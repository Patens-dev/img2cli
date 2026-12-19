"""Low-level Win32 keyboard hook (WH_KEYBOARD_LL) for intercepting Ctrl+V in CLIs."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import queue
import threading
from dataclasses import dataclass
from typing import Literal

from cli_image.clipboard_parser import (
    has_potential_image_format,
    has_text_or_image_format,
)
from cli_image.config import AppConfig
from cli_image.terminal_detector import ForegroundInfo, TerminalDetector

logger = logging.getLogger(__name__)

# Unique sentinel placed in dwExtraInfo for our own synthetic SendInput calls
MAGIC_EXTRA_INFO = 0x434C494D  # 'CLIM'

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_QUIT = 0x0012

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_V = 0x56

PasteMode = Literal["default", "single_line"]

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
_user32.SetWindowsHookExW.restype = wt.HHOOK
_user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, WPARAM, LPARAM]
_user32.CallNextHookEx.restype = LRESULT
_user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
_user32.UnhookWindowsHookEx.restype = wt.BOOL
_user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
_user32.GetMessageW.restype = wt.BOOL
_user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, WPARAM, LPARAM]
_user32.PostThreadMessageW.restype = wt.BOOL
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_kernel32.GetCurrentThreadId.restype = wt.DWORD


@dataclass(frozen=True)
class PasteTriggerEvent:
    target: ForegroundInfo
    mode: PasteMode = "default"


def _is_key_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


class KeyboardHook:
    """Runs WH_KEYBOARD_LL on a dedicated thread and dispatches PasteTriggerEvents."""

    def __init__(
        self,
        config: AppConfig,
        detector: TerminalDetector,
        event_queue: queue.Queue[PasteTriggerEvent],
    ) -> None:
        self._config = config
        self._detector = detector
        self._event_queue = event_queue
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._hook_handle: int | None = None
        self._callback_ref = None
        self._ready = threading.Event()
        self._stop_requested = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_requested.clear()
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="cli-image-hook", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def stop(self) -> None:
        self._stop_requested.set()
        if self._thread_id is not None:
            _user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _on_key(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
            try:
                if self._config.enabled:
                    kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if (
                        kb.vkCode == VK_V
                        and kb.dwExtraInfo != MAGIC_EXTRA_INFO
                        and _is_key_down(VK_CONTROL)
                        and not _is_key_down(VK_MENU)
                        and not _is_key_down(VK_LWIN)
                        and not _is_key_down(VK_RWIN)
                    ):
                        fg = self._detector.get_foreground_info()
                        if fg and fg.category in ("standalone", "ide"):
                            if _is_key_down(VK_SHIFT):
                                if (
                                    self._config.single_line_paste_enabled
                                    and has_text_or_image_format()
                                ):
                                    self._event_queue.put_nowait(
                                        PasteTriggerEvent(target=fg, mode="single_line")
                                    )
                                    return 1  # Consume Ctrl+Shift+V; worker flattens & pastes
                            elif has_potential_image_format():
                                self._event_queue.put_nowait(
                                    PasteTriggerEvent(target=fg, mode="default")
                                )
                                return 1  # Consume Ctrl+V; worker handles paste or re-injects
            except Exception as exc:
                logger.debug("Hook callback error: %s", exc)
        return int(_user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param))

    def _run_loop(self) -> None:
        self._thread_id = int(_kernel32.GetCurrentThreadId())
        self._callback_ref = HOOKPROC(self._on_key)
        self._hook_handle = _user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._callback_ref, None, 0
        )
        if not self._hook_handle:
            logger.error("Failed to install WH_KEYBOARD_LL hook")
            self._ready.set()
            return

        logger.info("Installed WH_KEYBOARD_LL keyboard hook")
        self._ready.set()

        msg = wt.MSG()
        try:
            while not self._stop_requested.is_set():
                res = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
        finally:
            if self._hook_handle:
                _user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = None
                logger.info("Uninstalled WH_KEYBOARD_LL keyboard hook")
