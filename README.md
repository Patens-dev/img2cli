# cli-image (`img2cli`)

A lightweight Windows system tray utility that intercepts `Ctrl+V` in standalone terminals and IDE integrated terminals, saving clipboard images to disk, pasting their quoted file path (`"C:\...\clip_....png"`), and displaying a non-focus-stealing floating thumbnail preview.

## Features

- **Universal `Ctrl+V` in Windows CLIs:** Works in Windows Terminal, PowerShell, CMD, Git Bash (`mintty`), WezTerm, Alacritty, `agy`, Claude Code, and IDE integrated terminals (PyCharm, VS Code, Cursor, etc.).
- **Zero-overhead plain text pass-through:** Plain text pastes go straight through untouched.
- **All clipboard image sources:**
  - Raw screenshots & copied images (`Win+Shift+S`, PrintScreen, Copy Image)
  - Mixed text + images (`CF_HTML` from browsers, Reddit, Instagram, Slack, Notion) concatenated in document order
  - Copied image files from Windows File Explorer (`CF_HDROP`)
- **Floating thumbnail preview:** Frameless, always-on-top, non-focus-stealing (`WS_EX_NOACTIVATE`) preview anchored to the active terminal window.
- **Clipboard restore:** Automatically restores your original clipboard image after pasting so you can still paste it into chat apps.
- **System tray controls:** Toggle enabled/preview, view recent captures, open captures folder/config, and enable **Start with Windows**.

## Installation

Requires Python 3.13+ on Windows.

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
```

## Usage

Run in the background (no console window):

```powershell
.\.venv\Scripts\pythonw.exe main.py
```

Run with debug logging:

```powershell
.\.venv\Scripts\python.exe main.py --debug
```

Run tests:

```powershell
.\.venv\Scripts\pytest.exe -v
```

Configuration is stored at `%APPDATA%\cli-image\config.json` and captured images are saved to `%LOCALAPPDATA%\cli-image\captures` (auto-pruned after 7 days).
