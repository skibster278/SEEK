#!/usr/bin/env bash
# Install a fine-tuned GGUF into Ollama as a SEEK backend model.
#
#   bash training/install_model.sh seek-gguf/unsloth.Q4_K_M.gguf seek-1 qwen3:4b
#
# The third argument is the Ollama model your fine-tune started from (same family and size).
# Its chat template and tool-calling format are copied, so SEEK's tools keep working.
set -euo pipefail
GGUF="${1:?path to .gguf}"; NAME="${2:-seek-1}"; BASE="${3:-qwen3:4b}"
command -v ollama >/dev/null || { echo "Install Ollama first: https://ollama.com"; exit 1; }
[ -f "$GGUF" ] || { echo "No such file: $GGUF"; exit 1; }
GGUF="$(cd "$(dirname "$GGUF")" && pwd)/$(basename "$GGUF")"
ollama pull "$BASE"
MF="$(mktemp)"
ollama show "$BASE" --modelfile | grep -v '^#' | sed "s|^FROM .*|FROM $GGUF|" > "$MF"
grep -q "^FROM $GGUF" "$MF" || { echo "Could not rewrite the Modelfile from $BASE"; exit 1; }
ollama create "$NAME" -f "$MF"
rm -f "$MF"
echo "Installed '$NAME'. In SEEK: Settings -> Ollama model = $NAME (and choose the Ollama backend)."
echo "Compare it with the base:  python -m seek practice --backend ollama -n 50 --seed 1"
