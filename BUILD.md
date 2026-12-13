# Building Noetis

This checkout is the full source for the PDF-only Noetis reader: Python
backend, web UI, Electron shell, and packaging configuration.

## Requirements

- Python 3.13
- Node.js 22+ and npm
- On Linux: FUSE or `--appimage-extract-and-run` to run AppImages
- PyInstaller is installed by the setup step below

## One-time setup

```bash
python3 -m venv .venv-build
.venv-build/bin/pip install -U pip
.venv-build/bin/pip install -e . pyinstaller
npm ci
```

## Windows installer

Run this on Windows x64 (PyInstaller cannot cross-compile the backend from Linux), or use the `Windows` job in `.github/workflows/release.yml` (`windows-latest`).

```powershell
py -3.12 -m venv .venv-build
.venv-build\Scripts\python -m pip install -U pip
.venv-build\Scripts\python -m pip install -e . pyinstaller
npm ci
$env:PYTHON = "$PWD\.venv-build\Scripts\python.exe"
npm run dist
```

Output:

```text
dist\electron\Noetis-Setup-1.5.2.exe
```

The frozen backend is still named `noetis-backend.exe` internally; that name is kept for compatibility between the Electron shell, installer, and data-dir migration.

## Build the Python backend

The backend is a PyInstaller one-file executable. It must be built on the
architecture you intend to run it on.

```bash
PYTHON=.venv-build/bin/python .venv-build/bin/python scripts/build_backend.py
```

Output: `build/backend/noetis-backend`.

## Build the desktop app

```bash
# current architecture
npm run dist

# explicit Linux architecture
npx electron-builder --linux AppImage --x64 --publish never
npx electron-builder --linux AppImage --arm64 --publish never

# Windows (run on Windows)
npx electron-builder --win nsis --x64 --publish never

# macOS (run on Apple Silicon)
npx electron-builder --mac dmg --arm64 --publish never
```

Linux output goes to `dist/electron/`.

### Architecture note

The Electron shell can be cross-packaged, but the PyInstaller backend cannot be
reliably cross-compiled. Build the backend on the target architecture, or run
the whole build inside an emulated/container environment for that architecture:

- x86_64: a normal Linux x86_64 machine or `linux/amd64` container.
- arm64: an ARM64 machine/runner or `linux/arm64` container.

The `scripts/build_desktop.sh` helper checks that host and target architectures
match, builds the backend, then invokes electron-builder:

```bash
./scripts/build_desktop.sh x86_64
./scripts/build_desktop.sh arm64
```

## Local development

```bash
.venv-build/bin/python -m noetis serve --port 8902
```

Then open `http://127.0.0.1:8902/`.
