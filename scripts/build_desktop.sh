#!/usr/bin/env bash
set -euo pipefail

target="${1:-$(uname -m)}"
case "$target" in
  x86_64|amd64) target=x86_64; eb_arch=x64 ;;
  aarch64|arm64) target=arm64; eb_arch=arm64 ;;
  *) echo "Unsupported architecture: $target" >&2; exit 2 ;;
esac

host="$(uname -m)"
case "$host" in
  x86_64|amd64) host=x86_64 ;;
  aarch64|arm64) host=arm64 ;;
esac

if [ "$host" != "$target" ]; then
  echo "Build the backend on the target architecture." >&2
  echo "Host is $host, requested $target. Use an ARM runner or an emulated container." >&2
  exit 1
fi

if [ ! -x .venv-build/bin/python ]; then
  python3 -m venv .venv-build
  .venv-build/bin/pip install -U pip
  .venv-build/bin/pip install -e . pyinstaller
fi
if [ ! -d node_modules ]; then
  npm ci
fi

PYTHON=.venv-build/bin/python .venv-build/bin/python scripts/build_backend.py
npx electron-builder --linux AppImage "--$eb_arch" --publish never

echo "Built for $target. Artifacts are in dist/electron/."
