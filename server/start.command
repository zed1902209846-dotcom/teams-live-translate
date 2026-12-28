#!/bin/bash
# 双击即可启动本地识别 + 翻译服务（macOS）
set -e
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ ! -d ".venv" ]; then
  echo "[首次启动] 创建 Python 虚拟环境并安装依赖..."
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "已生成 server/.env。请先填入 DEEPSEEK_API_KEY，然后重新运行本脚本。"
  open -e .env 2>/dev/null || true
  exit 0
fi

exec .venv/bin/python server.py
