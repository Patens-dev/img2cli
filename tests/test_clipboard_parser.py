"""Tests for clipboard parsing, mixed CF_HTML text+image, CF_HDROP, and storage."""

from __future__ import annotations

import base64
import io
import os
import time
from pathlib import Path

import httpx
from PIL import Image

from cli_image.clipboard_parser import (
    RawClipboardContent,
    flatten_multiline_text,
    parse_cf_html_header,
    parse_clipboard_content,
)
from cli_image.config import AppConfig
from cli_image.storage import ImageStore


def _make_png_bytes(width: int = 32, height: int = 24, color=(60, 120, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wrap_cf_html(fragment: str, source_url: str = "https://www.reddit.com/r/python/123") -> bytes:
    header = (
        "Version:0.9\r\n"
        "StartHTML:00000000\r\n"
        "EndHTML:00000000\r\n"
        "StartFragment:00000000\r\n"
        "EndFragment:00000000\r\n"
        f"SourceURL:{source_url}\r\n"
    )
    body = f"<html><body><!--StartFragment-->{fragment}<!--EndFragment--></body></html>"
    return (header + body).encode("utf-8")


def test_plain_text_returns_none(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    raw = RawClipboardContent(text="hello world")
    assert parse_clipboard_content(raw, store, cfg) is None


def test_raw_image_only(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    png = _make_png_bytes(64, 48)
    payload = parse_clipboard_content(RawClipboardContent(png_bytes=png), store, cfg)
    assert payload is not None
    assert len(payload.images) == 1
    saved = payload.images[0]
    assert saved.path.exists()
    assert (saved.width, saved.height) == (64, 48)
    assert payload.text == f'"{saved.path}"'


def test_raw_image_with_text_concatenates(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    img = Image.new("RGB", (40, 40), (200, 50, 50))
    payload = parse_clipboard_content(
        RawClipboardContent(text="Check this error:", pil_image=img),
        store,
        cfg,
    )
    assert payload is not None
    assert len(payload.images) == 1
    assert payload.text.startswith('Check this error:\n"')
    assert payload.images[0].path.exists()


def test_cf_html_mixed_reddit_text_and_remote_image(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    remote_png = _make_png_bytes(80, 60, (10, 200, 100))
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, content=remote_png, headers={"content-type": "image/png"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fragment = (
        "<p>Look at this meme from Reddit:</p>"
        '<img src="https://i.redd.it/example123.png" width="400" height="300" />'
        '<img src="https://pixel.reddit.com/track.gif" width="1" height="1" />'
        "<p>Pretty funny right?</p>"
    )
    raw = RawClipboardContent(
        text="Look at this meme from Reddit:\nPretty funny right?",
        html_raw=_wrap_cf_html(fragment, source_url="https://www.reddit.com/r/memes/abc"),
    )

    payload = parse_clipboard_content(raw, store, cfg, http_client=client)
    client.close()

    assert payload is not None
    assert len(payload.images) == 1
    assert seen_headers.get("referer") == "https://www.reddit.com/r/memes/abc"
    lines = payload.text.splitlines()
    assert lines[0] == "Look at this meme from Reddit:"
    assert lines[1].startswith('"') and lines[1].endswith('"')
    assert lines[2] == "Pretty funny right?"


def test_cf_html_data_uri_image(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    b64 = base64.b64encode(_make_png_bytes(20, 20)).decode("ascii")
    fragment = f'<div>Before <img src="data:image/png;base64,{b64}"> After</div>'
    payload = parse_clipboard_content(
        RawClipboardContent(html_raw=_wrap_cf_html(fragment)),
        store,
        cfg,
    )
    assert payload is not None
    assert len(payload.images) == 1
    assert "Before" in payload.text
    assert "After" in payload.text
    assert f'"{payload.images[0].path}"' in payload.text


def test_cf_html_without_images_returns_none(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path)
    fragment = "<p>Just <b>formatted</b> text without any images</p>"
    payload = parse_clipboard_content(
        RawClipboardContent(text="Just formatted text", html_raw=_wrap_cf_html(fragment)),
        store,
        cfg,
    )
    assert payload is None


def test_cf_hdrop_image_and_non_image_files(tmp_path: Path) -> None:
    cfg = AppConfig(storage_dir=str(tmp_path))
    store = ImageStore(tmp_path / "captures")
    img_file = tmp_path / "screenshot.png"
    img_file.write_bytes(_make_png_bytes(50, 50))
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("hello", encoding="utf-8")

    payload = parse_clipboard_content(
        RawClipboardContent(file_paths=[img_file, txt_file]),
        store,
        cfg,
        use_forward_slashes=True,
    )
    assert payload is not None
    assert len(payload.images) == 1
    assert payload.images[0].path == img_file
    assert payload.images[0].was_existing is True
    expected_img = str(img_file).replace("\\", "/")
    expected_txt = str(txt_file).replace("\\", "/")
    assert payload.text == f'"{expected_img}" {expected_txt}'


def test_deduplication_and_retention_cleanup(tmp_path: Path) -> None:
    store = ImageStore(tmp_path, retention_days=7)
    png = _make_png_bytes(30, 30)
    first = store.save_bytes(png)
    second = store.save_bytes(png)
    assert first.path == second.path
    assert second.was_existing is True

    old_file = tmp_path / "clip_20200101_000000_000_deadbeef.png"
    old_file.write_bytes(png)
    old_time = time.time() - (10 * 86400)
    os.utime(old_file, (old_time, old_time))

    removed = store.cleanup_old_captures()
    assert removed == 1
    assert not old_file.exists()
    assert first.path.exists()


def test_parse_cf_html_header() -> None:
    raw = _wrap_cf_html("<p>Hi</p>", source_url="https://instagram.com/p/xyz")
    url, frag = parse_cf_html_header(raw)
    assert url == "https://instagram.com/p/xyz"
    assert frag == "<p>Hi</p>"


def test_flatten_multiline_text_normalizes_and_trims() -> None:
    src = "  first line  \r\n\r\n\tsecond line\n   \nthird line\rfourth line  "
    assert flatten_multiline_text(src) == "first line second line third line fourth line"


def test_flatten_multiline_text_custom_separator() -> None:
    src = "echo one\necho two\n\necho three"
    assert flatten_multiline_text(src, separator=" && ") == "echo one && echo two && echo three"


def test_flatten_multiline_text_single_line_and_whitespace() -> None:
    assert flatten_multiline_text("already single line") == "already single line"
    assert flatten_multiline_text("   \r\n\t \n  ") == ""
