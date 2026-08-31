#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ ! -x .venv/bin/python ]]; then
  "$PYTHON_BIN" -m venv .venv
fi

if ! .venv/bin/python -c "import fastapi, httpx, uvicorn, x_claw" >/dev/null 2>&1; then
  .venv/bin/python -m pip install -e .
fi

if [[ ! -f config.toml ]]; then
  cp config.example.toml config.toml
  echo "已创建 config.toml，可在网页的‘管理’中查看当前配置。"
fi

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

HOST="${X_CLAW_HOST:-127.0.0.1}"
PORT="${X_CLAW_PORT:-8000}"
echo "x_claw 已启动：http://${HOST}:${PORT}"
exec .venv/bin/python -m x_claw --host "$HOST" --port "$PORT"
