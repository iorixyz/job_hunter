"""Shared scraper plumbing."""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..config import Config
from ..http import HttpClient
from ..models import Job


@dataclass
class ScrapeResult:
    """Outcome of one source scan.

    ``ok`` drives the expiry logic: a source that failed is never allowed to
    delete stored jobs, so a transient outage cannot wipe the report.

    ``partial`` means the scan was cut short by its time budget. Partial results
    may add and refresh jobs, but must never delist any — a half-finished scan
    has not seen the whole listing.
    """

    source: str
    jobs: List[Job] = field(default_factory=list)
    ok: bool = False
    error: str = ""
    scanned: int = 0
    pages: int = 0
    partial: bool = False
    notes: List[str] = field(default_factory=list)

    def add_note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


class BaseScraper:
    source = "base"
    label = "Base"

    def __init__(
        self,
        config: Config,
        http: HttpClient,
        logger: logging.Logger,
        known_jobs: Optional[Dict[str, Job]] = None,
    ):
        self.config = config
        self.http = http
        self.log = logger
        self.cfg = config.source_cfg(self.source)
        # Jobs carried over from the previous run, keyed by <source>:<job_id>.
        # Scrapers use this to skip expensive detail requests for unchanged
        # postings (critical for Meta, which rate-limits aggressively).
        self.known_jobs: Dict[str, Job] = known_jobs or {}
        self._tls = threading.local()
        # Exposed so the pipeline can recover partial results if this scan is
        # abandoned by its wall-clock watchdog.
        self.result: Optional[ScrapeResult] = None
        self._renderer = None

    def cached_job(self, job_id: str) -> Optional[Job]:
        return self.known_jobs.get(f"{self.source}:{job_id}")

    @property
    def renderer(self):
        """Headless renderer for JS-built career sites (None when unavailable)."""
        if self._renderer is None:
            from ..browser import renderer_from_config

            self._renderer = renderer_from_config(self.config.http, self.log)
        return self._renderer

    def http_for_thread(self) -> HttpClient:
        """Per-thread client so concurrent detail fetches never share cookies."""
        client = getattr(self._tls, "http", None)
        if client is None:
            client = self.http.clone()
            self._tls.http = client
        return client

    # Bump when the detail parser starts extracting *more* than it used to, so
    # previously cached bodies are re-fetched instead of silently staying thin.
    detail_version = "1"

    def needs_detail(self, job_id: str) -> bool:
        """True when the full posting body still has to be fetched.

        Details are cached in ``state.json`` across runs, so a daily scan only
        pays for genuinely new postings — this is what keeps request volume low
        enough to stay under the career sites' rate limits.
        """
        cached = self.cached_job(job_id)
        if cached is None:
            return True
        extra = cached.extra or {}
        if not extra.get("detail_fetched"):
            return True
        # A successful HTTP response can still contain only a truncated
        # teaser. Scoring marks these explicitly; don't cache them forever.
        if (extra.get("jd_information") or {}).get("status") == "needs_jd":
            return True
        return str(extra.get("detail_version", "")) != str(self.detail_version)

    def enrich_many(
        self,
        jobs: List[Job],
        fetch,
        max_workers: int = 4,
        deadline: float = 240.0,
        label: str = "",
    ) -> int:
        """Run ``fetch(http, job)`` for each job concurrently, bounded by a deadline.

        Career sites occasionally accept a connection and then stall for many
        minutes (Apple does this under load), and a socket timeout does not
        always fire. The work therefore runs on *daemon* threads and is
        abandoned once ``deadline`` seconds elapse, so a scan always finishes;
        whatever was not fetched keeps its summary text and is retried on the
        next run.
        """
        import queue
        import threading
        import time

        if not jobs:
            return 0
        workers = max(1, min(max_workers, len(jobs)))
        name = label or self.label
        work: "queue.Queue[Job]" = queue.Queue()
        for job in jobs:
            work.put(job)
        stop = threading.Event()
        counter = {"done": 0, "failed": 0}
        lock = threading.Lock()

        def worker() -> None:
            while not stop.is_set():
                try:
                    job = work.get_nowait()
                except queue.Empty:
                    return
                if stop.is_set():
                    return
                try:
                    fetch(self.http_for_thread(), job)
                    with lock:
                        counter["done"] += 1
                except Exception as exc:  # noqa: BLE001 - a failed detail must not abort the scan
                    with lock:
                        counter["failed"] += 1
                    self.log.debug("%s 详情抓取失败 %s: %s", name, job.job_id, exc)
                finally:
                    work.task_done()

        threads = [threading.Thread(target=worker, name=f"{name}-detail-{i}", daemon=True) for i in range(workers)]
        for thread in threads:
            thread.start()

        # Join (rather than poll the queue) so a worker that has already taken
        # its item still counts as in-flight, and the totals below are accurate.
        deadline_at = time.time() + deadline
        last_report = 0
        for thread in threads:
            remaining = deadline_at - time.time()
            if remaining <= 0:
                break
            thread.join(remaining)
            done = counter["done"] + counter["failed"]
            if done // 10 > last_report:
                last_report = done // 10
                self.log.info("%s 详情进度 %d/%d", name, done, len(jobs))

        abandoned = work.qsize()
        stop.set()
        if abandoned:
            self.log.warning(
                "%s 详情抓取达到 %.0fs 时间预算，剩余 %d 条将在下次运行重试（本次保留摘要）",
                name, deadline, abandoned,
            )
        self.log.info(
            "%s 详情完成 %d/%d（失败 %d，跳过 %d）",
            name, counter["done"], len(jobs), counter["failed"], abandoned,
        )
        return counter["done"]

    # ------------------------------------------------------------------ API
    def new_result(self) -> ScrapeResult:
        """Create and expose this scan's result object."""
        self.result = ScrapeResult(source=self.source)
        return self.result

    def scrape(self) -> ScrapeResult:  # pragma: no cover - abstract
        raise NotImplementedError

    # -------------------------------------------------------------- helpers
    @property
    def lookback_days(self) -> int:
        """Per-source display window for the "new" tier."""
        return self.config.source_lookback(self.source)

    @property
    def fetch_days(self) -> int:
        """How far back to collect.

        Scrapers must collect the *widest* window shown anywhere, not just the
        14-day "new" tier — otherwise long-open senior roles can never reach the
        report (see Config.fetch_days).
        """
        return self.config.fetch_days

    def cutoff_date(self) -> _dt.date:
        """Oldest posting date worth collecting."""
        return _dt.date.today() - _dt.timedelta(days=self.fetch_days)

    def is_fresh(self, posted: Optional[_dt.date]) -> bool:
        """True when a date falls in the source's "new" display window."""
        if posted is None:
            return True  # unknown date -> keep, caller decides
        return posted >= _dt.date.today() - _dt.timedelta(days=self.lookback_days)


