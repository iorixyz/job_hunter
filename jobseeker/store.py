"""Persistent job store and expiry handling.

A job is considered expired — and is deleted from the store — when either:

* it was not present in the latest *successful* scan of its source (the posting
  has been taken down), or
* its effective date (published date, else first-seen) is older than
  ``retention_days``.

Sources that fail to scan are never allowed to delete their jobs, so a network
outage or an API change cannot wipe the report.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .models import Job, now_iso, parse_date_loose, utc_today

STATE_VERSION = 1


@dataclass
class MergeStats:
    added: int = 0
    updated: int = 0
    delisted: int = 0
    aged_out: int = 0
    kept: int = 0
    failed_sources: List[str] = field(default_factory=list)
    partial_sources: List[str] = field(default_factory=list)
    dropped_stale: int = 0      # never admitted: already past retention

    @property
    def removed(self) -> int:
        return self.delisted + self.aged_out


class JobStore:
    def __init__(
        self,
        path: str,
        retention_days: int = 21,
        logger=None,
        source_lookback: Optional[Dict[str, int]] = None,
    ):
        self.path = path
        self.retention_days = retention_days
        self.log = logger
        self.jobs: Dict[str, Job] = {}
        self.sources: Dict[str, dict] = {}
        self.last_run: Optional[str] = None
        # Per-source freshness windows (see Config.source_lookback).
        self.source_lookback: Dict[str, int] = dict(source_lookback or {})

    # ------------------------------------------------------------------- io
    def load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            self._warn(f"状态文件损坏，将重建: {exc}")
            self._backup_corrupt()
            return

        self.last_run = data.get("last_run")
        self.sources = data.get("sources") or {}
        for key, payload in (data.get("jobs") or {}).items():
            try:
                self.jobs[key] = Job.from_dict(payload)
            except (TypeError, ValueError) as exc:  # tolerate partial corruption
                self._warn(f"跳过无法解析的岗位记录 {key}: {exc}")

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        payload = {
            "version": STATE_VERSION,
            "last_run": now_iso(),
            "sources": self.sources,
            "jobs": {key: job.to_dict() for key, job in sorted(self.jobs.items())},
        }
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1, sort_keys=False)
        os.replace(tmp, self.path)

    def _backup_corrupt(self) -> None:
        try:
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(self.path, f"{self.path}.corrupt-{stamp}")
        except OSError:
            pass

    def _warn(self, message: str) -> None:
        if self.log:
            self.log.warning(message)

    # --------------------------------------------------------------- lookup
    def known(self, source: Optional[str] = None) -> Dict[str, Job]:
        if source is None:
            return dict(self.jobs)
        return {k: v for k, v in self.jobs.items() if v.source == source}

    # ---------------------------------------------------------------- merge
    def merge(self, results: Iterable) -> MergeStats:
        """Fold one scan's results into the store and drop expired jobs."""
        stats = MergeStats()
        timestamp = now_iso()

        for result in results:
            if not result.ok:
                stats.failed_sources.append(result.source)
                self.sources[result.source] = {
                    "last_run": timestamp,
                    "ok": False,
                    "error": result.error or "unknown error",
                    "scanned": result.scanned,
                    "notes": list(result.notes),
                }
                continue

            seen_keys = set()
            for job in result.jobs:
                seen_keys.add(job.key)

            # Delist anything for this source that the site no longer returns.
            # A partial scan (cut short by its time budget) has not seen the
            # whole listing, so it must never delete anything.
            if not getattr(result, "partial", False):
                for key in [k for k, v in self.jobs.items() if v.source == result.source and k not in seen_keys]:
                    del self.jobs[key]
                    stats.delisted += 1
            else:
                stats.partial_sources.append(result.source)

            for job in result.jobs:
                existing = self.jobs.get(job.key)
                if existing is None:
                    # Do not admit a posting that is already past its retention
                    # window: it would be deleted again by _purge_aged moments
                    # later, inflating the "new" count and wasting work on every
                    # single run (observed with PMI's older China postings).
                    if self._beyond_retention(job):
                        stats.dropped_stale += 1
                        continue
                    job.first_seen = timestamp
                    job.last_seen = timestamp
                    job.matched_this_run = True
                    self.jobs[job.key] = job
                    stats.added += 1
                else:
                    merged = self._merge_job(existing, job, timestamp)
                    self.jobs[job.key] = merged
                    stats.updated += 1

            self.sources[result.source] = {
                "last_run": timestamp,
                "ok": True,
                "partial": bool(getattr(result, "partial", False)),
                "error": "",
                "scanned": result.scanned,
                "notes": list(result.notes),
            }

        stats.aged_out = self._purge_aged()
        stats.kept = len(self.jobs)
        self.last_run = timestamp
        return stats

    @staticmethod
    def _merge_job(existing: Job, fresh: Job, timestamp: str) -> Job:
        """Keep history (first_seen, richer text) while refreshing the facts."""
        fresh.first_seen = existing.first_seen or timestamp
        fresh.last_seen = timestamp

        if not fresh.posted_date and existing.posted_date:
            fresh.posted_date = existing.posted_date
            fresh.date_source = existing.date_source
        if not fresh.description and existing.description:
            fresh.description = existing.description
        if not fresh.qualifications and existing.qualifications:
            fresh.qualifications = existing.qualifications
        if not fresh.location and existing.location:
            fresh.location = existing.location
        if not fresh.city and existing.city:
            fresh.city = existing.city
        if not fresh.team and existing.team:
            fresh.team = existing.team
        if not fresh.employment_type and existing.employment_type:
            fresh.employment_type = existing.employment_type
        if not fresh.url and existing.url:
            fresh.url = existing.url

        merged_extra = dict(existing.extra or {})
        fresh_extra = dict(fresh.extra or {})
        # Listing pages always report detail_fetched=False (the detail page was
        # not fetched for this record). That flag is sticky: once a posting's
        # body has been stored it must never be downgraded, otherwise every run
        # would re-fetch every detail page.
        if merged_extra.get("detail_fetched") and not fresh_extra.get("detail_fetched"):
            fresh_extra["detail_fetched"] = True
        merged_extra.update(fresh_extra)
        fresh.extra = merged_extra
        return fresh

    def _purge_aged(self) -> int:
        if self.retention_days <= 0:
            return 0
        today = utc_today()
        removed = 0
        for key, job in list(self.jobs.items()):
            if self._beyond_retention(job, today):
                del self.jobs[key]
                removed += 1
        if removed:
            self._warn(f"清理超过保留期的过期岗位: {removed} 条")
        return removed

    def _retention_for(self, job: Job) -> int:
        """Retention window for a job, widened to its source's lookback window."""
        return max(self.retention_days, self.source_lookback.get(job.source, 0) + 7)

    def _beyond_retention(self, job: Job, today: Optional[_dt.date] = None) -> bool:
        if self.retention_days <= 0:
            return False
        effective = job.effective_date()
        if effective is None:
            return False
        return effective < (today or utc_today()) - _dt.timedelta(days=self._retention_for(job))

    # --------------------------------------------------------------- report
    def active_jobs(
        self,
        lookback_days: int,
        sources: Optional[Iterable[str]] = None,
        source_lookback: Optional[Dict[str, int]] = None,
        max_days: Optional[int] = None,
    ) -> List[Job]:
        """Jobs within the display window.

        ``lookback_days`` bounds the "new" tier and ``max_days`` the outer
        ("long-open") one; ``max_days`` defaults to ``lookback_days``, which
        reproduces the original single-window behaviour. ``source_lookback``
        overrides the new-tier window per source, for employers that post to the
        region too rarely for the global window to be useful.
        """
        today = utc_today()
        windows = dict(self.source_lookback)
        if source_lookback:
            windows.update(source_lookback)
        allowed = set(sources) if sources else None
        outer = max_days if max_days is not None else lookback_days

        active = []
        for job in self.jobs.values():
            if allowed is not None and job.source not in allowed:
                continue
            effective = job.effective_date()
            if effective is None:
                # No date: keep it (the store dated it by first-seen, so it is
                # as fresh as the run that discovered it).
                active.append(job)
                continue
            # The outer bound is the widest of the global window and this
            # source's own window, so a widened source is never truncated.
            limit = max(outer, windows.get(job.source, lookback_days))
            if effective < today - _dt.timedelta(days=limit):
                continue
            active.append(job)
        return active

    def source_status(self) -> Dict[str, dict]:
        return dict(self.sources)


