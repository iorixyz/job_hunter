#!/usr/bin/env bash
#
# Alternative to launchd: install a crontab entry that runs the scan daily.
# launchd is preferred on macOS (cron does not run missed jobs after sleep),
# but cron is useful on Linux or when you explicitly want it.
#
#   ./scripts/install_cron.sh              # daily at 09:30
#   ./scripts/install_cron.sh --hour 8 --minute 15

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOUR=9
MINUTE=30

while [[ $# -gt 0 ]]; do
    case "$1" in
        --hour) HOUR="$2"; shift 2 ;;
        --minute) MINUTE="$2"; shift 2 ;;
        *) echo "未知参数: $1" >&2; exit 2 ;;
    esac
done

find_python() {
    local candidates=(
        "${JOBSEEKER_PYTHON:-}"
        "${PROJECT_DIR}/venv/bin/python3"
        "${HOME}/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3"
        "/usr/bin/python3"
        "/opt/homebrew/bin/python3"
        "/usr/local/bin/python3"
    )
    local candidate
    for candidate in "${candidates[@]}"; do
        [[ -n "${candidate}" && -x "${candidate}" ]] || continue
        "${candidate}" -c "import openpyxl" >/dev/null 2>&1 && { echo "${candidate}"; return 0; }
    done
    for candidate in "${candidates[@]}"; do
        [[ -n "${candidate}" && -x "${candidate}" ]] || continue
        echo "${candidate}"
        return 0
    done
    return 1
}

PYTHON_BIN="$(find_python || true)"
[[ -n "${PYTHON_BIN}" ]] || { echo "找不到可用的 python3（可用 JOBSEEKER_PYTHON 指定）" >&2; exit 1; }

mkdir -p "${PROJECT_DIR}/logs"
CRON_LINE="${MINUTE} ${HOUR} * * * cd ${PROJECT_DIR} && ${PYTHON_BIN} ${PROJECT_DIR}/run.py >> ${PROJECT_DIR}/logs/cron.log 2>&1"

# Replace any previous entry, then append the new one.
EXISTING="$(crontab -l 2>/dev/null || true)"
FILTERED="$(printf '%s\n' "${EXISTING}" | grep -vF "${PROJECT_DIR}/run.py" || true)"
{
    printf '%s\n' "${FILTERED}" | sed '/^$/d'
    printf '%s\n' "${CRON_LINE}"
} | crontab -

echo "已写入 crontab:"
echo "  ${CRON_LINE}"
echo
echo "查看: crontab -l"
echo "卸载: ${PROJECT_DIR}/scripts/uninstall_schedule.sh"
echo "注意: macOS 上合盖休眠期间 cron 不会补跑，推荐使用 install_schedule.sh (launchd)。"
