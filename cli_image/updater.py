"""Background PyPI auto-updater for img2cli on Windows."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

import httpx

from cli_image import __version__

logger = logging.getLogger(__name__)

PACKAGE_NAME = "img2cli"
PYPI_JSON_URL = f"https://pypi.org/pypi/{PACKAGE_NAME}/json"

_STABLE_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)$")
_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def parse_stable_version(version_str: str) -> tuple[int, ...] | None:
    """Parse a stable dotted numeric version like '0.2.1' into an int tuple."""
    match = _STABLE_VERSION_RE.match(version_str.strip())
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if `latest` is a stable release strictly newer than `current`."""
    latest_parts = parse_stable_version(latest)
    if latest_parts is None:
        return False
    # Allow current to be e.g. '0.2.0' or '0.2.0.dev1' (compare base numeric prefix)
    base_current = re.match(r"^(\d+(?:\.\d+)*)", current.strip())
    if not base_current:
        return False
    current_parts = tuple(int(part) for part in base_current.group(1).split("."))
    max_len = max(len(latest_parts), len(current_parts))
    latest_padded = latest_parts + (0,) * (max_len - len(latest_parts))
    current_padded = current_parts + (0,) * (max_len - len(current_parts))
    return latest_padded > current_padded


def is_editable_install() -> bool:
    """Return True if running from a local git checkout or editable install."""
    repo_root = Path(__file__).resolve().parent.parent
    if (repo_root / ".git").exists():
        return True
    try:
        dist = importlib.metadata.distribution(PACKAGE_NAME)
        direct_url_text = dist.read_text("direct_url.json")
        if direct_url_text:
            data = json.loads(direct_url_text)
            if data.get("dir_info", {}).get("editable"):
                return True
            if str(data.get("url", "")).startswith("file://"):
                return True
    except Exception:
        pass
    return False


def fetch_latest_pypi_version(
    *,
    timeout_sec: float = 4.0,
    http_client: httpx.Client | None = None,
) -> str | None:
    """Fetch the latest published version of img2cli from PyPI, or None on error."""
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout_sec, follow_redirects=True)
    try:
        resp = client.get(PYPI_JSON_URL)
        resp.raise_for_status()
        data = resp.json()
        version = data.get("info", {}).get("version")
        return str(version).strip() if version else None
    except Exception as exc:
        logger.debug("PyPI version check failed: %s", exc)
        return None
    finally:
        if owns_client:
            client.close()


def _console_python(executable: Path) -> Path:
    if executable.name.lower() == "pythonw.exe":
        sibling = executable.with_name("python.exe")
        if sibling.exists():
            return sibling
    return executable


def build_upgrade_command(executable: Path | None = None) -> list[str]:
    """Build the appropriate upgrade command for pip, uv tool, or pipx."""
    exe = executable or Path(sys.executable)
    exe_lower = str(exe).replace("/", "\\").lower()

    if "\\uv\\tools\\img2cli\\" in exe_lower:
        uv_bin = shutil.which("uv")
        if uv_bin:
            return [uv_bin, "tool", "upgrade", PACKAGE_NAME]

    if "\\pipx\\venvs\\img2cli\\" in exe_lower:
        pipx_bin = shutil.which("pipx")
        if pipx_bin:
            return [pipx_bin, "upgrade", PACKAGE_NAME]

    py = _console_python(exe)
    return [str(py), "-m", "pip", "install", "--upgrade", "--quiet", PACKAGE_NAME]


def build_relaunch_command(executable: Path | None = None) -> list[str]:
    """Build the command to silently relaunch img2cli after upgrading."""
    exe = executable or Path(sys.executable)
    gui_launcher = exe.parent / "img2cli.exe"
    if gui_launcher.exists():
        return [str(gui_launcher)]
    pythonw = exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else exe
    return [str(launcher), "-m", "cli_image.app"]


def _build_detached_script(
    parent_pid: int,
    upgrade_cmd: list[str],
    relaunch_cmd: list[str],
) -> str:
    return (
        "import ctypes, subprocess, time\n"
        f"pid = {parent_pid}\n"
        f"upgrade_cmd = {upgrade_cmd!r}\n"
        f"relaunch_cmd = {relaunch_cmd!r}\n"
        "SYNCHRONIZE = 0x00100000\n"
        "h = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)\n"
        "if h:\n"
        "    ctypes.windll.kernel32.WaitForSingleObject(h, 15000)\n"
        "    ctypes.windll.kernel32.CloseHandle(h)\n"
        "else:\n"
        "    time.sleep(0.5)\n"
        "time.sleep(0.25)\n"
        "try:\n"
        "    subprocess.run(upgrade_cmd, creationflags=0x08000000, timeout=180)\n"
        "except Exception:\n"
        "    pass\n"
        "subprocess.Popen(relaunch_cmd, creationflags=0x08000208, close_fds=True)\n"
    )


def spawn_detached_updater(
    *,
    parent_pid: int | None = None,
    executable: Path | None = None,
) -> bool:
    """Spawn a detached helper that waits for this process to exit, upgrades, and relaunches."""
    exe = executable or Path(sys.executable)
    py = _console_python(exe)
    pid = parent_pid if parent_pid is not None else os.getpid()
    upgrade_cmd = build_upgrade_command(exe)
    relaunch_cmd = build_relaunch_command(exe)
    script = _build_detached_script(pid, upgrade_cmd, relaunch_cmd)

    flags = _CREATE_NO_WINDOW | _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(
            [str(py), "-c", script],
            creationflags=flags,
            close_fds=True,
        )
        return True
    except Exception as exc:
        logger.warning("Failed to spawn auto-updater: %s", exc)
        return False


def check_and_apply_update(
    *,
    on_before_restart: Callable[[], None],
    current_version: str = __version__,
    timeout_sec: float = 4.0,
) -> bool:
    """Check PyPI for a newer version; if found, spawn updater and invoke on_before_restart."""
    if is_editable_install():
        logger.debug("Skipping auto-update for editable/local dev install")
        return False

    latest = fetch_latest_pypi_version(timeout_sec=timeout_sec)
    if not latest or not is_newer_version(latest, current_version):
        logger.debug(
            "img2cli is up to date (current=%s, latest=%s)",
            current_version,
            latest,
        )
        return False

    logger.info(
        "New img2cli version available (%s -> %s); updating and restarting...",
        current_version,
        latest,
    )
    if spawn_detached_updater():
        on_before_restart()
        return True
    return False


def start_background_update_check(
    *,
    on_before_restart: Callable[[], None],
    delay_sec: float = 2.0,
) -> threading.Thread:
    """Run check_and_apply_update on a daemon thread shortly after startup."""

    def _runner() -> None:
        if delay_sec > 0:
            threading.Event().wait(delay_sec)
        check_and_apply_update(on_before_restart=on_before_restart)

    thread = threading.Thread(
        target=_runner, name="cli-image-updater", daemon=True
    )
    thread.start()
    return thread
