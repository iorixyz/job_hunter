#!/usr/bin/env bash
#
# Remove the daily job scan from launchd (and, if present, from crontab).

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jobseeker.scan"
PLIST_DEST="${HOME}/Library/LaunchAgents/${LABEL}.plist"

if [[ -f "${PLIST_DEST}" ]]; then
    launchctl bootout "gui/${UID}/${LABEL}" >/dev/null 2>&1 || true
    rm -f "${PLIST_DEST}"
    echo "已卸载 launchd 任务并删除 ${PLIST_DEST}"
else
    echo "launchd 任务未安装"
fi

# Remove a matching crontab entry, if the cron option was used instead.
if crontab -l >/dev/null 2>&1; then
    if crontab -l 2>/dev/null | grep -qF "${PROJECT_DIR}/run.py"; then
        crontab -l 2>/dev/null | grep -vF "${PROJECT_DIR}/run.py" | crontab -
        echo "已移除 crontab 中的 job_seeker 任务"
    fi
fi
