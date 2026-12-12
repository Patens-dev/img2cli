"""Image storage, deduplication, and retention cleanup for cli-image."""

from __future__ import annotations

import hashlib
import io
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image


IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif", ".ico"}
)

_FORMAT_TO_EXT: dict[str, str] = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "GIF": ".gif",
    "WEBP": ".webp",
    "BMP": ".png",
    "TIFF": ".png",
}


@dataclass(frozen=True)
class SavedImage:
    path: Path
    width: int
    height: int
    was_existing: bool = False


class ImageStore:
    """Saves captured images with SHA-256 deduplication and retention cleanup."""

    def __init__(self, storage_dir: Path, retention_days: int = 7) -> None:
        self.storage_dir = Path(storage_dir)
        self.retention_days = retention_days
        self._hash_cache: dict[str, Path] = {}

    def ensure_dir(self) -> Path:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        return self.storage_dir

    def save_pil_image(self, image: Image.Image, ext: str = ".png") -> SavedImage:
        buf = io.BytesIO()
        fmt = "PNG" if ext.lower() == ".png" else (image.format or "PNG")
        if fmt == "JPEG" and image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.save(buf, format=fmt)
        return self.save_bytes(buf.getvalue(), preferred_ext=ext)

    def save_bytes(self, data: bytes, preferred_ext: str | None = None) -> SavedImage:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            width, height = img.size
            detected_fmt = (img.format or "PNG").upper()
            ext = preferred_ext or _FORMAT_TO_EXT.get(detected_fmt, ".png")
            if not ext.startswith("."):
                ext = f".{ext}"

            # Normalize unusual formats like BMP/TIFF to PNG for smaller files
            if detected_fmt in ("BMP", "TIFF", "ICO") or ext.lower() not in (
                ".png",
                ".jpg",
                ".jpeg",
                ".gif",
                ".webp",
            ):
                out = io.BytesIO()
                img.save(out, format="PNG")
                data = out.getvalue()
                ext = ".png"

        digest = hashlib.sha256(data).hexdigest()
        cached = self._hash_cache.get(digest)
        if cached and cached.exists():
            return SavedImage(path=cached, width=width, height=height, was_existing=True)

        self.ensure_dir()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        short_hash = digest[:8]
        filename = f"clip_{stamp}_{short_hash}{ext.lower()}"
        dest = self.storage_dir / filename
        dest.write_bytes(data)
        self._hash_cache[digest] = dest
        return SavedImage(path=dest, width=width, height=height, was_existing=False)

    def inspect_existing_file(self, file_path: Path) -> SavedImage | None:
        if not file_path.is_file():
            return None
        if file_path.suffix.lower() not in IMAGE_EXTENSIONS:
            return None
        try:
            with Image.open(file_path) as img:
                width, height = img.size
            return SavedImage(
                path=file_path, width=width, height=height, was_existing=True
            )
        except Exception:
            return None

    def cleanup_old_captures(self) -> int:
        if self.retention_days <= 0 or not self.storage_dir.exists():
            return 0
        cutoff = time.time() - timedelta(days=self.retention_days).total_seconds()
        removed = 0
        for entry in self.storage_dir.iterdir():
            if not entry.is_file():
                continue
            if not entry.name.startswith("clip_"):
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except OSError:
                continue
        return removed

    def list_recent(self, limit: int = 5) -> list[Path]:
        if not self.storage_dir.exists():
            return []
        files = [
            p
            for p in self.storage_dir.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        ]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return files[:limit]
