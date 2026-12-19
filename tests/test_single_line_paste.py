"""Tests for Ctrl+Shift+V single-line paste flow and synthetic keystroke handling."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image

from cli_image import app as app_mod
from cli_image import paster
from cli_image.clipboard_parser import RawClipboardContent
from cli_image.config import AppConfig
from cli_image.hook import PasteTriggerEvent
from cli_image.terminal_detector import ForegroundInfo, WindowRect


def _make_target(
    process_name: str = "WindowsTerminal.exe",
    category: str = "standalone",
) -> ForegroundInfo:
    return ForegroundInfo(
        hwnd=1234,
        process_name=process_name,
        rect=WindowRect(0, 0, 1000, 700),
        category=category,  # type: ignore[arg-type]
    )


def test_single_line_mode_flattens_plain_multiline_text(
    tmp_path: Path, monkeypatch
) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path), single_line_separator=" ")
    instance = app_mod.CliImageApp(cfg, no_tray=True)
    target = _make_target()

    monkeypatch.setattr(
        app_mod,
        "read_windows_clipboard",
        lambda: RawClipboardContent(text="line one\r\n  line two \n\nline three"),
    )
    injected: list[tuple[str, ForegroundInfo]] = []
    monkeypatch.setattr(
        app_mod,
        "inject_text_into_terminal",
        lambda text, tgt, _cfg: injected.append((text, tgt)) or True,
    )
    passthrough = MagicMock()
    monkeypatch.setattr(app_mod, "send_synthetic_paste", passthrough)

    instance._handle_paste_event(PasteTriggerEvent(target=target, mode="single_line"))

    assert injected == [("line one line two line three", target)]
    passthrough.assert_not_called()


def test_single_line_mode_flattens_mixed_text_and_image_and_shows_preview(
    tmp_path: Path, monkeypatch
) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    instance = app_mod.CliImageApp(cfg, no_tray=True)
    target = _make_target()
    img = Image.new("RGB", (32, 32), (10, 20, 30))

    monkeypatch.setattr(
        app_mod,
        "read_windows_clipboard",
        lambda: RawClipboardContent(text="Line A\nLine B", pil_image=img),
    )
    injected: list[str] = []
    monkeypatch.setattr(
        app_mod,
        "inject_text_into_terminal",
        lambda text, _tgt, _cfg: injected.append(text) or True,
    )
    preview_mock = MagicMock()
    monkeypatch.setattr(instance.overlay, "show_preview", preview_mock)

    instance._handle_paste_event(PasteTriggerEvent(target=target, mode="single_line"))

    assert len(injected) == 1
    assert "\n" not in injected[0]
    assert injected[0].startswith("Line A Line B ")
    preview_mock.assert_called_once()


def test_single_line_mode_in_ide_editor_preserves_shift_on_passthrough(
    tmp_path: Path, monkeypatch
) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    instance = app_mod.CliImageApp(cfg, no_tray=True)
    target = _make_target(process_name="Code.exe", category="ide")

    monkeypatch.setattr(instance.detector, "is_ide_terminal_focused", lambda: False)
    passthrough = MagicMock()
    monkeypatch.setattr(app_mod, "send_synthetic_paste", passthrough)

    instance._handle_paste_event(PasteTriggerEvent(target=target, mode="single_line"))

    passthrough.assert_called_once_with(use_shift_insert=False, preserve_shift=True)


def test_send_synthetic_paste_releases_held_shift_for_ctrl_v(monkeypatch) -> None:
    held = {paster.VK_CONTROL, paster.VK_LCONTROL, paster.VK_SHIFT, paster.VK_LSHIFT}
    monkeypatch.setattr(paster, "_is_key_down", lambda vk: vk in held)
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(
        paster,
        "_send_inputs",
        lambda events: sent.extend((e.ki.wVk, e.ki.dwFlags) for e in events),
    )

    paster.send_synthetic_paste(use_shift_insert=False, preserve_shift=False)

    assert sent == [
        (paster.VK_LSHIFT, paster.KEYEVENTF_KEYUP),
        (paster.VK_V, 0),
        (paster.VK_V, paster.KEYEVENTF_KEYUP),
    ]


def test_send_synthetic_paste_preserves_shift_when_requested(monkeypatch) -> None:
    held = {paster.VK_CONTROL, paster.VK_SHIFT}
    monkeypatch.setattr(paster, "_is_key_down", lambda vk: vk in held)
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(
        paster,
        "_send_inputs",
        lambda events: sent.extend((e.ki.wVk, e.ki.dwFlags) for e in events),
    )

    paster.send_synthetic_paste(use_shift_insert=False, preserve_shift=True)

    assert sent == [
        (paster.VK_V, 0),
        (paster.VK_V, paster.KEYEVENTF_KEYUP),
    ]


def test_tray_recent_items_valid_pystray_callbacks(tmp_path: Path) -> None:
    from cli_image.storage import ImageStore
    from cli_image.tray import TrayController

    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    store.save_pil_image(Image.new("RGB", (16, 16), (0, 128, 255)))
    tray = TrayController(cfg, store, on_quit=lambda: None)

    items = list(tray._build_recent_items())
    assert len(items) == 1
    assert items[0].text.endswith(".png")
