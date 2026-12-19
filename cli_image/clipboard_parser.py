"""Windows clipboard reader, snapshot/restore, and mixed text+image parser."""

from __future__ import annotations

import base64
import ctypes
import io
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag
from PIL import Image, ImageGrab

from cli_image.config import AppConfig
from cli_image.storage import IMAGE_EXTENSIONS, ImageStore, SavedImage

logger = logging.getLogger(__name__)

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "pre",
        "section",
        "article",
        "header",
        "footer",
        "figure",
        "figcaption",
    }
)

_DATA_URI_RE = re.compile(
    r"^data:image/(?P<subtype>[a-zA-Z0-9.+-]+)(?:;[^,]*)?;base64,(?P<b64>.+)$",
    re.DOTALL | re.IGNORECASE,
)


@dataclass
class RawClipboardContent:
    """Normalized snapshot of relevant Windows clipboard formats."""

    text: str | None = None
    html_raw: bytes | None = None
    png_bytes: bytes | None = None
    pil_image: Image.Image | None = None
    file_paths: list[Path] = field(default_factory=list)


@dataclass
class PastePayload:
    """Result ready to be pasted into a CLI and previewed in the overlay."""

    text: str
    images: list[SavedImage] = field(default_factory=list)


@dataclass
class ClipboardSnapshot:
    """Raw format->bytes snapshot for restoring the Windows clipboard after paste."""

    formats: dict[int, Any] = field(default_factory=dict)


def _get_win32_clipboard_formats() -> tuple[int, int]:
    """Return registered Windows clipboard format IDs for (CF_HTML, PNG)."""
    import win32clipboard

    cf_html = win32clipboard.RegisterClipboardFormat("HTML Format")
    cf_png = win32clipboard.RegisterClipboardFormat("PNG")
    return cf_html, cf_png


def has_potential_image_format() -> bool:
    """Ultra-fast Win32 check safe to call inside the WH_KEYBOARD_LL hook."""
    user32 = ctypes.windll.user32
    # Standard formats: CF_BITMAP=2, CF_DIB=8, CF_HDROP=15, CF_DIBV5=17
    for fmt in (2, 8, 15, 17):
        if user32.IsClipboardFormatAvailable(fmt):
            return True
    # Registered formats: PNG and HTML Format
    cf_png = user32.RegisterClipboardFormatW("PNG")
    if cf_png and user32.IsClipboardFormatAvailable(cf_png):
        return True
    cf_html = user32.RegisterClipboardFormatW("HTML Format")
    if cf_html and user32.IsClipboardFormatAvailable(cf_html):
        return True
    return False


def has_text_or_image_format() -> bool:
    """Ultra-fast Win32 check for text or image clipboard data (safe inside WH_KEYBOARD_LL)."""
    user32 = ctypes.windll.user32
    # CF_TEXT=1, CF_UNICODETEXT=13
    for fmt in (13, 1):
        if user32.IsClipboardFormatAvailable(fmt):
            return True
    return has_potential_image_format()


