"""Split the report into a "new" tier and a "long-open" tier.

Why this exists
---------------
The scanner originally showed only postings from the last 14 days. That is the
right window for *catching a new posting early*, but it hides most of a large
employer's actual openings — and it hides exactly the wrong ones. Measured on
NVIDIA Shanghai:

    210 open roles  ->   39 inside 14 days   (19% visible)
                        31 between 15-28 days
                       140 open 30+ days      (invisible)

Senior roles are the ones that stay open for months, so a senior candidate was
seeing a small and skewed slice. The two tiers keep both signals:

* ``new``  — posted inside the source's window (14 days by default). This is the
  "apply early, little competition" list, and it keeps its LLM re-ranking.
* ``long`` — older than that, up to ``long_open_days`` (90 by default). Surfaced
  separately and labelled with how long it has been open, since a long-open
  senior req is often a *good* sign (hard to fill) rather than a bad one.

Tier membership is derived from the posting date every run, so a job simply
moves from ``new`` to ``long`` and then out.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

TIER_NEW = "new"
TIER_LONG = "long"

TIER_FIELD = "tier"
AGE_FIELD = "age_days"


@dataclass
class TierStats:
    new: int = 0
    long: int = 0

    @property
    def total(self) -> int:
        return self.new + self.long


def age_days(job, today: Optional[_dt.date] = None) -> Optional[int]:
    """Days since the job's effective date, or None when there is no date."""
    effective = job.effective_date()
    if effective is None:
        return None
    return ((today or _dt.date.today()) - effective).days


def window_for(job, default_days: int, source_windows: Optional[Dict[str, int]] = None) -> int:
    """The "new" window that applies to this job's source."""
    if source_windows:
        return int(source_windows.get(job.source, default_days))
    return default_days


def annotate(
    jobs: Sequence,
    default_days: int,
    max_days: int,
    source_windows: Optional[Dict[str, int]] = None,
    today: Optional[_dt.date] = None,
) -> TierStats:
    """Tag each job with ``tier`` and ``age_days``; drop anything past ``max_days``.

    Returns the tier counts. Jobs are annotated in place on ``job.extra`` so the
    tier travels with the job into the report and the Excel export.
    """
    stats = TierStats()
    for job in jobs:
        age = age_days(job, today)
        extra = job.extra if isinstance(job.extra, dict) else {}
        job.extra = extra

        if age is None:
            # No usable date: treat as new. The store's first-seen fallback means
            # it cannot be older than the run that found it.
            extra[TIER_FIELD] = TIER_NEW
            extra[AGE_FIELD] = None
            stats.new += 1
            continue

        if age > max_days:
            extra.pop(TIER_FIELD, None)
            extra.pop(AGE_FIELD, None)
            continue

        extra[AGE_FIELD] = age
        if age <= window_for(job, default_days, source_windows):
            extra[TIER_FIELD] = TIER_NEW
            stats.new += 1
        else:
            extra[TIER_FIELD] = TIER_LONG
            stats.long += 1
    return stats


def tier_of(job) -> str:
    return (job.extra or {}).get(TIER_FIELD, TIER_NEW)


def is_long_open(job) -> bool:
    return tier_of(job) == TIER_LONG


def within_max(jobs: Iterable, max_days: int, today: Optional[_dt.date] = None) -> List:
    """Filter to jobs no older than ``max_days`` (undated jobs are kept)."""
    keep = []
    for job in jobs:
        age = age_days(job, today)
        if age is None or age <= max_days:
            keep.append(job)
    return keep
