"""Validate model citations and derive a review score from its evidence matrix.

Citation verification proves text provenance, not semantic correctness. The
model's direct/transferable interpretation still needs human review. Weights
are explicit screening policy, never a calibrated probability of hiring.
"""
from __future__ import annotations

import re

WEIGHTS = {"responsibility": 4, "essential": 3, "preferred": 1}
CREDIT = {"direct": 1.0, "transferable": 0.6, "unknown": 0.0}
STATUS_LABELS = {"direct": "直接证据", "transferable": "可迁移，需核实", "unknown": "简历未体现"}


def normalized(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _citation_has_substance(text):
    # Chinese requirements such as “本科及以上” can be complete conditions
    # while shorter than the original 15-character English citation floor.
    value = normalized(text)
    return len(value) >= 15 or (len(value) >= 4 and len(re.findall(r"[\u3400-\u9fff]", value)) >= 3)


def evaluate_evidence(raw, job_text, resume_text):
    """Return a checked matrix or None. Never credit an invented quotation."""
    if not isinstance(raw, list) or not 4 <= len(raw) <= 12:
        return None
    jd, resume = normalized(job_text), normalized(resume_text)
    checked, seen = [], set()
    for row in raw:
        if not isinstance(row, dict):
            return None
        kind, status = row.get("kind"), row.get("status")
        if kind not in WEIGHTS or status not in CREDIT:
            return None
        quote = str(row.get("jd_quote") or "").strip()
        candidate = str(row.get("resume_quote") or "").strip()
        explanation = str(row.get("explanation") or "").strip()
        q = normalized(quote)
        if not _citation_has_substance(q) or q not in jd or q in seen or len(quote) > 900:
            return None
        seen.add(q)
        if status != "unknown" and (not _citation_has_substance(candidate) or normalized(candidate) not in resume):
            return None
        if status == "unknown":
            candidate = ""
        if not explanation:
            return None
        checked.append({"kind": kind, "status": status, "jd_quote": quote,
                        "resume_quote": candidate, "explanation": explanation[:500],
                        "label": STATUS_LABELS[status]})
    core = [r for r in checked if r["kind"] == "responsibility"]
    essential = [r for r in checked if r["kind"] == "essential"]
    if not core or not essential:
        return None
    total = sum(WEIGHTS[r["kind"]] for r in checked)
    supported = sum(WEIGHTS[r["kind"]] * CREDIT[r["status"]] for r in checked)
    score = round(100 * supported / total)
    caps = []
    if any(r["status"] == "unknown" for r in essential):
        score = min(score, 69)
        caps.append("存在简历未体现的必需条件，最高69分")
    if sum(r["status"] == "unknown" for r in core) >= len(core) / 2:
        score = min(score, 49)
        caps.append("至少一半核心职责缺少证据，最高49分")
    return {"version": "requirements-v1", "score": score, "requirements": checked,
            "caps": caps, "confidence": "逐项引用已核验，语义判断待人工复核",
            "rubric": "核心职责权重4、必需条件3、优选1；直接证据1、可迁移0.6、未体现0"}
