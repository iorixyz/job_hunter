#!/usr/bin/env bash
#
# Install (or reinstall) the daily job scan as a macOS launchd agent.
#
#   ./scripts/install_schedule.sh              # daily at 09:30 local time
#   ./scripts/install_schedule.sh --hour 8 --minute 15
#   ./scripts/install_schedule.sh --run-now    # also trigger one scan immediately
#
# Re-running replaces the existing agent, so it is safe to call after changing
# config.json or moving the project directory.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jobseeker.scan"
PLIST_TEMPLATE="${PROJECT_DIR}/scripts/${LABEL}.plist.template"
AGENT_DIR="${HOME}/Library/LaunchAgents"
PLIST_DEST="${AGENT_DIR}/${LABEL}.plist"

HOUR=9
MINUTE=30
RUN_NOW=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --hour) HOUR="$2"; shift 2 ;;
        --minute) MINUTE="$2"; shift 2 ;;
        --run-now) RUN_NOW=1; shift ;;
        -h|--help)
            sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "未知参数: $1" >&2; exit 2 ;;
    esac
done

if [[ ! -f "${PLIST_TEMPLATE}" ]]; then
    echo "找不到模板: ${PLIST_TEMPLATE}" >&2
    exit 1
fi

# ---------------------------------------------------------------- interpreter
# Prefer an interpreter that can import openpyxl so the Excel report is written.
find_python() {
    local candidates=(
        "${JOBSEEKER_PYTHON:-}"
        "${PROJECT_DIR}/venv/bin/python3"
        "/usr/bin/python3"
        "/opt/homebrew/bin/python3"
        "/usr/local/bin/python3"
    )
    # Discovery helper for the bundled DSH runtime, if present.
    local bundled="${HOME}/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3"
    candidates+=("${bundled}")

    local candidate
    for candidate in "${candidates[@]}"; do
        [[ -n "${candidate}" && -x "${candidate}" ]] || continue
        if "${candidate}" -c "import openpyxl" >/dev/null 2>&1; then
            echo "${candidate}"
            return 0
        fi
    done
    # No interpreter has openpyxl: fall back to the first working one so the
    # HTML report still gets produced.
    for candidate in "${candidates[@]}"; do
        [[ -n "${candidate}" && -x "${candidate}" ]] || continue
        echo "${candidate}"
        return 0
    done
    return 1
}

PYTHON_BIN="$(find_python || true)"
if [[ -z "${PYTHON_BIN}" ]]; then
    echo "找不到可用的 python3，请用 JOBSEEKER_PYTHON=/path/to/python3 指定" >&2
    exit 1
fi

if ! "${PYTHON_BIN}" -c "import openpyxl" >/dev/null 2>&1; then
    echo "提示: ${PYTHON_BIN} 未安装 openpyxl，只会生成 HTML 报告。"
    echo "      安装: ${PYTHON_BIN} -m pip install openpyxl"
fi

echo "项目目录 : ${PROJECT_DIR}"
echo "解释器   : ${PYTHON_BIN}"
echo "计划时间 : 每天 ${HOUR}:$(printf '%02d' "${MINUTE}")"

# ------------------------------------------------------------------- generate
mkdir -p "${AGENT_DIR}" "${PROJECT_DIR}/logs"
MINUTE_PAD="$(printf '%02d' "${MINUTE}")"

sed \
    -e "s|__PYTHON__|${PYTHON_BIN}|g" \
    -e "s|__RUNPY__|${PROJECT_DIR}/run.py|g" \
    -e "s|__PROJECT__|${PROJECT_DIR}|g" \
    -e "s|__HOUR__|${HOUR}|g" \
    -e "s|__MINUTE_PAD__|${MINUTE_PAD}|g" \
    -e "s|__MINUTE__|${MINUTE}|g" \
    "${PLIST_TEMPLATE}" > "${PLIST_DEST}"

# --------------------------------------------------------------------- load
launchctl bootout "gui/${UID}/${LABEL}" >/dev/null 2>&1 || true
launchctl bootstrap "gui/${UID}" "${PLIST_DEST}"
launchctl enable "gui/${UID}/${LABEL}"

echo
echo "已安装: ${PLIST_DEST}"
launchctl print "gui/${UID}/${LABEL}" 2>/dev/null | grep -E "state|program|runs" | head -5 || true

if [[ "${RUN_NOW}" -eq 1 ]]; then
    echo
    echo "立即执行一次…"
    launchctl kickstart -p "gui/${UID}/${LABEL}"
fi

echo
echo "常用命令:"
echo "  立即跑一次 : launchctl kickstart -p gui/${UID}/${LABEL}"
echo "  查看状态   : launchctl print gui/${UID}/${LABEL}"
echo "  卸载       : ${PROJECT_DIR}/scripts/uninstall_schedule.sh"
echo "  运行日志   : tail -f ${PROJECT_DIR}/logs/scan.log"
