"""Collapse duplicate postings.

The same requisition routinely appears under more than one id — Meta returns
several ids for one posting, Apple re-lists a req when it is refreshed, and
aggregator-filled sources repeat rows. Measured on a live store: **13 of 99
postings were >95% identical to another row, plus 4 near-duplicates (17%)**, and
three of the duplicate groups sat inside the report's top 15.

Left alone this is not merely cosmetic: duplicates occupy shortlist slots in the
LLM re-ranking (which is capped), so a repeated posting costs a real API call and
crowds out a distinct job.

A representative is elected per group — the most complete text wins — and the
others are flagged with ``duplicate_of`` so they can be hidden and skipped.
Flags are recomputed from scratch on every run, so a group re-elects a new
representative automatically when the old one is delisted.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# Fields written onto Job.extra by this module.
REP_IDS = "duplicate_ids"          # on the representative: the other job ids
DUPLICATE_OF = "duplicate_of"      # on a duplicate: the representative's key
GROUP_SIZE = "duplicate_group_size"

DEFAULT_THRESHOLD = 0.90


@dataclass
class DedupeStats:
    groups: int = 0
    duplicates: int = 0
    details: List[Tuple[str, int]] = field(default_factory=list)


def _norm_title(title: str) -> str:
    """Normalise a title for grouping: case, punctuation and spacing."""
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _text(job) -> str:
    return f"{job.description or ''}\n{job.qualifications or ''}".strip()


def _ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _similar(left, right, threshold: float) -> bool:
    """Decide whether two postings are the same requisition.

    The *description* (the role narrative) is the primary signal, because
    employers routinely copy a shared qualification template across a job
    family — Meta's two "Product Quality Engineer, Hardware" rows have byte-
    identical descriptions but qualifications differing only in capitalisation.
    Comparing the concatenation alone would score them 0.61 and wrongly keep
    both. The combined text is still checked as a fallback.
    """
    desc_left, desc_right = left.description or "", right.description or ""
    if _ratio(desc_left, desc_right) >= threshold:
        return True

    combined_left, combined_right = _text(left), _text(right)
    if min(len(combined_left), len(combined_right)) / max(
        1, len(combined_left), len(combined_right)
    ) < threshold:
        return False
    return _ratio(combined_left, combined_right) >= threshold


def _completeness(job) -> Tuple[int, str]:
    """Rank candidates for representative: most text, then newest, then id."""
    return (len(_text(job)), job.posted_date or "", job.job_id)


def dedupe_jobs(
    jobs: Sequence,
    threshold: float = DEFAULT_THRESHOLD,
    logger=None,
) -> DedupeStats:
    """Flag duplicate postings in place. Returns what was collapsed.

    Jobs are grouped by (company, normalised title) first, so two different
    roles that merely share boilerplate are never merged.
    """
    stats = DedupeStats()
    jobs = list(jobs)

    # Clear previous flags so the pass is idempotent and self-healing.
    for job in jobs:
        extra = job.extra if isinstance(job.extra, dict) else {}
        for key in (REP_IDS, DUPLICATE_OF, GROUP_SIZE):
            extra.pop(key, None)
        job.extra = extra

    buckets: Dict[Tuple[str, str], List] = {}
    for job in jobs:
        buckets.setdefault((job.company or job.source, _norm_title(job.title)), []).append(job)

    for (company, title), group in buckets.items():
        if len(group) < 2:
            continue

        # Newest and most complete first, so the strongest candidate leads.
        ordered = sorted(group, key=_completeness, reverse=True)
        clusters: List[List] = []
        for job in ordered:
            for cluster in clusters:
                if _similar(job, cluster[0], threshold):
                    cluster.append(job)
                    break
            else:
                clusters.append([job])

        for cluster in clusters:
            if len(cluster) < 2:
                continue
            representative, *duplicates = cluster
            representative.extra[REP_IDS] = [d.job_id for d in duplicates]
            representative.extra[GROUP_SIZE] = len(cluster)
            for dup in duplicates:
                dup.extra[DUPLICATE_OF] = representative.key
                dup.extra[GROUP_SIZE] = len(cluster)
            stats.groups += 1
            stats.duplicates += len(duplicates)
            stats.details.append((f"{company} | {representative.title}", len(cluster)))

    if logger and stats.groups:
        logger.info(
            "去重: 合并 %d 组，隐藏 %d 条重复岗位（阈值 %.2f）",
            stats.groups, stats.duplicates, threshold,
        )
        for label, size in stats.details[:5]:
            logger.debug("    %s ×%d", label, size)
    return stats


def is_duplicate(job) -> bool:
    """True when this job is a collapsed copy of another posting."""
    return bool((job.extra or {}).get(DUPLICATE_OF))


def duplicate_ids(job) -> List[str]:
    return list((job.extra or {}).get(REP_IDS) or [])


def hidden_count(jobs: Iterable) -> int:
    return sum(1 for job in jobs if is_duplicate(job))
