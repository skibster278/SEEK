#!/usr/bin/env bash
# One-command launcher: creates a virtualenv, installs SEEK, then starts it.
#   ./seek.sh                 start (default backend from Settings, Claude by default)
#   ./seek.sh --backend offline   start without any model (demo / tool routing only)
#   ./seek.sh --open          also open the UI in your browser
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
if [ ! -d .venv ]; then
  echo "▸ creating virtualenv"; $PY -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
if [ ! -f .venv/.seek-installed ] || [ requirements.txt -nt .venv/.seek-installed ]; then
  echo "▸ installing dependencies"; pip install -q --upgrade pip; pip install -q -r requirements.txt
  echo "▸ installing Chromium for browser control"; python -m playwright install chromium || echo "  (browser install failed; browser tools will be unavailable)"
  touch .venv/.seek-installed
fi
exec python -m seek serve "$@"
