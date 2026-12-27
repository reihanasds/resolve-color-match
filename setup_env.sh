#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "=== Resolve Color Match — macOS/Linux Environment Setup ==="

if [[ ! -f "vendor/lut-match/python/pyproject.toml" ]]; then
  echo "[1/4] Fetching vendor/lut-match submodule..."
  git submodule update --init --recursive || git clone --depth 1 https://github.com/Lumonopolis/lut-match.git vendor/lut-match
fi

echo "[2/4] Creating .venv..."
python3 -m venv .venv

echo "[3/4] Installing lut-match and dependencies..."
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e ./vendor/lut-match/python

echo "[4/4] Running automated tests..."
./.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v

echo ""
echo "[OK] Setup complete!"
echo "- Launch local dashboard    : ./.venv/bin/python dashboard/server.py"
echo "- Install to Resolve Studio : ./.venv/bin/python install_to_resolve.py"
