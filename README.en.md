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

## Configure a model

Noetis does not bundle a model. Translation and Ask AI use the CLI or API you add under **Settings → Models**.

### Use the OpenCode CLI

1. Install and sign in to OpenCode, then verify it works in a terminal:
   ```bash
   opencode --version
   opencode models
   ```
2. Open **Settings → Models → Add model** and choose **OpenCode CLI**.
3. Fill in:
   - **Command**: `opencode` by default; use the full path if it is not on `PATH`.
   - **Model**: a `provider/model` ID. Run `opencode models` to list them, or leave it empty to use the OpenCode default.
   - **Extra arguments**: optional, separated by spaces.
   - **Timeout**: increase it for long papers if needed; the default is 1200 seconds.
4. Save the card and choose **Use for translation** or **Use for Ask AI**.

OpenCode reuses your local login, so no API key is needed inside Noetis.

### Use an OpenAI-compatible API

This works with OpenAI, DeepSeek, Zhipu, Alibaba DashScope, Kimi, SiliconFlow, OpenRouter, Groq, Ollama, LM Studio, and OpenCode-style OpenAI-compatible gateways.

1. Open **Settings → Models → Add model** and choose **API**.
2. Pick a provider, or choose **Custom address** if there is no preset.
3. Fill in:
   - **Base URL**, for example:
     ```text
     https://api.openai.com/v1
     https://api.deepseek.com
     https://openrouter.ai/api/v1
     http://127.0.0.1:11434/v1      # Ollama
     http://127.0.0.1:1234/v1       # LM Studio
     https://your-gateway.example/v1
     ```
   - **API format**:
     - `Chat Completions (general)`: `/chat/completions`; use this for most compatible services.
     - `Responses (new OpenAI API)`: `/responses`; only when the service supports it.
   - **API Key**: leave empty for local Ollama / LM Studio.
   - **Model**: enter the model ID, or click **Fetch models** to read the list from the API.
   - **Send PDF page images with translations**: enable only for vision-capable models.
4. Save the card and choose **Use for translation** or **Use for Ask AI**.

API keys stay on your computer and are shown masked. Keys are stored separately per base URL, so changing the URL does not carry the old key over.

### Use the local CS/AI English-Chinese model

Noetis includes a **Local CS/AI EN-ZH (CPU)** engine for offline selection translation. The weights are on [HuggingFace](https://huggingface.co/HailToThee/Noetis-CSAI-EN-ZH); in mainland China you can use [Baidu Pan](https://pan.baidu.com/s/1WUcFqudRE9CRBzUpq82zGg) (code `ritw`). The code and training notes are on [GitHub](https://github.com/HailToThee/csai-desd-v1).

1. Install and start the local service:

   ```bash
   python3 -m venv ~/.local/share/noetis-csai/venv
   ~/.local/share/noetis-csai/venv/bin/pip install -U pip
   ~/.local/share/noetis-csai/venv/bin/pip install "csai-desd-translator[hf] @ git+https://github.com/HailToThee/csai-desd-v1.git"
   ~/.local/share/noetis-csai/venv/bin/csai-serve --host 127.0.0.1 --port 8766
   ```

   The first run downloads the model (about 253MB). In mainland China you can set `HF_ENDPOINT=https://hf-mirror.com`.

2. Open **Settings → Models → Translation**, choose **Local CS/AI EN-ZH (CPU)** as the selection engine, and set the service address to `http://127.0.0.1:8766`.
3. Select an English passage and click **Translate**.

Only English-to-Chinese is supported. If the service is not running, Noetis reports that the local translation service did not respond. The weights are for non-commercial research use only; see the [model card](https://huggingface.co/HailToThee/Noetis-CSAI-EN-ZH) for the license and territory restrictions.

### Examples

| Service | Base URL | API format | Notes |
| --- | --- | --- | --- |
| OpenAI | `https://api.openai.com/v1` | Responses | API key required |
| DeepSeek | `https://api.deepseek.com` | Chat Completions | API key required |
| OpenRouter | `https://openrouter.ai/api/v1` | Chat Completions | API key required |
| Ollama | `http://127.0.0.1:11434/v1` | Chat Completions | Local; leave key empty |
| LM Studio | `http://127.0.0.1:1234/v1` | Chat Completions | Local; leave key empty |
| OpenCode-compatible gateway | `https://your-host/v1` | Chat Completions | Match the gateway's supported format |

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
