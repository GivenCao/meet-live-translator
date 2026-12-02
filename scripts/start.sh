#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${PROJECT_DIR}"

if [ ! -f ".env" ]; then
  echo "[Meet Translator] 未检测到 .env，可在 Web 界面顶部直接输入 GEMINI_API_KEY，或复制 .env.example 为 .env。"
fi

exec "${PROJECT_DIR}/.venv/bin/meet-translator" serve "$@"
