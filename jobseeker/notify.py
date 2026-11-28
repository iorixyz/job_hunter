"""Push a summary after each scan.

The scan otherwise writes its reports silently, so a new strong match is only
noticed if you remember to open ``jobs.html``. This module pushes the shortlist
to the places you already look: a desktop notification (macOS or Windows, no
setup required) and, optionally, email.

Desktop delivery is platform-specific:

* **macOS** — ``osascript -e 'display notification …'``.
* **Windows** — a WinRT toast raised from PowerShell. The script is passed as a
  base64 ``-EncodedCommand`` (UTF-16LE) so that quotes and non-ASCII text in job
  titles cannot break the command line.

Notification failures are always swallowed — a missing GUI session or a bad SMTP
password must never fail a scan.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3}
DEFAULT_TITLE = "岗位扫描"


@dataclass
class NotifyConfig:
    enabled: bool = True
    #: Desktop notification (macOS banner or Windows toast).
    desktop: bool = True
    sound: str = "Glass"
    min_grade: str = "B"          # highlight A and B only
    max_items: int = 5
    only_new: bool = True         # only jobs first seen in this run

    # Optional email delivery.
    email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password_env: str = "JOBSEEKER_SMTP_PASSWORD"
    smtp_password_file: str = "secrets.json"
    use_tls: bool = True
    mail_from: str = ""
    mail_to: List[str] = field(default_factory=list)


def select_highlights(
    jobs: Sequence,
    min_grade: str = "B",
    only_new: bool = True,
    limit: int = 5,
) -> List:
    """Pick the jobs worth interrupting the user for."""
    ceiling = GRADE_ORDER.get(min_grade.upper(), 1)
    picked = [
        job
        for job in jobs
        if GRADE_ORDER.get(job.match_grade, 9) <= ceiling
    ]
    if only_new:
        fresh = [job for job in picked if getattr(job, "matched_this_run", False)]
        # Fall back to the whole shortlist rather than saying nothing at all;
        # an empty notification is indistinguishable from a broken one.
        picked = fresh or picked
    return sorted(picked, key=lambda j: (GRADE_ORDER.get(j.match_grade, 9), -j.match_score))[:limit]


def build_summary(jobs: Sequence, limit: int = 5) -> str:
    """One-line-per-job text used for both notification channels."""
    lines = []
    for job in jobs[:limit]:
        lines.append(f"[{job.match_score}{job.match_grade}] {job.company} · {job.title[:44]}")
    return "\n".join(lines)


def notify(
    highlights: Sequence,
    *,
    total: int = 0,
    new_count: int = 0,
    report_path: str = "",
    config: Optional[NotifyConfig] = None,
    logger: Optional[logging.Logger] = None,
) -> Dict[str, str]:
    """Send the summary. Returns a channel -> result map; never raises."""
    config = config or NotifyConfig()
    results: Dict[str, str] = {}
    if not config.enabled or not highlights:
        return results

    body = build_summary(highlights, config.max_items)
    headline = f"{len(highlights)} 个值得关注的岗位"
    if new_count:
        headline += f"（本次新增 {new_count}）"

    if config.desktop:
        results["desktop"] = _send_desktop(headline, body, config, logger)
    if config.email_enabled:
        results["email"] = _send_email(headline, body, highlights, report_path, config, logger)
    return results


# --------------------------------------------------------------------------
# Desktop notifications
# --------------------------------------------------------------------------


def _send_desktop(
    headline: str,
    body: str,
    config: NotifyConfig,
    logger: Optional[logging.Logger],
) -> str:
    """Deliver via the platform's native desktop notification."""
    if sys.platform == "win32":
        return _send_windows(headline, body, logger)
    if sys.platform == "darwin":
        return _send_macos(headline, body, config, logger)
    return "skipped: 该平台没有桌面通知实现"


def _osa_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _send_macos(
    headline: str,
    body: str,
    config: NotifyConfig,
    logger: Optional[logging.Logger],
) -> str:
    # Notification bodies are truncated by the OS; keep it to a few lines.
    text = "\n".join(body.split("\n")[:4])
    script = (
        f'display notification "{_osa_escape(text)}" '
        f'with title "{_osa_escape(DEFAULT_TITLE)}" '
        f'subtitle "{_osa_escape(headline)}"'
    )
    if config.sound:
        script += f' sound name "{_osa_escape(config.sound)}"'
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if logger:
            logger.debug("macOS 通知发送失败: %s", exc)
        return f"failed: {exc}"

    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()[:120]
        if logger:
            logger.debug("macOS 通知返回 %s: %s", proc.returncode, detail)
        return f"failed: {detail}"
    if logger:
        logger.info("已发送 macOS 通知: %s", headline)
    return "sent"


