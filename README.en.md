# Noetis

Noetis is a local-first AI research reader. Read the original PDF page, highlight passages, underline text, write notes, and keep answers in the margin. Translate a selection or ask AI when you need it.

[Download](https://github.com/HailToThee/Noetis/releases/latest) · [User guide](docs/guide.en.md) · [Contributing](CONTRIBUTING.md) · [简体中文](README.md)

## Features

- **Original PDF reading**: zoom, fit width, fit page, outline, thumbnails, and in-page search.
- **Annotations on the source page**: yellow / green / blue / pink highlights, underlines, and text notes. Annotations are stored in each paper's `reader.json` and stay aligned after zooming, page changes, and re-rendering.
- **Margin notes**: notes and AI answers can be placed in the margin of the corresponding PDF page. When space is tight, a badge expands the notes.
- **Notes panel**: the right-hand Notes tab collects every annotation and AI margin note, with color and type filters, jump-to-page, and a brief highlight.
- **Selection translation**: LLM, Baidu, Alibaba, DeepL, Google, and custom HTTP APIs. Results can be copied or followed up.
- **Ask AI**: ask about the whole paper or a selected passage. Each conversation has its own thread; answers can be followed up or pinned to the page margin.
- **Multi-tab desktop app**: switch, close, and open paper tabs. The frameless top bar includes window dragging and minimize / maximize / close controls.
- **Library**: import PDFs, arXiv IDs, DOIs, or web links; categories and folders, tags, search, sorting, citation export, and Zotero import.
- **Local-first**: papers, notes, conversations, and settings stay on your computer. Only the content needed for a translation or question is sent to the model you choose.
- **In-app updates**: installed builds check for updates from [HailToThee/Noetis Releases](https://github.com/HailToThee/Noetis/releases).

## Install

Download the installer for your platform from [Releases](https://github.com/HailToThee/Noetis/releases/latest):

- Windows: `Noetis-Setup-x.x.x.exe`
- macOS (Apple silicon): `Noetis-x.x.x-arm64.dmg`
- Linux: `Noetis-x.x.x.AppImage`

The Windows installer is not code-signed yet. SmartScreen may show “Unknown publisher”; choose **More info → Run anyway**.

## Run from source

Requires Python 3.10+. The desktop app also requires Node.js 22+.

```bash
git clone https://github.com/HailToThee/Noetis.git
cd Noetis

python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e .

# Browser mode
.venv/bin/python -m noetis serve --port 8765

# Desktop mode (install Node dependencies first)
npm ci
npm start
```

On Windows you can also double-click `start.cmd`; on macOS / Linux run `./start.sh`.

## Data location

- Windows installer: the `data\` folder inside the install directory
- macOS / Linux: `~/Noetis/`
- Source checkout: `library/` and `config.json` in the project folder

Use **Settings → Cloud library** to move the library to another drive or a synced folder.

## Development

```bash
# Python unit tests
python -m unittest discover tests -v

# Desktop and web tests
node --test tests/web/test_*.cjs tests/desktop/test_*.cjs

# Build desktop installers
npm run dist
```

Windows installers must be built on Windows x64 or on GitHub Actions `windows-latest`, because the PyInstaller backend cannot be cross-compiled from Linux.

## License

MIT License. Third-party dependencies and fonts keep their respective licenses.
