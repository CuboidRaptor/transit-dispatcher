#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 was not found. Install Python 3.10 or newer and try again." >&2
    exit 1
fi
if ! command -v npm >/dev/null 2>&1; then
    echo "npm was not found. Install Node.js 18 or newer and try again." >&2
    exit 1
fi

venv_dir="$project_root/backend/.venv"
venv_python="$venv_dir/bin/python"
if [[ ! -x "$venv_python" ]]; then
    echo "Creating the backend virtual environment..."
    if ! python3 -m venv "$venv_dir"; then
        echo "Could not create the Python virtual environment." >&2
        exit 1
    fi
fi

echo "Installing backend dependencies..."
if ! "$venv_python" -m pip install -r "$project_root/backend/requirements.txt"; then
    echo "Could not install backend dependencies." >&2
    exit 1
fi

echo "Installing root development dependencies..."
if ! npm --prefix "$project_root" install; then
    echo "Could not install root npm dependencies." >&2
    exit 1
fi

echo "Installing frontend dependencies..."
if ! npm --prefix "$project_root/frontend" install; then
    echo "Could not install frontend dependencies." >&2
    exit 1
fi

echo ""
echo "Setup is complete. Start the app with: npm run dev"
