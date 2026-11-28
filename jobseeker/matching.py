"""Resume-to-job matching, as a two-stage funnel.

**Stage 1 — 粗筛 (cheap, every posting).**

* **Gate** — a hard yes/no that runs first and costs nothing. A sales job, an
  internship or a posting whose title names a domain the candidate is not in is
  a wrong *job*, not a weak match: it is scored 0 (or 25 for an adjacent domain)
  and never reaches stage 2. Gates used to be emulated with additive penalties
  and caps buried in the composite score, which made the number impossible to
  read: "领域错" and "资历错" both surfaced as "扣了 20 分".
* **Concept match** — the posting is mapped onto the competency concepts using
  corpus-mined alias sets, so "FATP", "DFX" and "manufacturing test" all count
  as the same requirement. See :mod:`jobseeker.concepts`.
* **BM25 corroboration** — lexical relevance against the live job corpus,
  applied as a bounded adjustment so it can break ties without dictating the
  score. See :mod:`jobseeker.bm25`.
* **Calibration** — the raw composite is then mapped onto the scale stage 2
  scores on. See :data:`CALIBRATION` for why this is not optional.

**Stage 2 — 细化 (optional, LLM).** Postings that clear their gate and reach the
coarse threshold (or are newly found) have the resume and posting read together
by a model, which handles transferable experience and unfamiliar phrasing far
better than any word list.

**Evidence review.** Default model verdicts contain a validated requirement
matrix. Its rubric score replaces the recall score; unreviewed jobs stay marked
as candidates. Custom legacy scalar providers retain configurable blending.
Role routing improves MTE and adjacent-role recall without discarding jobs.

Everything degrades gracefully: no BM25 corpus means concept match only, no API
key means stage 2 is skipped and the coarse score stands on its own.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .role_fit import route_job, screening_score
from .bm25 import BM25Index, corpus_text, normalise_scores
from .concepts import (
    ALL_CONCEPTS,
    CONCEPT_BY_ID,
    CORE_CONCEPTS,
    GAP_CONCEPTS,
    SENIORITY_NEGATIVE,
    TITLE_NEGATIVE,
    concepts_in,
    seniority_adjust,
    title_score,
)
from .llm import PROMPT_VERSION, JudgeCache, LLMClient, resume_hash
from .models import Job, utc_now

GRADE_BANDS = ((70, "A"), (50, "B"), (30, "C"), (0, "D"))
GRADE_LABELS = {
    "A": "技术强匹配 · 待核实择业条件",
    "B": "技术较匹配 · 待人工复核",
    "C": "部分重叠 · 需核实经验差距",
    "D": "弱匹配",
}
GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3}

# Weighted concept overlap needed before a posting counts as fully evidenced.
EVIDENCE_TARGET = 10.0

# How far BM25 may move the score away from the concept score (points at the
# extremes). Kept small: BM25 is corpus-relative and rewards generic overlap
# (a GPU-performance role shares C++/Python/embedded with the resume), so it may
# break ties but must not decide the ranking.
BM25_INFLUENCE = 0.20

# A posting whose concepts are mostly gaps is a different job.
GAP_PENALTY = 40.0

# Number of headline directions that earns full credit on the core term.
CORE_TARGET = 5.0

# --------------------------------------------------------------------------
# Stage 1: gates
# --------------------------------------------------------------------------

#: 门槛出局后的分数。0 表示"这不是一份该投的工作"，不是"匹配度很低"。
GATE_ZERO = 0.0

#: 相邻但确实不对口的领域（硅片级验证、以结构设计为主体的岗位）：留一个象征分，
#: 让报告仍能表达"技能有一点点相关"，但同样不再进入细化打分。
GATE_ADJACENT = 25.0

#: 标题负向权重达到这个值才算"非工程岗位"。低于它的（program manager 0.5、
#: product manager 0.6、designer 0.6）只是偏离主线，不该被 0 分淘汰。
GATE_NON_TECH = 0.8


@dataclass(frozen=True)
class Gate:
    """A hard, pre-scoring verdict that takes a posting out of the funnel."""

    reason: str
    cap: float


# --------------------------------------------------------------------------
# Stage 1 -> stage 2 scale
# --------------------------------------------------------------------------

#: 把「词面证据分」搬到「可投性分」刻度上的锚点。
#:
#: 实测：35 条同时有离线分和 AI 分的岗位，二者秩相关只有 **0.33**，而离线 81-100
#: 分的岗位在 AI 眼里是 18-82 分（中位差 47 分）——离线分在头部是饱和的，100 分和
#: 82 分在"实际有多对口"上几乎没区别。若两个分直接并列，没被 AI 看过的高离线分
#: 岗位会永远压过被 AI 认真看过并压低的岗位；若完全丢弃离线分，又会让没判过的
#: 岗位无从排序。
#:
#: 所以这里只做一件事：单调地把离线分压到 0-68，**给 AI 分留出表达空间**。
#: 结果是：没被细化过的岗位最高只能到 B；A 必须由模型认可。这张表刻意写成显式的
#: 常量而不是拟合曲线——样本只有 35 对，拟合出来的斜率没有意义，而这张表可以被人
#: 读懂、改懂。
CALIBRATION = (
    (0, 0.0),
    (20, 12.0),
    (40, 26.0),
    (50, 34.0),
    (60, 42.0),
    (70, 50.0),
    (80, 56.0),
    (90, 62.0),
    (100, 68.0),
)


def calibrate(raw: float) -> float:
    """Map a raw offline score onto the stage-2 scale (monotone, clamped)."""
    value = max(0.0, min(100.0, float(raw)))
    for (x0, y0), (x1, y1) in zip(CALIBRATION, CALIBRATION[1:]):
        if value <= x1:
            span = x1 - x0
            return y0 + (y1 - y0) * ((value - x0) / span if span else 0.0)
    return CALIBRATION[-1][1]


def gate_for(job: Job, profile: ResumeProfile) -> Optional[Gate]:
    """Stage 1 gate: is this the wrong job before we even score it?

    Order matters. Level comes first because an internship is the wrong job
    whatever its content says; then the role family, then the subject domain.
    """
    title = (job.title or "").lower()

    if any(re.search(p, title) for p in SENIORITY_NEGATIVE):
        return Gate("实习/校招岗位，与当前候选人的资历级别不符", GATE_ZERO)

    penalty = 0.0
    for pattern, value in TITLE_NEGATIVE:
        if re.search(pattern, title):
            penalty = max(penalty, value)
    if penalty >= GATE_NON_TECH:
        return Gate("非工程/技术类岗位", GATE_ZERO)

    # Only domains the resume does NOT evidence can gate: acquiring the skill
    # must still be able to unlock the posting.
    gaps = [
        concept
        for concept in GAP_CONCEPTS
        if concept.id not in profile.concepts and concept.strong_hit(title)
    ]
    if gaps:
        return Gate("岗位主体领域不符：" + "、".join(c.name for c in gaps), GATE_ADJACENT)

    return None


def grade_for(score: int) -> str:
    for threshold, grade in GRADE_BANDS:
        if score >= threshold:
            return grade
    return "D"


# --------------------------------------------------------------------------
# Resume profile
# --------------------------------------------------------------------------


@dataclass
class ResumeProfile:
    text: str
    concepts: List[str] = field(default_factory=list)      # concept ids covered
    core: List[str] = field(default_factory=list)          # covered core concepts
    labels: Dict[str, str] = field(default_factory=dict)
    years: Optional[int] = None
    hash: str = ""

    @property
    def summary(self) -> str:
        names = [self.labels.get(c, c) for c in self.core]
        return "、".join(names)


#: Distinct aliases a *gap* concept needs before the resume is credited with it.
#:
#: One strong alias is decisive for a job posting — a JD mentioning "injection
#: molding" is a mechanical role. A resume is different: a single mention can be
#: incidental or describe supporting someone else's work. The concrete failure
#: was the line "enabling EE teams to execute silicon validation plans", where
#: the candidate owned the *test station*, not the silicon validation — yet that
#: one phrase marked silicon work as a competency, so a post-silicon JD scored
#: 72A and every silicon posting escaped the gap penalty.
GAP_RESUME_MIN_ALIASES = 2


def _distinct_evidence(text: str, concept) -> int:
    """How many non-overlapping places in ``text`` evidence this concept."""
    spans = []
    for pattern in list(concept._strong()) + list(concept._weak()) + list(concept._case()):
        for match in pattern.finditer(text):
            spans.append((match.start(), match.end()))
    if not spans:
        return 0
    spans.sort()
    regions = 1
    furthest = spans[0][1]
    for start, end in spans[1:]:
        if start >= furthest:          # a genuinely separate occurrence
            regions += 1
            furthest = end
        else:
            furthest = max(furthest, end)
    return regions


def build_profile(resume_text: str) -> ResumeProfile:
    """Work out which competency concepts the resume evidences."""
    import re

    text = (resume_text or "").lower()
    found = {}
    for concept in concepts_in(text):
        # Gap concepts (domains the candidate is *not* in) need corroboration:
        # otherwise a single incidental phrase hands over the whole domain.
        #
        # Count distinct *regions*, not alias patterns. Overlapping patterns
        # match the same words — "silicon validation" satisfies both
        # `silicon\s+validation` and a bare `silicon` — and counting patterns let
        # one phrase look like two independent pieces of evidence.
        if concept.kind == "gap" and _distinct_evidence(text, concept) < GAP_RESUME_MIN_ALIASES:
            continue
        found[concept.id] = concept

    core = [c.id for c in CORE_CONCEPTS if c.id in found]
    years = None
    match = re.search(r"(\d{2})\+?\s*years", text)
    if match:
        years = int(match.group(1))

    return ResumeProfile(
        text=resume_text or "",
        concepts=sorted(found),
        core=core,
        labels={c.id: c.name for c in ALL_CONCEPTS},
        years=years,
        hash=resume_hash(resume_text or ""),
    )


# --------------------------------------------------------------------------
# Match result
# --------------------------------------------------------------------------


@dataclass
class MatchResult:
    score: int
    grade: str
    concept_score: float
    bm25_score: float
    coverage: float
    core_hits: List[str] = field(default_factory=list)
    matched: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    gaps: List[str] = field(default_factory=list)
    reason: str = ""
    source: str = "offline"   # offline | llm
    concepts_found: int = 0

    # Stage 1 (coarse) output: the offline score after the gate and the
    # calibration, i.e. what the number means to a reader. ``resume_score``
    # keeps the raw composite for traceability.
    stage1_score: int = 0
    gate_reason: str = ""
    # True once the posting actually went through stage 2.
    refined: bool = False
    # Weight the stage-2 verdict carried in the final score.
    blend_alpha: float = 0.0

    # The offline score is preserved when the LLM refines ``score``: the report
    # shows both numbers side by side, so neither layer may destroy the other's
    # verdict.
    resume_score: int = 0
    resume_grade: str = ""
    resume_reason: str = ""
    ai_score: int = 0
    ai_reason: str = ""
    evidence: dict = field(default_factory=dict)

    @property
    def grade_label(self) -> str:
        return GRADE_LABELS.get(self.grade, "")


def _job_text(job: Job) -> str:
    return " ".join(
        filter(
            None,
            [
                job.title,
                job.description,
                job.qualifications,
                job.team,
                str((job.extra or {}).get("job_category", "")),
                str((job.extra or {}).get("business_category", "")),
            ],
        )
    ).lower()


# Marketing boilerplate that several employers paste into every posting. It
# carries no requirements, so it must not make a thin JD look substantial.
_BOILERPLATE = (
    r"imagine what you could do here\.",
    r"at apple,?\s+great ideas have a way to become great products,?\s+services,?\s+or customer experiences very quickly\.",
    r"bring passion and dedication to your job and there'?s no telling what you could accomplish\.",
    r"apple is an equal opportunity employer[^.]*\.",
    r"apple will consider for employment[^.]*\.",
    r"come see what you'?ll do[^.]*\.",
)

# A posting in which no competency concept can be found is capped, as is a
# posting with essentially no text at all.
THIN_JD_CHARS = 40  # only used for reporting the reason text
THIN_JD_CAP = 45

#: Ceiling for a posting whose *subject* is a domain the candidate is not in.
#:
#: The ratio-based gap penalty cannot do this job. `gap_ratio` divides by every
#: concept the posting mentions, and a silicon role is saturated with words that
#: are genuinely the candidate's — test, validation, yield, characterization,
#: measurement — so one gap concept worth 2.5 moved a real posting by ~5 points
#: and it still scored 94 (grade A). A title naming the gap domain states what
#: the work *is*, so it caps the score instead of nudging it: the candidate's
#: transferable test skills are acknowledged (bottom of C), but the role cannot
#: rank as a match.
GAP_TITLE_CAP = 30


def jd_substance(job: Job) -> int:
    """Characters of actual job content, with employer boilerplate removed."""
    text = " ".join(filter(None, [job.description or "", job.qualifications or ""]))
    for pattern in _BOILERPLATE:
        text = re.sub(pattern, " ", text, flags=re.I)
    return len(re.sub(r"\s+", " ", text).strip())


def is_unjudgeable(job: Job, concepts_found: int) -> bool:
    """True when a posting carries too little signal to score confidently.

    The test is that the text matches no competency direction at all: there is
    then nothing to compare against the resume, and a model shown only the job
    title tends to invent a plausible-sounding verdict. A posting that names a
    recognisable direction is always judgeable, however terse.
    """
    return (concepts_found == 0 and jd_substance(job) < 350) or jd_information(job)["status"] == "needs_jd"


def jd_information(job: Job) -> dict:
    """Data completeness is not technical fit; short snippets need a full JD."""
    body = " ".join(filter(None, [job.description, job.qualifications])).strip()
    substance = jd_substance(job)
    truncated = bool(re.search(r"(?:\.{3}|…|\(truncated\)|（截断）)\s*$", body, re.I))
    if substance < 20 or (truncated and substance < 600):
        return {"status": "needs_jd", "label": "待补齐 JD",
                "reason": "正文缺失、过短或只有截断摘要；不能据此判定不匹配"}
    if substance < 350:
        return {"status": "limited", "label": "JD 信息有限",
                "reason": "可识别部分职责，完整要求仍需核实"}
    return {"status": "available", "label": "JD 正文可用",
            "reason": "正文可供匹配；待遇、管理方式和预算仍需另行核实"}


def score_concepts(job: Job, profile: ResumeProfile, bm25_score: float = 50.0) -> MatchResult:
    """Layer 1 + 2: concept match with a bounded BM25 adjustment."""
    text = _job_text(job)

    present = concepts_in(text)
    fit_present = [c for c in present if c.kind == "fit"]
    # A "gap" concept only counts against the candidate when the resume does
    # NOT evidence it. Otherwise acquiring a new skill could never improve the
    # score, because the taxonomy would hard-code the candidate's gaps forever.
    gap_present = [c for c in present if c.kind == "gap" and c.id not in profile.concepts]
    gap_covered = [c for c in present if c.kind == "gap" and c.id in profile.concepts]

    covered = [c for c in fit_present if c.id in profile.concepts]
    missing = [c for c in fit_present if c.id not in profile.concepts]

    fit_weight = sum(c.weight for c in fit_present)
    covered_weight = sum(c.weight for c in covered)
    gap_weight = sum(c.weight for c in gap_present)

    coverage = (covered_weight / fit_weight) if fit_weight else 0.0
    core_hits = [c for c in covered if c.core]
    # Absolute, saturating measure: five of the candidate's headline directions
    # is full credit. Dividing by every core concept would be unreachable —
    # several of them (acoustic test, VISA instrumentation) have essentially no
    # lexical footprint in this job pool at all.
    core_ratio = min(1.0, len(core_hits) / CORE_TARGET)

    total_weight = fit_weight + gap_weight
    gap_ratio = (gap_weight / total_weight) if total_weight else 0.0

    t_score, t_penalty = title_score(job.title)
    seniority_adj, seniority_note, seniority_cap = seniority_adjust(job.title)

    evidence = min(1.0, covered_weight / EVIDENCE_TARGET)
    # Core-direction overlap carries as much weight as raw coverage: sharing
    # generic skills (Python, C++, hardware) should not look like a domain fit.
    base = 0.35 * coverage + 0.35 * core_ratio + 0.30 * t_score
    concept_score = max(
        0.0,
        min(100.0, base * 100.0 * (0.60 + 0.40 * evidence) + seniority_adj - GAP_PENALTY * gap_ratio),
    )

    # BM25 nudges the score; it never dominates, because it is corpus-relative
    # and cannot tell a GPU-performance role from a test role.
    bm25_delta = (bm25_score - 50.0) * BM25_INFLUENCE
    final = max(0.0, min(100.0, concept_score + bm25_delta))

    # A mis-levelled posting is capped outright: an intern or fresh-graduate role
    # is the wrong job for this candidate regardless of how well the JD text
    # overlaps, and an additive penalty let such roles reach grade A.
    if seniority_cap is not None:
        final = min(final, seniority_cap)
        concept_score = min(concept_score, seniority_cap)

    # Same shape for a wrong-subject posting: when the title itself names a
    # domain the candidate is not in (silicon, mechanical design), a flood of
    # matching test vocabulary must not carry it into the shortlist.
    title_gaps = [c for c in gap_present if c.strong_hit((job.title or "").lower())]
    if title_gaps:
        final = min(final, GAP_TITLE_CAP)
        concept_score = min(concept_score, GAP_TITLE_CAP)
        reasons_note = "岗位领域为：" + "、".join(c.name for c in title_gaps)
    else:
        reasons_note = ""

    reasons: List[str] = []
    if core_hits:
        reasons.append(f"命中核心方向 {len(core_hits)} 项")
    if missing:
        reasons.append(f"未覆盖 {len(missing)} 项岗位方向")
    if title_gaps:
        reasons.append(reasons_note)
    elif gap_ratio >= 0.5:
        reasons.append("岗位主体属于其他领域")
    if gap_covered:
        reasons.append(f"已具备 {len(gap_covered)} 项该岗位要求的非核心能力")
    if seniority_note:
        reasons.append(seniority_note)
    if t_penalty:
        reasons.append("非工程技术类岗位")

    final_int = int(round(final))
    reason = "；".join(reasons)
    return MatchResult(
        score=final_int,
        grade=grade_for(final_int),
        concept_score=round(concept_score, 1),
        bm25_score=round(bm25_score, 1),
        coverage=round(coverage, 3),
        core_hits=[c.name for c in core_hits],
        matched=[c.name for c in covered],
        missing=[c.name for c in missing],
        gaps=[c.name for c in gap_present] + [f"{c.name}（已具备）" for c in gap_covered],
        reason=reason,
        source="offline",
        concepts_found=len(present),
        resume_score=final_int,
        resume_grade=grade_for(final_int),
        resume_reason=reason,
    )


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------


@dataclass
class MatchStats:
    scored: int = 0
    bm25_docs: int = 0
    llm_enabled: bool = False
    llm_judged: int = 0
    llm_cached: int = 0
    llm_failed: int = 0
    llm_candidates: int = 0
    llm_shortlist: int = 0
    llm_gated: int = 0
    llm_note: str = ""


def build_bm25(jobs: Sequence[Job]) -> Optional[BM25Index]:
    """Index the current corpus. Returns None when there is nothing to index."""
    docs = [
        corpus_text(j.title or "", j.description or "", j.qualifications or "", j.team or "")
        for j in jobs
    ]
    if not any(doc.strip() for doc in docs):
        return None
    return BM25Index(docs)


def _refine_parallel(jobs, results, shortlist, profile, client, cache, context,
                     stats, deadline, budget, logger):
    """Keep only a worker-sized window in flight; commit on this thread only."""
    import time
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    cfg = client.cfg
    workers = min(8, max(1, int(cfg.workers)), len(shortlist))
    failure_limit = max(1, int(getattr(cfg, "max_consecutive_failures", 3)))
    minimum_budget = 1.0
    if getattr(cfg, "provider", "").lower() == "codex":
        minimum_budget = min(60.0, float(getattr(cfg, "timeout", 60) or 60))
    next_position = completed = failures = 0
    stop_reason = ""
    budget_stopped = False

    def judge(idx):
        # Never mutate the parent config or share last_error between requests.
        local = client.clone()
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                return None, "模型调用开始前已达到时间预算", local
            local.cfg.timeout = max(1, min(local.cfg.timeout, remaining))
        try:
            verdict = local.judge(jobs[idx], profile.text)
            return verdict, local.last_error, local
        except Exception as exc:
            # An optional model failure cannot abort the scan or leak prompts.
            return None, f"模型调用异常（{type(exc).__name__}）", local

    if logger:
        logger.info("模型复核使用 %d 个 worker，空闲后自动领取下一条，共 %d 条",
                    workers, len(shortlist))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {}
        while pending or next_position < len(shortlist):
            while not stop_reason and not budget_stopped and len(pending) < workers \
                    and next_position < len(shortlist):
                if deadline is not None and deadline - time.time() < minimum_budget:
                    budget_stopped = True
                    break
                idx = shortlist[next_position]
                if logger:
                    logger.info("模型复核 %d/%d: %s", next_position + 1,
                                len(shortlist), jobs[idx].key)
                pending[executor.submit(judge, idx)] = (next_position, idx)
                next_position += 1
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            # Completion order drives the failure streak. Stable order breaks
            # ties when several futures are already ready at the same poll.
            for future in sorted(done, key=lambda f: pending[f][0]):
                _, idx = pending.pop(future)
                try:
                    verdict, reason, local = future.result()
                except Exception as exc:
                    verdict, local = None, None
                    reason = f"模型 worker 异常（{type(exc).__name__}）"
                completed += 1
                for attr in ("calls", "failures"):
                    if hasattr(client, attr):
                        setattr(client, attr, getattr(client, attr) + getattr(local, attr, 0))
                if verdict is None:
                    # A valid response with bad quotations concerns this job,
                    # not service health. Don't stop unrelated queued jobs.
                    failures = 0 if getattr(local, "last_error_kind", "") == "validation" else failures + 1
                    stats.llm_failed += 1
                    reason = reason or "模型未返回有效证据"
                    if logger:
                        logger.warning("模型复核失败 %s: %s", jobs[idx].key, reason)
                    if failures >= failure_limit or "执行环境权限阻止" in reason:
                        stop_reason = stop_reason or reason
                    continue
                failures = 0
                if cache is not None:
                    cache.put(JudgeCache.key(profile.hash, jobs[idx], context), verdict)
                    try:
                        cache.save()
                    except OSError as exc:
                        if logger:
                            logger.warning("LLM 缓存写入失败: %s", exc)
                _apply_verdict(results[idx], verdict, cfg)
                stats.llm_judged += 1
                if logger:
                    logger.info("模型复核成功 %s: %d 分", jobs[idx].key, verdict.score)
            # A stop prevents new submissions, but already running calls are
            # drained and their valid results saved, within their own timeout.
    remaining = len(shortlist) - completed
    if stop_reason:
        stats.llm_note = f"模型复核已停止：{stop_reason}；剩余 {remaining} 条待后续复核"
    elif budget_stopped:
        stats.llm_note = (f"LLM 精排达到 {budget:.0f}s 时间预算或剩余预算不足下一条复核，"
                          f"剩余 {remaining} 条沿用粗筛分")
    if stats.llm_note and logger:
        logger.warning("%s", stats.llm_note)


def score_jobs(
    jobs: Sequence[Job],
    profile: Optional[ResumeProfile],
    llm_client: Optional[LLMClient] = None,
    llm_cache: Optional[JudgeCache] = None,
    logger: Optional[logging.Logger] = None,
    bm25_weight_enabled: bool = True,
) -> MatchStats:
    """Score every job in place. Safe to call with no profile (a no-op)."""
    stats = MatchStats()
    if profile is None:
        return stats

    jobs = list(jobs)
    if not jobs:
        return stats

    # ---- layer 2: BM25 over the current corpus -------------------------
    bm25_scores: List[float] = [50.0] * len(jobs)
    if bm25_weight_enabled:
        index = build_bm25(jobs)
        if index is not None and index.n_docs >= 5:
            raw = index.score_all(profile.text)
            bm25_scores = normalise_scores(raw)
            stats.bm25_docs = index.n_docs

    # ---- layer 1 + 2 ---------------------------------------------------
    results: List[MatchResult] = []
    for job, bm25 in zip(jobs, bm25_scores):
        results.append(score_concepts(job, profile, bm25))

    # ---- stage 1: gates + calibration ----------------------------------
    llm_on = llm_client is not None and getattr(llm_client, "available", False)
    stats.llm_enabled = llm_on
    cfg = getattr(llm_client, "cfg", None)

    for job, result in zip(jobs, results):
        route = route_job(job)
        job.extra["role_fit"] = route
        gate = gate_for(job, profile)
        # Use one conservative scale in every mode. Otherwise --offline makes
        # raw vocabulary overlap (often saturated at 100) look like a fully
        # reviewed fit, and even API availability changes a job's coarse score.
        # This mapping is a screening heuristic, not a probability calibration.
        coarse = screening_score(calibrate(result.score), route, profile)
        if gate is not None:
            coarse = min(coarse, gate.cap)
            result.gate_reason = gate.reason
            stats.llm_gated += 1
        result.stage1_score = int(round(coarse))

    # Reuse all valid cached verdicts before spending this run's API budget.
    # Previously the same top cached rows occupied the shortlist every day,
    # permanently starving uncached roles below them.
    context = getattr(llm_client, "cache_context", PROMPT_VERSION)
    cached_indices = set()
    if llm_cache is not None and llm_client is not None and cfg is not None:
        for idx, (job, result) in enumerate(zip(jobs, results)):
            if result.gate_reason:
                continue
            verdict = llm_cache.get(JudgeCache.key(profile.hash, job, context))
            if verdict is not None and verdict.grade:
                _apply_verdict(result, verdict, cfg)
                cached_indices.add(idx)
                stats.llm_cached += 1


    # ---- stage 2: refine the postings that earned a second look ---------
    if llm_on:
        import time

        threshold = float(getattr(cfg, "stage_min_score", 45) or 0)
        max_judgments = int(getattr(cfg, "max_judgments", 120) or 0)
        fresh_days = int(getattr(cfg, "new_job_days", 2) or 0)

        # Fresh postings get a *bonus*, not absolute priority.
        #
        # Absolute priority was a real bug: importing a new source (TE, 240
        # postings) made everything "fresh", the shortlist filled up with it and
        # the coarse top of the library — Apple/Dyson/Bose at 68 — never got
        # judged at all. The whole A band emptied, because an unrefined posting
        # cannot reach A. A bonus keeps the recall intent (see a new posting
        # before the coarse screen writes it off) without letting one import
        # starve the rest of the queue.
        fresh_bonus = float(getattr(cfg, "fresh_bonus", 8) or 0)
        fresh_floor = int(getattr(cfg, "fresh_floor", 25) or 0)

        candidates: List[Tuple[float, int]] = []
        for idx, (job, result) in enumerate(zip(jobs, results)):
            if result.gate_reason or idx in cached_indices:
                continue
            if jd_information(job)["status"] == "needs_jd":
                continue
            fresh = is_fresh(job, fresh_days)
            related_recall = (job.extra["role_fit"]["related"]
                              and jd_information(job)["status"] == "available"
                              and len(result.core_hits) >= 1 and result.stage1_score >= 25)
            if not (related_recall and threshold <= 68) and not (fresh and result.stage1_score >= fresh_floor) \
                    and result.stage1_score < threshold:
                continue
            family = job.extra["role_fit"]["family"]
            route_bonus = {"mte": 12, "test_systems": 8, "hardware_validation": 5}.get(family, 0)
            priority = result.stage1_score + route_bonus + (fresh_bonus if fresh else 0.0)
            candidates.append((priority, idx))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        stats.llm_candidates = len(candidates)
        shortlist = [idx for _, idx in candidates[:max_judgments]] if max_judgments > 0 \
            else [idx for _, idx in candidates]
        stats.llm_shortlist = len(shortlist)

        budget = float(getattr(cfg, "total_deadline", 0) or 0)
        deadline = (time.time() + budget) if budget > 0 else None

        workers = min(8, max(1, int(getattr(cfg, "workers", 1))))
        if workers > 1 and shortlist:
            _refine_parallel(jobs, results, shortlist, profile, llm_client, llm_cache,
                             context, stats, deadline, budget, logger)
        else:
            consecutive_failures = 0
            failure_limit = max(1, int(getattr(cfg, "max_consecutive_failures", 3)))
            for position, idx in enumerate(shortlist):
                # CLI startup plus evidence generation usually needs a full minute.
                # Do not launch a call that has only the final seconds of the batch.
                minimum_budget = 1.0
                if getattr(cfg, "provider", "") == "codex":
                    minimum_budget = min(60.0, float(getattr(cfg, "timeout", 60) or 60))
                if deadline is not None and deadline - time.time() < minimum_budget:
                    # Budget spent. A machine that slept mid-run lands here too,
                    # because wall-clock time keeps advancing while it is frozen.
                    stats.llm_note = (
                        f"LLM 精排达到 {budget:.0f}s 时间预算或剩余预算不足下一条复核，"
                        f"剩余 {len(shortlist) - position} 条沿用粗筛分"
                    )
                    if logger:
                        logger.warning("%s", stats.llm_note)
                    break

                job = jobs[idx]
                if logger:
                    logger.info("模型复核 %d/%d: %s", position + 1, len(shortlist), job.key)
                key = JudgeCache.key(profile.hash, job, context) if llm_cache else ""
                original_timeout = getattr(cfg, "timeout", None)
                if deadline is not None and original_timeout is not None:
                    cfg.timeout = max(1, min(original_timeout, int(deadline - time.time())))
                try:
                    verdict = llm_client.judge(job, profile.text)
                finally:
                    if original_timeout is not None:
                        cfg.timeout = original_timeout
                if verdict is None:
                    stats.llm_failed += 1
                    consecutive_failures = (0 if getattr(llm_client, "last_error_kind", "") == "validation"
                                            else consecutive_failures + 1)
                    reason = getattr(llm_client, "last_error", "") or "模型未返回有效证据"
                    if logger:
                        logger.warning("模型复核失败 %s: %s", job.key, reason)
                    if consecutive_failures >= failure_limit or "执行环境权限阻止" in reason:
                        stats.llm_note = f"模型复核已停止：{reason}；剩余 {len(shortlist) - position - 1} 条待后续复核"
                        if logger:
                            logger.warning("%s", stats.llm_note)
                        break
                    continue
                consecutive_failures = 0
                if llm_cache and key:
                    llm_cache.put(key, verdict)
                    try:
                        llm_cache.save()
                    except OSError as exc:
                        if logger:
                            logger.warning("LLM 缓存写入失败: %s", exc)
                if logger:
                    logger.info("模型复核成功 %s: %d 分", job.key, verdict.score)
                stats.llm_judged += 1
                _apply_verdict(results[idx], verdict, cfg)

        if llm_cache is not None:
            try:
                llm_cache.save()
            except OSError as exc:
                if logger:
                    logger.warning("LLM 缓存写入失败: %s", exc)
    elif llm_client is not None:
        stats.llm_note = llm_client.unavailable_reason()

    # ---- 统一分: one number, one scale ----------------------------------
    for result in results:
        if result.refined:
            alpha = result.blend_alpha
            blended = alpha * result.ai_score + (1.0 - alpha) * result.stage1_score
        else:
            blended = float(result.stage1_score)
        result.score = int(round(max(0.0, min(100.0, blended))))
        result.grade = grade_for(result.score)

    # ---- thin-JD guard -------------------------------------------------
    # Applied after both stages: a posting with no detectable content is
    # unjudgeable, and a model shown only marketing copy tends to invent a
    # plausible-sounding verdict (observed: a 109-character boilerplate JD
    # scored 62/B).
    for job, result in zip(jobs, results):
        if not is_unjudgeable(job, result.concepts_found):
            continue
        substance = jd_substance(job)
        note = (
            f"JD 无可判断的实质内容或正文不完整（{substance} 字，需补齐 JD），"
            f"分数上限 {THIN_JD_CAP}"
        )
        # Every column is capped: an unjudgeable posting must not look like a
        # match in any of them.
        if result.resume_score > THIN_JD_CAP:
            result.resume_score = THIN_JD_CAP
            result.resume_grade = grade_for(THIN_JD_CAP)
            result.resume_reason = f"{note}；{result.resume_reason}" if result.resume_reason else note
        if result.stage1_score > THIN_JD_CAP:
            result.stage1_score = THIN_JD_CAP
        if result.ai_score > THIN_JD_CAP:
            result.ai_score = THIN_JD_CAP
        if result.score > THIN_JD_CAP:
            result.score = THIN_JD_CAP
            result.grade = grade_for(THIN_JD_CAP)
        result.reason = f"{note}；{result.reason}" if result.reason else note

    # ---- write back onto the jobs --------------------------------------
    for job, result in zip(jobs, results):
        job.match_score = result.score
        job.match_grade = result.grade
        job.match_label = result.grade_label
        job.matched_skills = result.matched
        job.missing_skills = result.missing
        job.match_reason = _compose_reason(result)
        job.match_source = result.source
        job.match_concept_score = int(round(result.concept_score))
        job.match_bm25_score = int(round(result.bm25_score))
        job.match_gaps = result.gaps
        job.match_stage1_score = result.stage1_score
        job.match_gate = result.gate_reason
        job.match_resume_score = result.resume_score
        job.match_resume_reason = result.resume_reason
        job.match_ai_score = result.ai_score
        job.match_ai_reason = result.ai_reason
        if not result.refined and not result.gate_reason:
            job.match_label = "粗筛候选 · 待模型／人工复核"
        job.extra["match_evidence"] = result.evidence
        job.extra["match_version"] = "mte-evidence-v1"
        job.extra["jd_information"] = jd_information(job)
        if jd_information(job)["status"] == "needs_jd" and not result.gate_reason:
            job.match_label = "待补齐 JD · 暂不作技术结论"
            job.match_reason = "JD 信息不足，不代表能力不匹配；" + job.match_reason

    stats.scored = len(jobs)
    return stats


def _apply_verdict(result: MatchResult, verdict, cfg) -> None:
    result.ai_score = verdict.score
    result.ai_reason = verdict.reason
    result.refined = True
    result.evidence = getattr(verdict, "evidence", {}) or {}
    # A grounded requirement review replaces the recall heuristic. Blending
    # would let lexical overlap erase an essential gap found in the review.
    result.blend_alpha = (1.0 if result.evidence else
                          max(0.0, min(1.0, float(getattr(cfg, "blend_alpha", 0.7)))))
    result.source = "llm"
    if verdict.matched:
        result.matched = verdict.matched
    if verdict.missing:
        result.missing = verdict.missing
    if verdict.reason:
        result.reason = verdict.reason


def _compose_reason(result: MatchResult) -> str:
    """The one-line explanation shown in the report, in stage order."""
    parts: List[str] = []
    if result.gate_reason:
        parts.append(result.gate_reason)
    if result.reason:
        parts.append(result.reason)
    if result.refined and result.evidence:
        parts.append(f"逐项证据参考 {result.score} 分；{result.evidence['rubric']}")
    elif result.refined:
        parts.append(
            "粗筛 %d 分，细化 %d 分，最终 %d 分（%.0f%% 细化 + %.0f%% 粗筛）"
            % (
                result.stage1_score,
                result.ai_score,
                result.score,
                result.blend_alpha * 100,
                (1.0 - result.blend_alpha) * 100,
            )
        )
    elif not result.gate_reason:
        parts.append(
            "粗筛参考 %d 分（概念重合原始分 %d）；尚未逐项复核必需条件"
            % (result.stage1_score, result.resume_score)
        )
    return "；".join(parts)


def is_fresh(job: Job, days: int) -> bool:
    """True when this posting was first seen within ``days`` days.

    A record with no ``first_seen`` is treated as fresh: the coarse screen is
    the layer that might be wrong about it, so it should get a second look.
    """
    if days <= 0:
        return False
    stamp = (job.first_seen or "").strip()
    if not stamp:
        return True
    try:
        seen = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (utc_now() - seen) <= timedelta(days=days)


def sort_by_match(jobs: Iterable[Job]) -> List[Job]:
    return sorted(jobs, key=lambda j: (GRADE_ORDER.get(j.match_grade, 9), -j.match_score, j.title.lower()))
