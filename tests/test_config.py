"""Tests for cli_image.config."""

from __future__ import annotations

from pathlib import Path

from cli_image.config import AppConfig


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = AppConfig(
        storage_dir=str(tmp_path / "captures"),
        format_template="[img: {path}]",
        retention_days=14,
        preview_duration_ms=2500,
        single_line_paste_enabled=False,
        single_line_separator=" | ",
    )
    cfg.save(cfg_file)
    loaded = AppConfig.load(cfg_file)
    assert loaded.format_template == "[img: {path}]"
    assert loaded.retention_days == 14
    assert loaded.preview_duration_ms == 2500
    assert loaded.single_line_paste_enabled is False
    assert loaded.single_line_separator == " | "
    assert loaded.storage_path == tmp_path / "captures"


def test_config_ignores_unknown_keys(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text('{"enabled": false, "unknown_future_key": 123}', encoding="utf-8")
    loaded = AppConfig.load(cfg_file)
    assert loaded.enabled is False
    assert loaded.format_template == '"{path}"'


def test_format_image_marker_slashes() -> None:
    cfg = AppConfig()
    win_path = r"C:\Users\Test\captures\clip_01.png"
    assert cfg.format_image_marker(win_path) == r'"C:\Users\Test\captures\clip_01.png"'
    assert (
        cfg.format_image_marker(win_path, use_forward_slashes=True)
        == '"C:/Users/Test/captures/clip_01.png"'
    )
