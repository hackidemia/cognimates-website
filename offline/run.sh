#!/usr/bin/env bash
# Start Cognimates Offline on http://127.0.0.1:8787/ . Never contacts the network.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1

if [ ! -x .venv/bin/python ]; then
  echo "run.sh: .venv not found. Run 'bash setup.sh' first." >&2
  exit 1
fi

exec .venv/bin/python server.py
