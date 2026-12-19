"""Main application orchestrator for cli-image."""

from __future__ import annotations

import argparse
import ctypes
import logging
import queue
import signal
import sys
import threading
from pathlib import Path

from cli_image.clipboard_parser import (
    flatten_multiline_text,
    parse_clipboard_content,
    read_windows_clipboard,
)
from cli_image.config import AppConfig
from cli_image.hook import KeyboardHook, PasteTriggerEvent
from cli_image.overlay import PreviewOverlayManager
from cli_image.paster import inject_text_into_terminal, send_synthetic_paste
from cli_image.storage import ImageStore
from cli_image.terminal_detector import TerminalDetector, WindowRect
from cli_image.tray import TrayController, set_startup_enabled
from cli_image.updater import start_background_update_check

logger = logging.getLogger(__name__)

_ERROR_ALREADY_EXISTS = 183
_MUTEX_NAME = "Global\\cli_image_single_instance_v1"


def _acquire_single_instance_mutex():
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


class CliImageApp:
    """Coordinates keyboard hook, worker thread, tray icon, and preview overlay."""

    def __init__(
        self,
        config: AppConfig,
        *,
        no_tray: bool = False,
        allow_auto_update: bool = True,
    ) -> None:
        self.config = config
        self.no_tray = no_tray
        self.allow_auto_update = allow_auto_update
        self.store = ImageStore(
            storage_dir=config.storage_path,
            retention_days=config.retention_days,
        )
        self.detector = TerminalDetector(config)
        self.event_queue: queue.Queue[PasteTriggerEvent | None] = queue.Queue()
        self.overlay = PreviewOverlayManager(config)
        self.hook = KeyboardHook(config, self.detector, self.event_queue)
        self.tray = TrayController(config, self.store, on_quit=self.stop)
        self._worker_thread: threading.Thread | None = None
        self._stopped = threading.Event()

    def start(self) -> None:
        removed = self.store.cleanup_old_captures()
        if removed:
            logger.info("Pruned %d old capture(s)", removed)

        self._worker_thread = threading.Thread(
            target=self._worker_loop, name="cli-image-worker", daemon=True
        )
        self._worker_thread.start()
        self.hook.start()
        if not self.no_tray:
            self.tray.start()
        if self.allow_auto_update and self.config.auto_update:
            start_background_update_check(on_before_restart=self.stop)

        logger.info(
            "cli-image running (storage=%s, preview=%s)",
            self.config.storage_path,
            self.config.preview_enabled,
        )
        # Main thread runs Tkinter overlay event loop
        self.overlay.run_mainloop()

    def stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        logger.info("Shutting down cli-image...")
        self.hook.stop()
        self.event_queue.put(None)
        if not self.no_tray:
            self.tray.stop()
        self.overlay.shutdown()

    def _worker_loop(self) -> None:
        while not self._stopped.is_set():
            event = self.event_queue.get()
            if event is None:
                break
            try:
                self._handle_paste_event(event)
            except Exception as exc:
                logger.exception("Error handling paste event: %s", exc)
                send_synthetic_paste(
                    use_shift_insert=event.target.is_git_bash,
                    preserve_shift=(
                        event.mode == "single_line" and not event.target.is_git_bash
                    ),
                )

    def _handle_paste_event(self, event: PasteTriggerEvent) -> None:
        target = event.target
        shortcut = "Ctrl+Shift+V" if event.mode == "single_line" else "Ctrl+V"
        logger.debug(
            "Handling %s in %s (category=%s)", shortcut, target.process_name, target.category
        )

        # For IDEs (PyCharm, VS Code, etc.), verify focus is actually inside the integrated terminal
        if target.category == "ide":
            if not self.detector.is_ide_terminal_focused():
                logger.debug(
                    "IDE focus is not in terminal (%s); passing %s through",
                    target.process_name,
                    shortcut,
                )
                send_synthetic_paste(
                    use_shift_insert=False,
                    preserve_shift=(event.mode == "single_line"),
                )
                return

        raw = read_windows_clipboard()
        use_fwd = target.is_git_bash and self.config.forward_slashes_in_git_bash
        payload = parse_clipboard_content(
            raw,
            self.store,
            self.config,
            use_forward_slashes=use_fwd,
        )

        if event.mode == "single_line":
            if payload is not None:
                flattened = flatten_multiline_text(
                    payload.text, separator=self.config.single_line_separator
                )
                if flattened:
                    logger.info(
                        "Single-line pasting %d image(s) into %s: %s",
                        len(payload.images),
                        target.process_name,
                        flattened[:120],
                    )
                    inject_text_into_terminal(flattened, target, self.config)
                    if payload.images:
                        self.overlay.show_preview(payload.images, target.rect)
                    return

            if raw.text:
                flattened = flatten_multiline_text(
                    raw.text, separator=self.config.single_line_separator
                )
                if flattened:
                    logger.info(
                        "Single-line pasting text into %s: %s",
                        target.process_name,
                        flattened[:120],
                    )
                    inject_text_into_terminal(flattened, target, self.config)
                    return

            logger.debug("Clipboard has no flattenable content; passing Ctrl+Shift+V through")
            send_synthetic_paste(
                use_shift_insert=target.is_git_bash,
                preserve_shift=not target.is_git_bash,
            )
            return

        if payload is None:
            logger.debug("Clipboard has no image content; passing Ctrl+V through")
            send_synthetic_paste(use_shift_insert=target.is_git_bash)
            return

        logger.info(
            "Pasting %d image(s) into %s: %s",
            len(payload.images),
            target.process_name,
            payload.text[:120].replace("\n", "\\n"),
        )
        inject_text_into_terminal(payload.text, target, self.config)
        if payload.images:
            self.overlay.show_preview(payload.images, target.rect)


