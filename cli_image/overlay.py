"""Non-focus-stealing floating thumbnail preview overlay anchored to the active terminal."""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import tkinter as tk
from dataclasses import dataclass

from PIL import Image, ImageTk

from cli_image.config import AppConfig
from cli_image.storage import SavedImage
from cli_image.terminal_detector import WindowRect

logger = logging.getLogger(__name__)

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

_BG = "#1e1e2e"
_CARD_BG = "#262637"
_BORDER = "#45475a"
_FG = "#cdd6f4"
_MUTED = "#a6adc8"
_ACCENT = "#89b4fa"


@dataclass(frozen=True)
class PreviewRequest:
    images: list[SavedImage]
    anchor_rect: WindowRect


def _apply_no_activate_style(win: tk.Toplevel) -> None:
    """Prevent the overlay from stealing focus or appearing in Alt+Tab/taskbar."""
    try:
        hwnd = win.winfo_id()
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
    except Exception as exc:
        logger.debug("Could not apply WS_EX_NOACTIVATE style: %s", exc)


class PreviewOverlayManager:
    """Runs on the main thread (Tkinter loop) and displays floating image previews."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._queue: queue.Queue[PreviewRequest | None] = queue.Queue()
        self._root: tk.Tk | None = None
        self._active_win: tk.Toplevel | None = None
        self._photo_refs: list[ImageTk.PhotoImage] = []
        self._dismiss_job: str | None = None
        self._fade_job: str | None = None
        self._hovered = False
        self._alpha = 0.96

    def show_preview(self, images: list[SavedImage], anchor_rect: WindowRect) -> None:
        """Thread-safe call from worker thread to show a preview."""
        if not self._config.preview_enabled or not images:
            return
        self._queue.put(PreviewRequest(images=images, anchor_rect=anchor_rect))

    def shutdown(self) -> None:
        """Thread-safe shutdown signal for the Tkinter mainloop."""
        self._queue.put(None)

    def run_mainloop(self) -> None:
        """Start the hidden Tk root and poll for preview requests on the main thread."""
        self._root = tk.Tk()
        self._root.withdraw()
        self._root.after(30, self._poll_queue)
        try:
            self._root.mainloop()
        finally:
            self._destroy_active()

    def _poll_queue(self) -> None:
        if self._root is None:
            return
        try:
            while True:
                item = self._queue.get_nowait()
                if item is None:
                    self._destroy_active()
                    self._root.quit()
                    return
                self._render_preview(item)
        except queue.Empty:
            pass
        self._root.after(30, self._poll_queue)

    def _cancel_timers(self) -> None:
        if self._root is None:
            return
        if self._dismiss_job is not None:
            try:
                self._root.after_cancel(self._dismiss_job)
            except Exception:
                pass
            self._dismiss_job = None
        if self._fade_job is not None:
            try:
                self._root.after_cancel(self._fade_job)
            except Exception:
                pass
            self._fade_job = None

    def _destroy_active(self) -> None:
        self._cancel_timers()
        self._photo_refs.clear()
        if self._active_win is not None:
            try:
                self._active_win.destroy()
            except Exception:
                pass
            self._active_win = None

    def _render_preview(self, req: PreviewRequest) -> None:
        if self._root is None:
            return
        self._destroy_active()

        win = tk.Toplevel(self._root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        self._alpha = 0.96
        win.attributes("-alpha", self._alpha)
        win.configure(bg=_BORDER)

        container = tk.Frame(win, bg=_BG, padx=8, pady=8)
        container.pack(fill="both", expand=True, padx=1, pady=1)

        # Thumbnails row (up to 3 images side-by-side)
        thumbs_frame = tk.Frame(container, bg=_BG)
        thumbs_frame.pack(fill="x")

        max_w, max_h = self._config.preview_max_size
        shown = req.images[:3]
        per_img_w = max_w if len(shown) == 1 else max(110, max_w // len(shown))
        per_img_h = max_h if len(shown) == 1 else min(160, max_h)

        for idx, saved in enumerate(shown):
            try:
                with Image.open(saved.path) as pil_img:
                    pil_copy = pil_img.copy()
                pil_copy.thumbnail((per_img_w, per_img_h), Image.Resampling.LANCZOS)
                tk_photo = ImageTk.PhotoImage(pil_copy)
                self._photo_refs.append(tk_photo)

                lbl = tk.Label(
                    thumbs_frame,
                    image=tk_photo,
                    bg=_CARD_BG,
                    cursor="hand2",
                    bd=0,
                )
                lbl.pack(side="left", padx=(0 if idx == 0 else 6, 0))
                lbl.bind(
                    "<Button-1>",
                    lambda _e, p=saved.path: self._open_image(p),
                )
                lbl.bind("<Button-3>", lambda _e: self._destroy_active())
            except Exception as exc:
                logger.debug("Could not load thumbnail for %s: %s", saved.path, exc)

        if not self._photo_refs:
            win.destroy()
            return

        # Footer bar: filename + dimensions (+ count) + close button
        footer = tk.Frame(container, bg=_BG)
        footer.pack(fill="x", pady=(6, 0))

        first = req.images[0]
        if len(req.images) == 1:
            info_text = f"{first.path.name}  •  {first.width}×{first.height}"
        else:
            extra = len(req.images) - len(shown)
            suffix = f" (+{extra} more)" if extra > 0 else ""
            info_text = f"{len(req.images)} images pasted{suffix}"

        info_lbl = tk.Label(
            footer,
            text=info_text,
            fg=_MUTED,
            bg=_BG,
            font=("Segoe UI", 8),
            anchor="w",
            cursor="hand2",
        )
        info_lbl.pack(side="left", fill="x", expand=True)
        info_lbl.bind("<Button-1>", lambda _e, p=first.path: self._open_image(p))

        close_btn = tk.Label(
            footer,
            text=" × ",
            fg=_FG,
            bg=_BG,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        close_btn.pack(side="right", padx=(8, 0))
        close_btn.bind("<Button-1>", lambda _e: self._destroy_active())

        # Hover pauses auto-dismiss
        self._hovered = False
        win.bind("<Enter>", self._on_enter)
        win.bind("<Leave>", self._on_leave)
        win.bind("<Button-3>", lambda _e: self._destroy_active())

        win.update_idletasks()
        popup_w = win.winfo_reqwidth()
        popup_h = win.winfo_reqheight()

        # Anchor to bottom-right inside the active terminal window, clamped to screen
        margin = 16
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()

        x = req.anchor_rect.right - popup_w - margin
        y = req.anchor_rect.bottom - popup_h - margin - 12

        x = max(margin, min(x, sw - popup_w - margin))
        y = max(margin, min(y, sh - popup_h - 48))

        win.geometry(f"{popup_w}x{popup_h}+{x}+{y}")
        win.deiconify()
        _apply_no_activate_style(win)

        self._active_win = win
        self._schedule_dismiss()

    def _open_image(self, path) -> None:
        try:
            os.startfile(str(path))
        except Exception as exc:
            logger.debug("Failed to open image %s: %s", path, exc)

    def _on_enter(self, _event=None) -> None:
        self._hovered = True
        self._cancel_timers()
        if self._active_win is not None:
            self._alpha = 0.98
            try:
                self._active_win.attributes("-alpha", self._alpha)
            except Exception:
                pass

    def _on_leave(self, _event=None) -> None:
        self._hovered = False
        self._schedule_dismiss(delay_ms=1200)

    def _schedule_dismiss(self, delay_ms: int | None = None) -> None:
        if self._root is None:
            return
        self._cancel_timers()
        wait = self._config.preview_duration_ms if delay_ms is None else delay_ms
        self._dismiss_job = self._root.after(max(400, wait), self._start_fade)

    def _start_fade(self) -> None:
        if self._hovered or self._active_win is None or self._root is None:
            return
        self._alpha -= 0.08
        if self._alpha <= 0.05:
            self._destroy_active()
            return
        try:
            self._active_win.attributes("-alpha", self._alpha)
        except Exception:
            self._destroy_active()
            return
        self._fade_job = self._root.after(25, self._start_fade)
