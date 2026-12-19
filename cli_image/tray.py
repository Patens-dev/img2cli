"""Windows system tray icon and menu controller for cli-image."""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable

import pystray
from PIL import Image, ImageDraw

from cli_image.clipboard_parser import set_clipboard_text
from cli_image.config import AppConfig, default_config_path
from cli_image.storage import ImageStore

logger = logging.getLogger(__name__)


def _startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return (
        base
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "cli-image.lnk"
    )


def is_startup_enabled() -> bool:
    return _startup_shortcut_path().exists()


def set_startup_enabled(enable: bool) -> bool:
    shortcut = _startup_shortcut_path()
    if not enable:
        try:
            if shortcut.exists():
                shortcut.unlink()
            return True
        except OSError as exc:
            logger.warning("Failed to remove startup shortcut: %s", exc)
            return False

    try:
        import win32com.client

        python_exe = Path(sys.executable)
        scripts_dir = python_exe.parent
        gui_launcher = scripts_dir / "img2cli.exe"
        pythonw = python_exe.with_name("pythonw.exe")

        shell = win32com.client.Dispatch("WScript.Shell")
        lnk = shell.CreateShortCut(str(shortcut))
        if gui_launcher.exists():
            lnk.Targetpath = str(gui_launcher)
            lnk.Arguments = ""
            lnk.WorkingDirectory = str(Path.home())
        else:
            lnk.Targetpath = str(pythonw if pythonw.exists() else python_exe)
            lnk.Arguments = "-m cli_image.app"
            lnk.WorkingDirectory = str(Path.home())
        lnk.Description = "img2cli: Paste clipboard images as paths into Windows CLIs"
        lnk.save()
        return True
    except Exception as exc:
        logger.warning("Failed to create startup shortcut: %s", exc)
        return False


def create_tray_icon_image(*, enabled: bool = True) -> Image.Image:
    """Draw a crisp 64x64 terminal + image icon."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    bg = (30, 30, 46, 255) if enabled else (70, 72, 86, 255)
    border = (137, 180, 250, 255) if enabled else (140, 142, 156, 255)
    accent = (166, 227, 161, 255) if enabled else (180, 182, 194, 255)

    draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill=bg, outline=border, width=3)
    # Prompt chevron '>'
    draw.line([(16, 20), (26, 28), (16, 36)], fill=border, width=4, joint="curve")
    # Small image frame + mountain on bottom right
    draw.rectangle((32, 26, 52, 46), outline=accent, width=2)
    draw.polygon([(34, 44), (40, 35), (45, 41), (48, 37), (50, 44)], fill=accent)
    draw.ellipse((44, 29, 48, 33), fill=border)
    return img


class TrayController:
    """Manages the pystray background icon and context menu."""

    def __init__(
        self,
        config: AppConfig,
        store: ImageStore,
        on_quit: Callable[[], None],
    ) -> None:
        self._config = config
        self._store = store
        self._on_quit = on_quit
        self._icon: pystray.Icon | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem(
                "Enabled",
                self._toggle_enabled,
                checked=lambda _item: self._config.enabled,
            ),
            pystray.MenuItem(
                "Show Preview Overlay",
                self._toggle_preview,
                checked=lambda _item: self._config.preview_enabled,
            ),
            pystray.MenuItem(
                "Single-Line Paste (Ctrl+Shift+V)",
                self._toggle_single_line_paste,
                checked=lambda _item: self._config.single_line_paste_enabled,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Recent Captures",
                pystray.Menu(self._build_recent_items),
            ),
            pystray.MenuItem("Open Captures Folder", self._open_captures_folder),
            pystray.MenuItem("Open Config File", self._open_config_file),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Start with Windows",
                self._toggle_startup,
                checked=lambda _item: is_startup_enabled(),
            ),
            pystray.MenuItem(
                "Auto-Update on Startup",
                self._toggle_auto_update,
                checked=lambda _item: self._config.auto_update,
            ),
            pystray.MenuItem("Quit", self._quit),
        )

        self._icon = pystray.Icon(
            name="cli-image",
            icon=create_tray_icon_image(enabled=self._config.enabled),
            title="img2cli (Ctrl+V images, Ctrl+Shift+V single-line)",
            menu=menu,
        )
        self._thread = threading.Thread(
            target=self._icon.run, name="cli-image-tray", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass

    def _toggle_enabled(self, icon: pystray.Icon, _item) -> None:
        self._config.enabled = not self._config.enabled
        self._config.save()
        icon.icon = create_tray_icon_image(enabled=self._config.enabled)
        icon.update_menu()

    def _toggle_preview(self, icon: pystray.Icon, _item) -> None:
        self._config.preview_enabled = not self._config.preview_enabled
        self._config.save()
        icon.update_menu()

    def _toggle_single_line_paste(self, icon: pystray.Icon, _item) -> None:
        self._config.single_line_paste_enabled = (
            not self._config.single_line_paste_enabled
        )
        self._config.save()
        icon.update_menu()

    def _toggle_startup(self, icon: pystray.Icon, _item) -> None:
        set_startup_enabled(not is_startup_enabled())
        icon.update_menu()

    def _toggle_auto_update(self, icon: pystray.Icon, _item) -> None:
        self._config.auto_update = not self._config.auto_update
        self._config.save()
        icon.update_menu()

    def _open_captures_folder(self, _icon, _item) -> None:
        folder = self._store.ensure_dir()
        os.startfile(str(folder))

    def _open_config_file(self, _icon, _item) -> None:
        cfg_path = default_config_path()
        if not cfg_path.exists():
            self._config.save(cfg_path)
        os.startfile(str(cfg_path))

    def _make_copy_recent_action(self, path: Path) -> Callable:
        def _copy(_icon, _item) -> None:
            set_clipboard_text(self._config.format_image_marker(path))

        return _copy

    def _build_recent_items(self):
        recent = self._store.list_recent(limit=5)
        if not recent:
            yield pystray.MenuItem("(No captures yet)", lambda _i, _m: None, enabled=False)
            return
        for path in recent:
            yield pystray.MenuItem(
                path.name,
                self._make_copy_recent_action(path),
            )

    def _quit(self, _icon, _item) -> None:
        self._on_quit()
