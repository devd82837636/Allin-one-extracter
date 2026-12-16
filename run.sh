#!/usr/bin/env bash
# Local run helper: creates a venv, installs deps, starts the bot.
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -f .env ]; then
  echo "No .env found. Copying .env.example -> .env (fill BOT_TOKEN and ADMIN_IDS)."
  cp .env.example .env
  exit 1
fi

python3 -m venv .venv 2>/dev/null || true
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt

exec python -m bot
