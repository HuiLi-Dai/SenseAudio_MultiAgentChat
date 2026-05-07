#!/usr/bin/env bash
# Wrapper: 用 venv 内的 python 运行 CLI
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PY="$SCRIPT_DIR/.venv/bin/python3"
if [ ! -x "$VENV_PY" ]; then
    echo "[run.sh][error] venv 不存在: 请先 bash $SCRIPT_DIR/install.sh"
    exit 1
fi
exec "$VENV_PY" "$SCRIPT_DIR/scripts/agent_chat.py" "$@"