def flatten_multiline_text(text: str, separator: str = " ") -> str:
    """Collapse multiline text into a single line by trimming lines and dropping blank ones."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in normalized.split("\n")]
    return separator.join(line for line in lines if line)


def _open_clipboard_with_retry(retries: int = 8, delay_sec: float = 0.015) -> bool:
    import win32clipboard

    for _ in range(retries):
        try:
            win32clipboard.OpenClipboard()
            return True
        except Exception:
            time.sleep(delay_sec)
    return False


def get_clipboard_sequence_number() -> int:
    return int(ctypes.windll.user32.GetClipboardSequenceNumber())


def read_windows_clipboard() -> RawClipboardContent:
    """Read text, CF_HTML, PNG/DIB image, and CF_HDROP from the Windows clipboard."""
    import win32clipboard
    import win32con

    content = RawClipboardContent()
    cf_html, cf_png = _get_win32_clipboard_formats()

    if not _open_clipboard_with_retry():
        logger.warning("Could not open Windows clipboard after retries")
        return content

    has_dib = False
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            try:
                val = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                if isinstance(val, str) and val:
                    content.text = val
            except Exception:
                pass

        if win32clipboard.IsClipboardFormatAvailable(cf_html):
            try:
                raw = win32clipboard.GetClipboardData(cf_html)
                if isinstance(raw, (bytes, bytearray)):
                    content.html_raw = bytes(raw)
                elif isinstance(raw, str):
                    content.html_raw = raw.encode("utf-8", errors="replace")
            except Exception:
                pass

        if win32clipboard.IsClipboardFormatAvailable(cf_png):
            try:
                raw_png = win32clipboard.GetClipboardData(cf_png)
                if isinstance(raw_png, (bytes, bytearray)):
                    content.png_bytes = bytes(raw_png)
            except Exception:
                pass

        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
            try:
                paths = win32clipboard.GetClipboardData(win32con.CF_HDROP)
                if paths:
                    content.file_paths = [Path(p) for p in paths]
            except Exception:
                pass

        has_dib = bool(
            win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB)
            or win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIBV5)
            or win32clipboard.IsClipboardFormatAvailable(win32con.CF_BITMAP)
        )
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass

    # If no raw PNG bytes were found but DIB/BITMAP is present, use Pillow ImageGrab
    if content.png_bytes is None and has_dib and not content.file_paths:
        try:
            grabbed = ImageGrab.grabclipboard()
            if isinstance(grabbed, Image.Image):
                content.pil_image = grabbed
        except Exception as exc:
            logger.debug("ImageGrab.grabclipboard failed: %s", exc)

    return content


def snapshot_clipboard() -> ClipboardSnapshot:
    """Capture current clipboard formats so we can restore them after pasting."""
    import win32clipboard
    import win32con

    snap = ClipboardSnapshot()
    cf_html, cf_png = _get_win32_clipboard_formats()
    target_formats = (
        win32con.CF_UNICODETEXT,
        win32con.CF_DIB,
        cf_png,
        cf_html,
    )

    if not _open_clipboard_with_retry():
        return snap

    try:
        for fmt in target_formats:
            if win32clipboard.IsClipboardFormatAvailable(fmt):
                try:
                    data = win32clipboard.GetClipboardData(fmt)
                    if isinstance(data, (bytes, bytearray)):
                        snap.formats[fmt] = bytes(data)
                    elif isinstance(data, str):
                        snap.formats[fmt] = data
                except Exception:
                    continue
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass

    return snap


def set_clipboard_text(text: str) -> bool:
    import win32clipboard
    import win32con

    if not _open_clipboard_with_retry():
        return False
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        return True
    except Exception as exc:
        logger.warning("Failed to set clipboard text: %s", exc)
        return False
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass


def restore_clipboard(snapshot: ClipboardSnapshot) -> bool:
    import win32clipboard

    if not snapshot.formats:
        return False
    if not _open_clipboard_with_retry():
        return False
    try:
        win32clipboard.EmptyClipboard()
        for fmt, data in snapshot.formats.items():
            try:
                win32clipboard.SetClipboardData(fmt, data)
            except Exception:
                continue
        return True
    except Exception as exc:
        logger.debug("Failed to restore clipboard: %s", exc)
        return False
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass


def parse_cf_html_header(raw: bytes) -> tuple[str | None, str]:
    """Extract (SourceURL, HTML fragment) from Windows CF_HTML payload."""
    text = raw.decode("utf-8", errors="replace")
    source_url: str | None = None
    for line in text.splitlines()[:15]:
        if line.lower().startswith("sourceurl:"):
            candidate = line.split(":", 1)[1].strip()
            if candidate:
                source_url = candidate
            break

    start_marker = "<!--StartFragment-->"
    end_marker = "<!--EndFragment-->"
    start_idx = text.find(start_marker)
    end_idx = text.find(end_marker)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        fragment = text[start_idx + len(start_marker) : end_idx]
        return source_url, fragment

    # Fallback: use everything starting from first '<'
    first_tag = text.find("<")
    if first_tag != -1:
        return source_url, text[first_tag:]
    return source_url, text


def _is_tracking_pixel(tag: Tag) -> bool:
    for attr in ("width", "height"):
        val = tag.get(attr)
        if val is None:
            continue
        cleaned = str(val).strip().lower().removesuffix("px")
        try:
            if float(cleaned) <= 2:
                return True
        except ValueError:
            continue
    return False


def _extract_img_src(tag: Tag, source_url: str | None) -> str | None:
    for attr in ("src", "data-src", "data-lazy-src"):
        raw_src = tag.get(attr)
        if raw_src and isinstance(raw_src, str) and raw_src.strip():
            src = raw_src.strip()
            if src.startswith("//"):
                return f"https:{src}"
            if source_url and not src.startswith(("http://", "https://", "data:", "file:")):
                return urljoin(source_url, src)
            return src
    return None


def _resolve_html_image(
    src: str,
    source_url: str | None,
    store: ImageStore,
    config: AppConfig,
    http_client: httpx.Client | None,
) -> SavedImage | None:
    # 1. Data URI (base64)
    match = _DATA_URI_RE.match(src)
    if match:
        try:
            img_bytes = base64.b64decode(match.group("b64"))
            return store.save_bytes(img_bytes)
        except Exception as exc:
            logger.debug("Failed to decode data URI image: %s", exc)
            return None

    # 2. Local file URI
    if src.lower().startswith("file://"):
        parsed = urlparse(src)
        local_str = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:", local_str):
            local_str = local_str[1:]
        local_path = Path(local_str)
        existing = store.inspect_existing_file(local_path)
        if existing:
            return existing
        return None

    # 3. Remote HTTP(S) image (e.g., Reddit / Instagram / web)
    if src.lower().startswith(("http://", "https://")) and config.download_remote_images:
        headers = {"User-Agent": _BROWSER_USER_AGENT}
        if source_url:
            headers["Referer"] = source_url
        owns_client = http_client is None
        client = http_client or httpx.Client(
            timeout=config.remote_timeout_sec,
            follow_redirects=True,
        )
        try:
            resp = client.get(src, headers=headers)
            resp.raise_for_status()
            if not resp.content:
                return None
            saved = store.save_bytes(resp.content)
            # Filter out downloaded 1x1 / 2x2 tracking beacons
            if saved.width <= 2 or saved.height <= 2:
                return None
            return saved
        except Exception as exc:
            logger.debug("Failed to download remote image %s: %s", src, exc)
            return None
        finally:
            if owns_client:
                client.close()

    return None


def _clean_extracted_text(raw_text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw_text.splitlines()]
    return "\n".join(line for line in lines if line)


def _parse_html_payload(
    html_raw: bytes,
    store: ImageStore,
    config: AppConfig,
    *,
    use_forward_slashes: bool,
    http_client: httpx.Client | None,
) -> PastePayload | None:
    source_url, fragment = parse_cf_html_header(html_raw)
    soup = BeautifulSoup(fragment, "html.parser")
    img_tags = [img for img in soup.find_all("img") if not _is_tracking_pixel(img)]
    if not img_tags:
        return None

    saved_images: list[SavedImage] = []
    replaced_any = False

    for img in img_tags:
        src = _extract_img_src(img, source_url)
        if not src:
            img.decompose()
            continue

        saved = _resolve_html_image(src, source_url, store, config, http_client)
        if saved is not None:
            saved_images.append(saved)
            marker = config.format_image_marker(
                saved.path, use_forward_slashes=use_forward_slashes
            )
            img.replace_with(NavigableString(f"\n{marker}\n"))
            replaced_any = True
        elif src.lower().startswith(("http://", "https://")):
            # Graceful fallback if remote image couldn't be downloaded
            marker = config.format_image_marker(src, use_forward_slashes=False)
            img.replace_with(NavigableString(f"\n{marker}\n"))
            replaced_any = True
        else:
            img.decompose()

    if not replaced_any:
        return None

    # Insert newlines around block elements so paragraphs don't smash together
    for tag in soup.find_all(_BLOCK_TAGS):
        if tag.name == "br":
            tag.replace_with(NavigableString("\n"))
        else:
            tag.insert_before(NavigableString("\n"))
            tag.insert_after(NavigableString("\n"))

    combined = _clean_extracted_text(soup.get_text())
    if not combined:
        return None

    return PastePayload(text=combined, images=saved_images)


def parse_clipboard_content(
    content: RawClipboardContent,
    store: ImageStore,
    config: AppConfig,
    *,
    use_forward_slashes: bool = False,
    http_client: httpx.Client | None = None,
) -> PastePayload | None:
    """Convert raw Windows clipboard content into a CLI PastePayload, or None for pass-through."""

    # 1. Copied files from Windows Explorer (CF_HDROP)
    if content.file_paths:
        parts: list[str] = []
        saved_images: list[SavedImage] = []
        for path in content.file_paths:
            inspected = store.inspect_existing_file(path)
            if inspected is not None:
                saved_images.append(inspected)
                parts.append(
                    config.format_image_marker(
                        inspected.path, use_forward_slashes=use_forward_slashes
                    )
                )
            elif path.suffix.lower() in IMAGE_EXTENSIONS:
                parts.append(
                    config.format_image_marker(
                        path, use_forward_slashes=use_forward_slashes
                    )
                )
            else:
                p_str = str(path).replace("\\", "/") if use_forward_slashes else str(path)
                parts.append(p_str)
        if saved_images:
            return PastePayload(text=" ".join(parts), images=saved_images)
        return None

    # 2. Mixed text + image via CF_HTML (Reddit, Instagram, browsers, Slack, Notion)
    if content.html_raw:
        html_payload = _parse_html_payload(
            content.html_raw,
            store,
            config,
            use_forward_slashes=use_forward_slashes,
            http_client=http_client,
        )
        if html_payload is not None:
            return html_payload

    # 3. Raw clipboard image (PNG bytes or DIB/PIL image), optionally combined with text
    saved_raw: SavedImage | None = None
    if content.png_bytes:
        try:
            saved_raw = store.save_bytes(content.png_bytes, preferred_ext=".png")
        except Exception as exc:
            logger.debug("Failed to save PNG clipboard bytes: %s", exc)
    elif content.pil_image is not None:
        try:
            saved_raw = store.save_pil_image(content.pil_image, ext=".png")
        except Exception as exc:
            logger.debug("Failed to save PIL clipboard image: %s", exc)

    if saved_raw is not None:
        marker = config.format_image_marker(
            saved_raw.path, use_forward_slashes=use_forward_slashes
        )
        plain = (content.text or "").strip()
        if plain:
            combined = f"{plain}\n{marker}"
        else:
            combined = marker
        return PastePayload(text=combined, images=[saved_raw])

    # 4. Plain text only -> pass through untouched
    return None
