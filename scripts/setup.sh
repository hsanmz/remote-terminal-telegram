#!/usr/bin/env bash
set -euo pipefail

# Interactive 2-minute setup wizard for remote-terminal-telegram.

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

echo "=== Remote Terminal Telegram Setup ==="
echo ""

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required (3.11+)." >&2
  exit 1
fi

if ! command -v tmux >/dev/null 2>&1; then
  echo "ERROR: tmux is required. Install with: sudo apt install tmux" >&2
  exit 1
fi

echo "[1/3] Creating virtual environment and installing package..."
if [[ ! -d ".venv" ]]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/pip install -e ".[dev]" -q

echo "[2/3] Detecting optional AI CLIs..."
detect_bin() {
  local name="$1"
  if command -v "$name" >/dev/null 2>&1; then
    command -v "$name"
  else
    echo "$name"
  fi
}
AGY_DETECTED="$(detect_bin agy)"
CODEX_DETECTED="$(detect_bin codex)"
OPENCODE_DETECTED="$(detect_bin opencode)"
echo "  agy:      ${AGY_DETECTED}"
echo "  codex:    ${CODEX_DETECTED}"
echo "  opencode: ${OPENCODE_DETECTED}"
echo ""

echo "[3/3] Configuring .env..."
if [[ -f ".env" ]]; then
  read -r -p ".env already exists. Overwrite it? [y/N]: " overwrite
  if [[ "${overwrite,,}" != "y" ]]; then
    echo "Keeping existing .env. Done!"
    echo "Start the bot with: .venv/bin/tg-orchestrator  (or ./scripts/deploy.sh)"
    exit 0
  fi
fi

read -r -p "BOT_TOKEN (from @BotFather): " BOT_TOKEN
while [[ -z "$BOT_TOKEN" ]]; do
  read -r -p "BOT_TOKEN cannot be empty. Enter BOT_TOKEN: " BOT_TOKEN
done

read -r -p "ALLOWED_USER_ID (your numeric Telegram user ID): " ALLOWED_USER_ID
while [[ ! "$ALLOWED_USER_ID" =~ ^[0-9]+$ ]]; do
  read -r -p "Enter a valid numeric ALLOWED_USER_ID: " ALLOWED_USER_ID
done

read -r -p "ALLOWED_CHAT_ID (your Forum supergroup ID, e.g. -100...): " ALLOWED_CHAT_ID
while [[ ! "$ALLOWED_CHAT_ID" =~ ^-?[0-9]+$ ]]; do
  read -r -p "Enter a valid numeric ALLOWED_CHAT_ID: " ALLOWED_CHAT_ID
done

read -r -p "ALLOWED_PROJECT_ROOTS [default: ${HOME}]: " ALLOWED_PROJECT_ROOTS
ALLOWED_PROJECT_ROOTS="${ALLOWED_PROJECT_ROOTS:-$HOME}"

read -r -p "HEALTHCHECK_URL (optional, leave blank to skip): " HEALTHCHECK_URL

cat > .env <<EOF
BOT_TOKEN=${BOT_TOKEN}
ALLOWED_USER_ID=${ALLOWED_USER_ID}
ALLOWED_CHAT_ID=${ALLOWED_CHAT_ID}
ALLOWED_PROJECT_ROOTS=${ALLOWED_PROJECT_ROOTS}
AGY_BIN=${AGY_DETECTED}
CODEX_BIN=${CODEX_DETECTED}
OPENCODE_BIN=${OPENCODE_DETECTED}
STATE_FILE=state.json
TMUX_PREFIX=tgorch
OUTPUT_MAX_CHARS=3500
CAPTURE_LINES=200
HEARTBEAT_INTERVAL_SECONDS=30
STALL_WARNING_SECONDS=300
HEALTHCHECK_URL=${HEALTHCHECK_URL}
HEALTHCHECK_INTERVAL_SECONDS=60
EOF
chmod 600 .env

echo ""
echo "Setup complete! (.env saved with chmod 600)"
echo "Run in foreground:  .venv/bin/tg-orchestrator"
echo "Run via tmux:       ./scripts/deploy.sh"
