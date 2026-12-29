#!/usr/bin/env bash
set -euo pipefail

# Safe CI/CD-style deploy script for remote-terminal-telegram.
# Preserves state.json and all active tgorch_* tmux sessions across restarts.
# Never modifies .env or BOT_TOKEN.

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SESSION_NAME="tg-orchestrator"
STATE_FILE="${PROJECT_DIR}/state.json"
BACKUP_DIR="${PROJECT_DIR}/backups"
LOG_FILE="/tmp/tgorch-deploy.log"
SKIP_TESTS=0
DRY_RUN=0

for arg in "$@"; do
  case "$arg" in
    --skip-tests) SKIP_TESTS=1 ;;
    --dry-run) DRY_RUN=1 ;;
    -h|--help)
      echo "Usage: scripts/deploy.sh [--skip-tests] [--dry-run]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

cd "$PROJECT_DIR"

if [[ ! -x ".venv/bin/tg-orchestrator" ]]; then
  echo "ERROR: .venv/bin/tg-orchestrator not found. Run ./scripts/setup.sh first." >&2
  exit 1
fi

echo "[1/5] Compile check..."
.venv/bin/python -m compileall -q src tests

if [[ "$SKIP_TESTS" -eq 0 ]]; then
  echo "[2/5] Running test suite..."
  .venv/bin/pytest -q
else
  echo "[2/5] Skipping tests (--skip-tests)"
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[DRY-RUN] Validation passed. No backup, stop, or restart performed."
  exit 0
fi

echo "[3/5] Backing up state.json..."
mkdir -p "$BACKUP_DIR"
BACKUP_PATH=""
if [[ -f "$STATE_FILE" ]]; then
  ts="$(date +%Y%m%d-%H%M%S)"
  BACKUP_PATH="${BACKUP_DIR}/state-${ts}.json"
  cp -p "$STATE_FILE" "$BACKUP_PATH"
  ls -1t "${BACKUP_DIR}"/state-*.json 2>/dev/null | tail -n +11 | xargs -r rm -f --
  echo "  Saved backup: ${BACKUP_PATH}"
else
  echo "  No existing state.json to back up."
fi

echo "[4/5] Restarting '${SESSION_NAME}' (leaving tgorch_* sessions untouched)..."
if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
  tmux kill-session -t "$SESSION_NAME"
  sleep 0.3
fi
: > "$LOG_FILE"
tmux new-session -d -s "$SESSION_NAME" -c "$PROJECT_DIR" ". .venv/bin/activate && tg-orchestrator > ${LOG_FILE} 2>&1"

echo "[5/5] Verifying startup health..."
healthy=0
for _ in $(seq 1 12); do
  sleep 1
  if ! tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
    break
  fi
  if grep -q "Application started" "$LOG_FILE" 2>/dev/null; then
    healthy=1
    break
  fi
done

if [[ "$healthy" -eq 1 ]]; then
  echo "SUCCESS: '${SESSION_NAME}' is running and connected."
  grep -E "Starting polling|Registered|Loaded [0-9]+ topic|Bot started|Application started|WARNING|ERROR" "$LOG_FILE" | tail -n 10 || true
  exit 0
fi

echo "FAILED: '${SESSION_NAME}' did not reach 'Application started'." >&2
if [[ -n "$BACKUP_PATH" && -f "$BACKUP_PATH" ]]; then
  if [[ ! -s "$STATE_FILE" ]] || ! cmp -s "$STATE_FILE" "$BACKUP_PATH"; then
    cp -p "$BACKUP_PATH" "$STATE_FILE"
    echo "Restored state.json from backup: ${BACKUP_PATH}" >&2
  fi
fi
echo "Recent startup log (${LOG_FILE}):" >&2
tail -n 30 "$LOG_FILE" >&2 || true
exit 1
