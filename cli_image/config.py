"""Configuration management for cli-image."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_TERMINAL_PROCESSES: list[str] = [
    "WindowsTerminal.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "mintty.exe",
    "conhost.exe",
    "alacritty.exe",
    "wezterm-gui.exe",
    "Hyper.exe",
    "Tabby.exe",
    "ConEmu64.exe",
    "ConEmu.exe",
]

DEFAULT_IDE_PROCESSES: list[str] = [
    "pycharm64.exe",
    "idea64.exe",
    "Code.exe",
    "Cursor.exe",
    "windsurf.exe",
    "webstorm64.exe",
    "clion64.exe",
    "goland64.exe",
    "rider64.exe",
]


def default_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "cli-image" / "config.json"


def default_storage_dir() -> Path:
    localappdata = os.environ.get("LOCALAPPDATA")
    base = Path(localappdata) if localappdata else Path.home() / "AppData" / "Local"
    return base / "cli-image" / "captures"


@dataclass
class AppConfig:
    enabled: bool = True
    storage_dir: str = field(default_factory=lambda: str(default_storage_dir()))
    retention_days: int = 7
    format_template: str = '"{path}"'
    forward_slashes_in_git_bash: bool = True
    restore_clipboard: bool = True
    restore_delay_ms: int = 180
    preview_enabled: bool = True
    preview_duration_ms: int = 3500
    preview_max_size: list[int] = field(default_factory=lambda: [320, 220])
    download_remote_images: bool = True
    remote_timeout_sec: float = 4.0
    single_line_paste_enabled: bool = True
    single_line_separator: str = " "
    auto_update: bool = True
    terminal_processes: list[str] = field(
        default_factory=lambda: list(DEFAULT_TERMINAL_PROCESSES)
    )
    ide_processes: list[str] = field(
        default_factory=lambda: list(DEFAULT_IDE_PROCESSES)
    )
    allow_opaque_ide_windows: bool = True

    @property
    def storage_path(self) -> Path:
        return Path(os.path.expandvars(self.storage_dir)).expanduser()

    def format_image_marker(
        self, image_path: str | Path, *, use_forward_slashes: bool = False
    ) -> str:
        path_str = str(image_path)
        if use_forward_slashes:
            path_str = path_str.replace("\\", "/")
        return self.format_template.format(path=path_str)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        defaults = cls()
        valid_fields = asdict(defaults).keys()
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)

    def save(self, path: Path | None = None) -> Path:
        target = path or default_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or default_config_path()
        if not target.exists():
            cfg = cls()
            cfg.save(target)
            return cfg
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return cls.from_dict(raw)
        except (OSError, json.JSONDecodeError):
            pass
        return cls()