# --------------------------------------------------------------------------
# Embedded-JSON extraction helpers (Apple hydrates a Remix router blob, Google
# ships AF_initDataCallback arrays). Both need tolerant scanning rather than a
# real DOM.
# --------------------------------------------------------------------------

def extract_balanced(text: str, start: int, open_ch: str = "[", close_ch: str = "]") -> Optional[str]:
    """Return the balanced ``open_ch..close_ch`` slice starting at ``start``.

    String literals and escapes are respected so brackets inside JSON strings
    do not confuse the depth counter.
    """
    if start < 0 or start >= len(text) or text[start] != open_ch:
        return None
    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return None


def parse_json_after(text: str, marker: str, open_ch: str = "[", close_ch: str = "]") -> Any:
    """Find ``marker`` then decode the first balanced JSON value after it."""
    pos = text.find(marker)
    if pos < 0:
        return None
    start = text.find(open_ch, pos + len(marker))
    if start < 0:
        return None
    chunk = extract_balanced(text, start, open_ch, close_ch)
    if not chunk:
        return None
    try:
        return json.loads(chunk)
    except json.JSONDecodeError:
        return None


def scan_js_string(text: str, quote_pos: int) -> Optional[str]:
    """Return the raw JS string literal that starts at ``quote_pos``.

    Escaped characters are preserved verbatim so the result can be handed to
    :func:`json.loads`.
    """
    if quote_pos < 0 or quote_pos >= len(text) or text[quote_pos] != '"':
        return None
    escaped = False
    for idx in range(quote_pos + 1, len(text)):
        ch = text[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
        elif ch == '"':
            return text[quote_pos : idx + 1]
    return None


def extract_remix_hydration(html_text: str) -> Optional[Dict[str, Any]]:
    """Decode Apple's ``window.__staticRouterHydrationData`` payload.

    The page ships ``JSON.parse("<escaped json>")``; the argument is read by
    scanning the string literal (a regex is fragile because the payload is
    ~90 KB and contains escaped quotes), then decoded twice.
    """
    marker = "window.__staticRouterHydrationData"
    pos = html_text.find(marker)
    if pos < 0:
        return None

    call = html_text.find("JSON.parse(", pos)
    if call < 0:
        return None

    quote_pos = html_text.find('"', call)
    literal = scan_js_string(html_text, quote_pos)
    if not literal:
        return None

    try:
        inner = json.loads(literal)
    except json.JSONDecodeError:
        return None
    if isinstance(inner, str):
        try:
            return json.loads(inner)
        except json.JSONDecodeError:
            return None
    return inner if isinstance(inner, dict) else None


def first_non_empty(*values: Any) -> Any:
    for value in values:
        if value:
            return value
    return None


def extract_phapp_ddo(html_text: str) -> Optional[Dict[str, Any]]:
    """Decode a Phenom-hosted career site's embedded ``phApp.ddo`` object.

    Phenom server-renders the whole page state — job search results on
    ``/search-results``, full posting on ``/job/<id>`` — into a JavaScript
    object assignment. The payload is large and contains braces inside strings,
    so it is read with the balanced scanner rather than a regex.
    """
    marker = "phApp.ddo"
    pos = html_text.find(marker)
    if pos < 0:
        return None
    start = html_text.find("{", pos)
    if start < 0:
        return None
    chunk = extract_balanced(html_text, start, "{", "}")
    if not chunk:
        return None
    try:
        payload = json.loads(chunk)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None
