#!/usr/bin/env bash
# Use the project's installed dependencies from any working directory.
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${JOBSEEKER_PYTHON:-${PROJECT_DIR}/.venv/bin/python}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
    PYTHON_BIN="$(command -v python3)"
fi
exec "${PYTHON_BIN}" "${PROJECT_DIR}/run.py" "$@"
