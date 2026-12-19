# img2cli

Paste clipboard images (and mixed text + images) straight into **any Windows CLI** with `Ctrl+V` — automatically saved to disk, pasted as a quoted file path, and paired with a non-focus-stealing floating thumbnail preview — or press **`Ctrl+Shift+V`** to flatten multiline clipboard text into a single clean line.

![img2cli demo](https://raw.githubusercontent.com/Patens-dev/img2cli/main/demo.gif)

[Watch full HD video (demo.mp4)](https://github.com/Patens-dev/img2cli/blob/main/demo.mp4) · [Try the interactive browser simulator (demo.html)](https://github.com/Patens-dev/img2cli/blob/main/demo.html)

## The Problem It Solves

On Windows, taking a screenshot (`Win + Shift + S`), copying an image from a browser, or highlighting text + images from Reddit/Instagram puts raw bitmap or HTML data on your clipboard. Most Windows terminals and CLI tools (PowerShell, CMD, Git Bash, IDE terminals, and CLI LLMs like `agy`, Claude Code, Codex, Aider) only accept text on `Ctrl+V` — forcing you to save screenshots to your Desktop or project folder just to copy a file path.

**`img2cli`** fixes this transparently in the background:

- Press **`Ctrl+V` with plain text** → passes straight through untouched.
- Press **`Ctrl+Shift+V` with multiline text** → trims each line, drops blank lines, joins them into a single line, pastes it cleanly into your CLI without triggering premature Enter presses, and restores your original multiline clipboard afterward.
- Press **`Ctrl+V` with an image** → saves it to a managed folder, pastes `"C:\...\clip_....png"` into your CLI, shows a floating thumbnail preview anchored to your terminal, and restores your original clipboard image so you can still paste it into Slack/Discord right after.
- Press **`Ctrl+V` with text + images** (e.g., copied from Reddit, Instagram, browsers, Slack, Notion) → extracts/downloads the embedded images, concatenates the text and quoted image paths in order, and previews the images.
- Press **`Ctrl+V` with copied image files** from File Explorer → pastes their existing quoted paths without duplicating files.

Works for both **LLM CLIs** (`agy`, Claude Code, Codex, Aider, Gemini CLI) and **standard shell CLIs** (`tesseract`, `magick`, `ffmpeg`, `cp`, `scp`, Python scripts).

---

## Installation

### From PyPI (Recommended)

```powershell
pip install img2cli
```

To upgrade:

```powershell
pip install --upgrade img2cli
```

### Alternatives (`uv` / `pipx` / GitHub)

```powershell
# Isolated global install with uv or pipx
uv tool install img2cli
# or
pipx install img2cli

# Latest directly from GitHub
pip install git+https://github.com/Patens-dev/img2cli
```

---

## Usage

### Start in the background (no console window)

```powershell
img2cli
```

Or enable **Start with Windows** and launch in one command (great for new PCs):

```powershell
img2cli --enable-startup
```

To remove it from Windows Startup later:

```powershell
img2cli --disable-startup
```

An `img2cli` icon appears in your Windows system tray (click the **`^`** **Show hidden icons** arrow on the bottom-right of the taskbar if it's collapsed):

![img2cli Windows System Tray](https://raw.githubusercontent.com/Patens-dev/img2cli/main/tray.png)

Right-click the icon to:

- **Enabled** — Pause or resume `Ctrl+V` / `Ctrl+Shift+V` interception.
- **Show Preview Overlay** — Toggle the floating thumbnail preview.
- **Single-Line Paste (Ctrl+Shift+V)** — Toggle multiline-to-single-line pasting on `Ctrl+Shift+V`.
- **Recent Captures** — Re-copy any of the last 5 captured image paths.
- **Open Captures Folder** — Browse saved captures (`%LOCALAPPDATA%\cli-image\captures`).
- **Open Config File** — Edit `%APPDATA%\cli-image\config.json`.
- **Start with Windows** — Auto-launch silently on Windows login.
- **Auto-Update on Startup** — Automatically check PyPI on launch, upgrade in the background, and restart cleanly (skipped for local/editable dev installs).
- **Quit** — Cleanly unhook the keyboard listener and exit.

### Run with debug logs

```powershell
img2cli-debug --debug
```

### Configuration

`%APPDATA%\cli-image\config.json` is auto-created on first run. Useful options:

| Key | Default | Description |
|---|---|---|
| `format_template` | `"{path}"` | Format inserted into the CLI (e.g. `"{path}"` or `[image: {path}]`) |
| `storage_dir` | `%LOCALAPPDATA%\cli-image\captures` | Where captured images are saved |
| `retention_days` | `7` | Automatically prunes captures older than N days on startup |
| `restore_clipboard` | `true` | Restores original clipboard image ~180ms after pasting |
| `preview_enabled` | `true` | Shows floating thumbnail anchored to the active terminal |
| `preview_duration_ms` | `3500` | Auto-fade delay (hovering pauses; click opens; right-click/`×` dismisses) |
| `forward_slashes_in_git_bash` | `true` | Uses `C:/...` paths when pasting into Git Bash (`mintty.exe`) |
| `download_remote_images` | `true` | Downloads `<img>` URLs when pasting mixed `CF_HTML` from websites |
| `single_line_paste_enabled` | `true` | Enables `Ctrl+Shift+V` single-line paste in terminals |
| `single_line_separator` | `" "` | Separator used to join lines during `Ctrl+Shift+V` single-line paste |
| `auto_update` | `true` | Automatically checks PyPI on startup, upgrades (`pip`/`uv`/`pipx`), and relaunches |

---

## Compatibility

### System Requirements

- **OS:** Windows 10 / Windows 11 (x64)
- **Python:** 3.10, 3.11, 3.12, or 3.13+

### Supported Terminals & IDEs

| Category | Supported Apps |
|---|---|
| **Standalone Terminals** | Windows Terminal (`WindowsTerminal.exe`), PowerShell (`powershell.exe`, `pwsh.exe`), Command Prompt (`cmd.exe`, `conhost.exe`), Git Bash (`mintty.exe`), WezTerm, Alacritty, ConEmu, Tabby, Hyper |
| **IDE Integrated Terminals** | PyCharm, IntelliJ IDEA, WebStorm, CLion, GoLand, Rider, VS Code, Cursor, Windsurf |
| **CLI Apps Inside Terminals** | `agy`, Claude Code, Codex, Aider, Gemini CLI, bash, zsh, PowerShell, CMD, and any other CLI reading stdin |

Additional terminal or IDE executables can be added anytime in `config.json` (`terminal_processes` / `ide_processes`).

### Supported Clipboard Formats

| Source | Windows Format | Behavior |
|---|---|---|
| Screenshots (`Win+Shift+S`, PrintScreen, Copy Image) | `PNG`, `CF_DIB`, `CF_DIBV5`, `CF_BITMAP` | Saves PNG (SHA-256 deduplicated), pastes `"{path}"`, shows preview |
| Mixed text + images (Reddit, Instagram, browsers, Notion, Slack) | `CF_HTML` | Extracts/downloads `<img>` tags in document order, concatenates text + `"{path}"`, skips 1×1 tracking pixels |
| Copied image files from File Explorer | `CF_HDROP` | Reuses existing file path as `"{path}"` without copying |
| Plain text (`Ctrl+V`) | `CF_UNICODETEXT` | Passes straight through untouched (`<1ms` hook check) |
| Multiline text / mixed content (`Ctrl+Shift+V`) | `CF_UNICODETEXT`, `CF_HTML`, images | Trims lines, drops blank lines, joins into a single line, pastes cleanly, and restores your original multiline clipboard |

---

## Development

```powershell
git clone https://github.com/Patens-dev/img2cli.git
cd img2cli
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
.\.venv\Scripts\pytest.exe -v
```
