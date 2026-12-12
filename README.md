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

Requires Python 3.10+ on Windows.

```powershell
pip install git+https://github.com/Patens-dev/img2cli
```

To upgrade later:

```powershell
pip install --upgrade git+https://github.com/Patens-dev/img2cli
```

## Usage

Launch silently in the system tray (no console window):

```powershell
img2cli
```

Run with debug logs in a console:

```powershell
img2cli-debug --debug
```

Right-click the tray icon and enable **Start with Windows** to launch it automatically on login.

## Development

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
.\.venv\Scripts\pytest.exe -v
```

Configuration is stored at `%APPDATA%\cli-image\config.json` and captured images are saved to `%LOCALAPPDATA%\cli-image\captures` (auto-pruned after 7 days).