def sort_jobs(jobs: List[Job]) -> List[Job]:
    """Newest first across the whole set, then by company and title.

    The primary key is the effective date in *descending* order, so today's
    postings are at the top and the oldest (just inside the lookback window) are
    at the bottom. Company and title only break ties within the same day.
    """
    order = {"apple": 0, "google": 1, "nvidia": 2, "meta": 3, "amazon": 4, "keysight": 5, "garmin": 6, "asml": 7, "qualcomm": 8, "harman": 9, "microsoft": 10, "hp": 11, "plexus": 12, "pmi": 13, "bosch": 14, "westerndigital": 15, "teradyne": 16, "celestica": 17, "dell": 18, "zebra": 19, "sanmina": 20, "siemens": 21, "nokia": 22, "dyson": 23, "seagate": 24, "logitech": 25, "bose": 26, "sonos": 27, "signify": 28, "shure": 29, "wsaudiology": 30, "philips": 31, "bissell": 32, "intel": 33, "ericsson": 34, "abb": 35, "airbus": 36}

    def key(job: Job) -> Tuple:
        effective = job.effective_date() or _dt.date.min
        return (_negated(effective), order.get(job.source, 99), job.title.lower())

    return sorted(jobs, key=key)


def _negated(value: _dt.date):
    # Dates sort ascending; invert so the newest comes first within a company.
    return _dt.date.max - value
