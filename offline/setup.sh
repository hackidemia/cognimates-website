#!/usr/bin/env bash
# Cognimates Offline setup.
#   bash setup.sh            Online: create .venv (Python 3.12), install pinned
#                            requirements, fetch pinned model files if missing.
#   bash setup.sh --offline  Use only the local uv cache and Hugging Face cache.
#                            Never downloads; fails if anything is missing.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

MODEL_ID="sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION="c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
PYTHON_VERSION="3.12"
VENV=".venv"
PY="$VENV/bin/python"

OFFLINE=0
for arg in "$@"; do
  case "$arg" in
    --offline) OFFLINE=1 ;;
    -h|--help) echo "usage: bash setup.sh [--offline]"; exit 0 ;;
    *) echo "setup.sh: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if ! command -v uv >/dev/null 2>&1; then
  echo "setup.sh: 'uv' is required (https://docs.astral.sh/uv/). Install it and re-run." >&2
  exit 1
fi

export HF_HUB_DISABLE_TELEMETRY=1
if [ "$OFFLINE" -eq 1 ]; then
  echo "==> Offline mode: cached Python, packages and model only"
  export UV_OFFLINE=1
  export UV_PYTHON_DOWNLOADS=never
  export HF_HUB_OFFLINE=1
  export TRANSFORMERS_OFFLINE=1
fi

if [ -e "$VENV" ]; then
  if [ ! -x "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)'; then
    echo "setup.sh: existing $VENV is not a Python $PYTHON_VERSION environment; remove it and re-run." >&2
    exit 1
  fi
  echo "==> Reusing $VENV"
else
  echo "==> Creating $VENV (Python $PYTHON_VERSION)"
  uv venv --python "$PYTHON_VERSION" "$VENV"
fi

# Linux x86_64: CPU-only torch wheels via uv's torch backend (uv >= 0.8).
# Elsewhere: plain PyPI.
TORCH_LOCAL=""
UV_TORCH_ARGS=()
if [ "$(uname -s)" = "Linux" ] && [ "$(uname -m)" = "x86_64" ]; then
  TORCH_LOCAL="cpu"
  UV_TORCH_ARGS=(--torch-backend=cpu)
fi

pins_satisfied() {
  TORCH_LOCAL="$TORCH_LOCAL" "$PY" - requirements.txt <<'PY'
import os
import re
import sys
from importlib import metadata

torch_local = os.environ.get("TORCH_LOCAL", "")
missing = []
with open(sys.argv[1], encoding="utf-8") as fh:
    for raw in fh:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)", line)
        if not m:
            missing.append(f"unsupported requirement line: {line}")
            continue
        name, want = m.group(1), m.group(2)
        if re.sub(r"[-_.]+", "-", name).lower() == "torch" and torch_local:
            want = f"{want}+{torch_local}"
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(f"{name} not installed")
            continue
        if have != want:
            missing.append(f"{name} {have} != {want}")
for item in missing:
    print(f"    {item}")
sys.exit(1 if missing else 0)
PY
}

if [ "$OFFLINE" -eq 1 ]; then
  echo "==> Checking $VENV for exact pinned requirements"
  if pins_satisfied; then
    echo "==> Pins match; running offline self-check before skipping install"
    if HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 "$PY" server.py --self-check; then
      echo "==> Environment already complete; skipped package resolution"
      echo "==> Setup complete. Start with: bash run.sh"
      exit 0
    fi
    echo "==> Self-check failed; reinstalling from local cache"
  else
    echo "==> Environment incomplete; installing from local cache"
  fi
fi

echo "==> Installing pinned requirements"
uv pip install --python "$PY" ${UV_TORCH_ARGS[@]+"${UV_TORCH_ARGS[@]}"} -r requirements.txt

if [ "$OFFLINE" -eq 0 ]; then
  echo "==> Fetching $MODEL_ID @ $MODEL_REVISION (already-cached files are not re-downloaded)"
  "$PY" - "$MODEL_ID" "$MODEL_REVISION" <<'PY'
import sys

from huggingface_hub import snapshot_download

repo_id, revision = sys.argv[1], sys.argv[2]
path = snapshot_download(
    repo_id=repo_id,
    revision=revision,
    allow_patterns=[
        "config.json",
        "model.safetensors",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.txt",
    ],
)
print(path)
PY
fi

echo "==> Offline self-check (local files only)"
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 "$PY" server.py --self-check

echo "==> Setup complete. Start with: bash run.sh"
