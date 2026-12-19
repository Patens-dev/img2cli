"""Tests for cli_image.updater PyPI version checking and upgrade command detection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import httpx

from cli_image import updater


def test_is_newer_version() -> None:
    assert updater.is_newer_version("0.2.1", "0.2.0") is True
    assert updater.is_newer_version("0.10.0", "0.2.9") is True
    assert updater.is_newer_version("1.0.0", "0.9.9") is True
    assert updater.is_newer_version("0.2.0", "0.2.0") is False
    assert updater.is_newer_version("0.1.9", "0.2.0") is False
    # Ignore pre-releases on PyPI
    assert updater.is_newer_version("0.3.0a1", "0.2.0") is False
    assert updater.is_newer_version("0.3.0rc1", "0.2.0") is False


def test_fetch_latest_pypi_version_success() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"info": {"version": "0.3.0"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert updater.fetch_latest_pypi_version(http_client=client) == "0.3.0"


def test_fetch_latest_pypi_version_handles_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert updater.fetch_latest_pypi_version(http_client=client) is None


def test_build_upgrade_command_detects_install_managers(
    tmp_path: Path, monkeypatch
) -> None:
    # Standard pip (pythonw -> sibling python.exe)
    py_dir = tmp_path / "Python313"
    py_dir.mkdir()
    py_exe = py_dir / "python.exe"
    pyw_exe = py_dir / "pythonw.exe"
    py_exe.write_text("", encoding="utf-8")
    pyw_exe.write_text("", encoding="utf-8")
    cmd = updater.build_upgrade_command(pyw_exe)
    assert cmd == [str(py_exe), "-m", "pip", "install", "--upgrade", "--quiet", "img2cli"]

    # uv tool
    uv_py = tmp_path / "uv" / "tools" / "img2cli" / "Scripts" / "python.exe"
    monkeypatch.setattr(updater.shutil, "which", lambda name: r"C:\bin\uv.exe" if name == "uv" else None)
    assert updater.build_upgrade_command(uv_py) == [r"C:\bin\uv.exe", "tool", "upgrade", "img2cli"]

    # pipx
    pipx_py = tmp_path / "pipx" / "venvs" / "img2cli" / "Scripts" / "python.exe"
    monkeypatch.setattr(updater.shutil, "which", lambda name: r"C:\bin\pipx.exe" if name == "pipx" else None)
    assert updater.build_upgrade_command(pipx_py) == [r"C:\bin\pipx.exe", "upgrade", "img2cli"]


def test_check_and_apply_update_skips_editable_install(monkeypatch) -> None:
    monkeypatch.setattr(updater, "is_editable_install", lambda: True)
    fetch_mock = MagicMock()
    monkeypatch.setattr(updater, "fetch_latest_pypi_version", fetch_mock)
    on_restart = MagicMock()

    assert updater.check_and_apply_update(on_before_restart=on_restart) is False
    fetch_mock.assert_not_called()
    on_restart.assert_not_called()


def test_check_and_apply_update_triggers_restart_on_newer_version(monkeypatch) -> None:
    monkeypatch.setattr(updater, "is_editable_install", lambda: False)
    monkeypatch.setattr(updater, "fetch_latest_pypi_version", lambda **_kw: "0.3.0")
    spawn_mock = MagicMock(return_value=True)
    monkeypatch.setattr(updater, "spawn_detached_updater", spawn_mock)
    on_restart = MagicMock()

    result = updater.check_and_apply_update(
        on_before_restart=on_restart, current_version="0.2.0"
    )
    assert result is True
    spawn_mock.assert_called_once()
    on_restart.assert_called_once()
