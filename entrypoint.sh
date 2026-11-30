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

exec "$@"