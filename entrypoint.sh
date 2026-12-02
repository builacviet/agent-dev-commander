#!/usr/bin/env bash

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/builacviet/agent-workflow.git}"
REPO_BRANCH="${REPO_BRANCH:-main}"
REPO_DIR="${REPO_DIR:-/workspace/agent-workflow}"

export GIT_TERMINAL_PROMPT=0

echo "[INIT] Agent Development Environment"

if [ ! -e "$REPO_DIR" ]; then
    echo "[INIT] Cloning repository..."

    git clone \
        --branch "$REPO_BRANCH" \
        "$REPO_URL" \
        "$REPO_DIR"

elif [ ! -d "$REPO_DIR/.git" ]; then
    echo "[ERROR] Workspace exists but is not a Git checkout."
    exit 1

else
    echo "[INIT] Existing repository found."
    echo "[INIT] Preserving current workspace."
fi

cd "$REPO_DIR"

echo "[INFO] Workspace: $(pwd)"
echo "[INFO] Branch: $(git branch --show-current)"
echo "[INFO] HEAD: $(git rev-parse HEAD)"

echo "[INFO] Tool versions:"
node --version
python3 --version
python -m pytest --version
python -m ruff --version
git --version
codex --version

echo "[READY] Development environment initialized."

# The registry is authoritative for duplicate prevention. Never start Remote
# with a missing or publicly accessible dispatch-state directory.
if [[ "$#" -eq 2 && "$1" == "desktop-commander" && "$2" == "remote" ]]; then
    dispatch_state="$HOME/.local/state/commander-dispatch"
    if [[ ! -d "$dispatch_state" || -L "$dispatch_state" ]] ||
        [[ "$(stat -c '%u:%g:%a' "$dispatch_state")" != "$(id -u):$(id -g):700" ]]; then
        echo "[ERROR] Invalid private dispatch-state volume; see monitor migration guide." >&2
        exit 1
    fi

    # Best-effort read-only monitor. Keep Remote as the foreground process and
    # preserve its stdin/signal behavior. Docker init reaps exited children;
    # container shutdown removes remaining processes. Monitor failure does not
    # stop Remote. Strip environment variables, but this is not a new sandbox.
    (
        cd /opt/commander-monitor
        exec env -i HOME="$HOME" PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 \
            python -m scripts.commander_monitor --container-bind
    ) </dev/null &
fi

exec "$@"
