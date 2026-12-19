"""Safe Win32 SendInput paste injection with clipboard snapshot & restore."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import threading
import time

from cli_image.clipboard_parser import (
    ClipboardSnapshot,
    get_clipboard_sequence_number,
    restore_clipboard,
    set_clipboard_text,
    snapshot_clipboard,
)
from cli_image.config import AppConfig
from cli_image.hook import MAGIC_EXTRA_INFO
from cli_image.terminal_detector import ForegroundInfo

logger = logging.getLogger(__name__)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_EXTENDEDKEY = 0x0001

VK_SHIFT = 0x10
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_INSERT = 0x2D
VK_V = 0x56

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wt.DWORD),
        ("_u", _INPUT_UNION),
    ]


_user32 = ctypes.windll.user32
_user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wt.UINT
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short


def _is_key_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def _key_event(vk: int, *, key_up: bool = False, extended: bool = False) -> INPUT:
    flags = 0
    if key_up:
        flags |= KEYEVENTF_KEYUP
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(
            wVk=vk,
            wScan=0,
            dwFlags=flags,
            time=0,
            dwExtraInfo=MAGIC_EXTRA_INFO,
        ),
    )


def _send_inputs(events: list[INPUT]) -> None:
    arr = (INPUT * len(events))(*events)
    sent = _user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
    if sent != len(events):
        logger.warning("SendInput sent %d/%d events", sent, len(events))


def send_synthetic_paste(
    *,
    use_shift_insert: bool = False,
    preserve_shift: bool = False,
) -> None:
    """Inject a tagged paste keystroke that bypasses our WH_KEYBOARD_LL hook."""
    ctrl_was_down = _is_key_down(VK_CONTROL)
    lctrl_was_down = _is_key_down(VK_LCONTROL)
    rctrl_was_down = _is_key_down(VK_RCONTROL)
    shift_was_down = _is_key_down(VK_SHIFT)
    lshift_was_down = _is_key_down(VK_LSHIFT)
    rshift_was_down = _is_key_down(VK_RSHIFT)

    if use_shift_insert:
        events: list[INPUT] = []
        # Temporarily release held Ctrl so mintty sees Shift+Insert cleanly
        if lctrl_was_down:
            events.append(_key_event(VK_LCONTROL, key_up=True))
        if rctrl_was_down:
            events.append(_key_event(VK_RCONTROL, key_up=True))
        if not shift_was_down:
            events.append(_key_event(VK_SHIFT))
        events.extend(
            [
                _key_event(VK_INSERT, extended=True),
                _key_event(VK_INSERT, key_up=True, extended=True),
            ]
        )
        if not shift_was_down:
            events.append(_key_event(VK_SHIFT, key_up=True))
        _send_inputs(events)
        return

    # Standard Ctrl+V (or Ctrl+Shift+V pass-through when preserve_shift=True)
    events = []
    if preserve_shift:
        if not ctrl_was_down:
            events.append(_key_event(VK_CONTROL))
        if not shift_was_down:
            events.append(_key_event(VK_SHIFT))
        events.append(_key_event(VK_V))
        events.append(_key_event(VK_V, key_up=True))
        if not shift_was_down:
            events.append(_key_event(VK_SHIFT, key_up=True))
        if not ctrl_was_down:
            events.append(_key_event(VK_CONTROL, key_up=True))
        _send_inputs(events)
        return

    # Release held Shift (e.g. after Ctrl+Shift+V) so terminals see a clean Ctrl+V
    if lshift_was_down:
        events.append(_key_event(VK_LSHIFT, key_up=True))
    if rshift_was_down:
        events.append(_key_event(VK_RSHIFT, key_up=True))
    if not ctrl_was_down:
        events.append(_key_event(VK_CONTROL))
    events.append(_key_event(VK_V))
    events.append(_key_event(VK_V, key_up=True))
    if not ctrl_was_down:
        events.append(_key_event(VK_CONTROL, key_up=True))
    _send_inputs(events)


def inject_text_into_terminal(
    text: str,
    target: ForegroundInfo,
    config: AppConfig,
) -> bool:
    """Temporarily place text on clipboard, paste into target CLI, and optionally restore."""
    snapshot: ClipboardSnapshot | None = None
    if config.restore_clipboard:
        snapshot = snapshot_clipboard()

    if not set_clipboard_text(text):
        return False

    seq_after_set = get_clipboard_sequence_number()
    # Brief pause so clipboard owners settle before terminal reads CF_UNICODETEXT
    time.sleep(0.015)

    send_synthetic_paste(use_shift_insert=target.is_git_bash)

    if snapshot and snapshot.formats:
        delay_sec = max(0.08, config.restore_delay_ms / 1000.0)

        def _delayed_restore() -> None:
            time.sleep(delay_sec)
            # Only restore if the user hasn't copied something new in the meantime
            if get_clipboard_sequence_number() == seq_after_set:
                restore_clipboard(snapshot)

        threading.Thread(
            target=_delayed_restore, name="cli-image-restore", daemon=True
        ).start()

    return True