def _run_overlay_demo(image_path: Path, config: AppConfig) -> int:
    store = ImageStore(config.storage_path, config.retention_days)
    saved = store.inspect_existing_file(image_path)
    if saved is None:
        print(f"Not a valid image file: {image_path}", file=sys.stderr)
        return 1

    overlay = PreviewOverlayManager(config)

    def _trigger() -> None:
        overlay.show_preview([saved], WindowRect(200, 150, 1200, 800))
        threading.Timer(
            (config.preview_duration_ms / 1000.0) + 1.0, overlay.shutdown
        ).start()

    threading.Timer(0.15, _trigger).start()
    overlay.run_mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cli-image",
        description="Paste clipboard images as [image: path] into any Windows CLI with floating preview.",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--no-tray", action="store_true", help="Run without system tray icon")
    parser.add_argument(
        "--allow-multiple",
        action="store_true",
        help="Allow running multiple instances (skips single-instance mutex)",
    )
    parser.add_argument(
        "--enable-startup",
        action="store_true",
        help="Register img2cli to start automatically on Windows login, then launch",
    )
    parser.add_argument(
        "--disable-startup",
        action="store_true",
        help="Remove img2cli from Windows Startup and exit",
    )
    parser.add_argument(
        "--no-auto-update",
        action="store_true",
        help="Skip the background PyPI auto-update check on startup",
    )
    parser.add_argument(
        "--test-overlay",
        type=Path,
        metavar="IMAGE_PATH",
        help="Display a test preview overlay for IMAGE_PATH and exit",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logging.getLogger("comtypes").setLevel(logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.WARNING)

    if args.disable_startup:
        ok = set_startup_enabled(False)
        logger.info("Removed Windows Startup entry" if ok else "Failed to remove Windows Startup entry")
        return 0 if ok else 1

    if args.enable_startup:
        if set_startup_enabled(True):
            logger.info("Registered img2cli in Windows Startup")
        else:
            logger.warning("Could not register img2cli in Windows Startup")

    config = AppConfig.load()

    if args.test_overlay is not None:
        return _run_overlay_demo(args.test_overlay, config)

    mutex = None
    if not args.allow_multiple:
        mutex = _acquire_single_instance_mutex()
        if mutex is None:
            logger.warning("cli-image is already running.")
            return 0

    app = CliImageApp(
        config,
        no_tray=args.no_tray,
        allow_auto_update=not args.no_auto_update,
    )

    def _sigint_handler(_signum, _frame) -> None:
        app.stop()

    signal.signal(signal.SIGINT, _sigint_handler)

    try:
        app.start()
    finally:
        app.stop()
        if mutex is not None:
            ctypes.windll.kernel32.CloseHandle(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
