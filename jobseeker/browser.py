"""Headless-browser rendering for career sites that build their pages in JS.

Most of the sources in this project serve plain HTML or a JSON API, and the
stdlib client is enough. A few do not: TE Connectivity redirects every posting
to ``...-en_US/`` and returns a shell whose title, body and publish date are all
filled in by JavaScript. Scraping those with ``urllib`` yields postings with a
slug for a title, no description and no date — worse than not having them, since
they would never age out and would be scored on the title alone.

The renderer here shells out to a **system** Chrome/Chromium rather than adding
a Python dependency: the project's whole point is that an unattended scan needs
nothing but the standard library plus ``openpyxl``. Chrome is present on most
machines, and ``--dump-dom`` after a virtual time budget is enough for pages
that render from an embedded API response.

Trade-offs, recorded because they are easy to forget:

* ``--no-sandbox`` is passed when the OS sandbox cannot initialise (Chrome
  aborts with "sandbox initialization failed" inside the agent sandbox). It is
  only used for reading public job pages.
* Rendering costs seconds per page, so detail pages are still cached in
  ``state.json`` by the scraper — a daily scan only renders genuinely new
  postings.
* The profile directory lives inside the workspace: Chrome writes cookies and
  crash metadata on start, and the project must not depend on writing to
  ``~/Library``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, Optional

#: Chrome refuses to render with a cold profile when the page exceeds this.
DEFAULT_VIRTUAL_TIME_MS = 8000

_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
)


def find_chrome(explicit: str = "") -> str:
    """Locate a Chromium-family browser. Empty string means "not available"."""
    if explicit and explicit not in ("auto", "on", "off"):
        return explicit if os.path.exists(explicit) else ""
    override = os.environ.get("JOBSEEKER_CHROME", "")
    if override and os.path.exists(override):
        return override
    for path in _CANDIDATES:
        if os.path.exists(path):
            return path
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return ""


class BrowserRenderer:
    """Render a URL to DOM with a system Chrome. Safe to construct when absent."""

    def __init__(
        self,
        chrome: str = "auto",
        timeout: int = 60,
        virtual_time_ms: int = DEFAULT_VIRTUAL_TIME_MS,
        profile_dir: str = "",
        logger: Optional[logging.Logger] = None,
    ):
        self.log = logger or logging.getLogger("jobseeker")
        self.requested = chrome
        self.path = "" if (chrome or "").lower() == "off" else find_chrome(chrome or "auto")
        self.timeout = max(10, int(timeout))
        self.virtual_time_ms = max(1000, int(virtual_time_ms))
        self.profile_dir = profile_dir or os.path.join(os.getcwd(), "output", ".chrome-profile")
        self._cache: Dict[str, str] = {}

    @property
    def available(self) -> bool:
        return bool(self.path)

    def unavailable_reason(self) -> str:
        if self.requested.lower() == "off":
            return "http.browser = off"
        return "未找到 Chrome/Chromium（可设 http.browser 或 JOBSEEKER_CHROME 指定路径）"

    # ------------------------------------------------------------------ render
    def render(self, url: str) -> Optional[str]:
        """Return the rendered DOM, or None when unavailable/failed."""
        if not self.available:
            return None
        if url in self._cache:
            return self._cache[url]
        os.makedirs(self.profile_dir, exist_ok=True)
        # Chrome holds a single-instance lock on its profile directory, so four
        # workers sharing one profile means three of them refuse to start
        # ("profile appears to be in use") — observed as 3/240 detail successes.
        profile = tempfile.mkdtemp(prefix="render-", dir=self.profile_dir)
        cmd = [
            self.path,
            "--headless=new",
            "--disable-gpu",
            "--disable-crash-reporter",
            "--disable-features=Translate,MediaRouter",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile}",
            f"--virtual-time-budget={self.virtual_time_ms}",
            "--dump-dom",
            url,
        ]
        html = self._run(cmd)
        if not html:
            # The agent's own sandbox blocks Chrome's sandbox initialisation
            # ("sandbox initialization failed"); retrying without it is the only
            # way to render here, and these are read-only public pages.
            html = self._run(cmd[:2] + ["--no-sandbox"] + cmd[2:])
        shutil.rmtree(profile, ignore_errors=True)
        if html:
            self._cache[url] = html
        return html

    def _run(self, cmd) -> Optional[str]:
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            self.log.debug("render timeout: %s", cmd[-1])
            return None
        except OSError as exc:
            self.log.debug("render failed to start: %s", exc)
            return None
        if proc.returncode != 0 and not proc.stdout:
            self.log.debug("render exit %s: %s", proc.returncode, proc.stderr[-200:].decode("utf-8", "replace"))
            return None
        html = proc.stdout.decode("utf-8", "replace")
        # A successful dump of an empty page is still useless.
        return html if len(html) > 500 else None

    # ------------------------------------------------------------------- utils
    @staticmethod
    def cache_key(url: str) -> str:
        return hashlib.sha1(url.encode("utf-8", "ignore")).hexdigest()[:16]


def renderer_from_config(cfg, logger=None) -> BrowserRenderer:
    """Build a renderer from ``Config.http`` (never raises)."""
    return BrowserRenderer(
        chrome=getattr(cfg, "browser", "auto") or "auto",
        timeout=getattr(cfg, "browser_timeout", 60),
        logger=logger,
    )


def html_to_text(html: str) -> str:
    """Visible text of a rendered DOM, with scripts/styles/entities removed."""
    import html as _html
    import re as _re

    text = _re.sub(r"<script.*?</script>|<style.*?</style>", " ", html or "", flags=_re.S | _re.I)
    text = _re.sub(r"<[^>]+>", " ", text)
    text = _html.unescape(text)
    return _re.sub(r"\s+", " ", text).strip()