# --------------------------------------------------------------------------
# Email
# --------------------------------------------------------------------------


def _resolve_password(config: NotifyConfig, project_root: str, logger=None) -> str:
    value = os.environ.get(config.smtp_password_env, "").strip()
    if value:
        return value
    path = config.smtp_password_file
    if path and not os.path.isabs(path):
        path = os.path.join(project_root, path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            for key in ("smtp_password", "password"):
                if data.get(key):
                    return str(data[key]).strip()
            smtp = data.get("smtp")
            if isinstance(smtp, dict) and smtp.get("password"):
                return str(smtp["password"]).strip()
        except (OSError, json.JSONDecodeError) as exc:
            if logger:
                logger.debug("读取 SMTP 密码失败: %s", exc)
    return ""


def _send_email(
    headline: str,
    body: str,
    highlights: Sequence,
    report_path: str,
    config: NotifyConfig,
    logger: Optional[logging.Logger],
) -> str:
    import smtplib
    from email.message import EmailMessage

    if not config.smtp_host or not config.mail_to:
        return "skipped: 未配置 smtp_host / mail_to"

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    password = _resolve_password(config, project_root, logger)
    sender = config.mail_from or config.smtp_user

    rows = "\n".join(
        f"{j.match_score:>3} {j.match_grade}  {j.company:<8} {j.title}\n        {j.url}"
        for j in highlights
    )
    message = EmailMessage()
    message["Subject"] = f"[岗位扫描] {headline}"
    message["From"] = sender
    message["To"] = ", ".join(config.mail_to)
    message.set_content(
        f"{headline}\n\n{body}\n\n{rows}\n\n"
        + (f"完整报告: {report_path}\n" if report_path else "")
        + "\n（由 job_seeker 自动发送）"
    )

    try:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=30) as server:
            if config.use_tls:
                server.starttls()
            if config.smtp_user and password:
                server.login(config.smtp_user, password)
            server.send_message(message)
    except Exception as exc:  # noqa: BLE001 - notification must never break a scan
        if logger:
            logger.warning("邮件发送失败: %s", exc)
        return f"failed: {exc}"

    if logger:
        logger.info("已发送邮件到 %s", ", ".join(config.mail_to))
    return "sent"


# --------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------

# WinRT's toast API is reachable from PowerShell 5+ without extra modules. The
# script is handed over as -EncodedCommand (base64 UTF-16LE) so that job titles
# containing quotes, ampersands or CJK text cannot break out of the command line.
_WINDOWS_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
    [Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $template.GetElementsByTagName('text')
$texts.Item(0).AppendChild($template.CreateTextNode($Title)) | Out-Null
$texts.Item(1).AppendChild($template.CreateTextNode($Body)) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($template)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($AppId).Show($toast)
"""


def _powershell_encoded(script: str) -> str:
    """Base64/UTF-16LE encode a script for ``powershell -EncodedCommand``."""
    import base64

    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _send_windows(
    headline: str,
    body: str,
    logger: Optional[logging.Logger],
) -> str:
    text = "\n".join(body.split("\n")[:3])
    script = (
        f"$Title = {_ps_literal(headline)}\n"
        f"$Body = {_ps_literal(text)}\n"
        f"$AppId = {_ps_literal(DEFAULT_TITLE)}\n"
        + _WINDOWS_TOAST
    )

    for shell in ("powershell", "pwsh"):
        if not shutil.which(shell):
            continue
        try:
            proc = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive",
                 "-EncodedCommand", _powershell_encoded(script)],
                capture_output=True, text=True, timeout=25,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            if logger:
                logger.debug("Windows 通知发送失败 (%s): %s", shell, exc)
            return f"failed: {exc}"

        if proc.returncode == 0:
            if logger:
                logger.info("已发送 Windows 通知: %s", headline)
            return "sent"
        detail = (proc.stderr or proc.stdout or "").strip()[:160]
        if logger:
            logger.debug("Windows 通知返回 %s (%s): %s", proc.returncode, shell, detail)
        last = f"failed: {detail}"
    else:
        last = "failed: 未找到 powershell"

    return last


def _ps_literal(value: str) -> str:
    """A single-quoted PowerShell string literal ('' escapes a quote)."""
    return "'" + str(value).replace("'", "''") + "'"
