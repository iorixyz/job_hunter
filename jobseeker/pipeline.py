"""End-to-end scan pipeline: scrape -> merge/expire -> report."""

from __future__ import annotations

import datetime as _dt
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from .config import PROJECT_ROOT, Config, load_config
from .dedupe import dedupe_jobs, is_duplicate
from .power import keep_awake
from .notify import notify, select_highlights
from .http import HttpClient
from .locking import AlreadyRunning, ScanLock
from .matching import ResumeProfile, build_profile, score_jobs
from .models import Job, utc_now
from .report import write_excel, write_html
from .resume import ensure_resume_text
from .scrapers import SCRAPERS
from .scrapers.base import ScrapeResult
from .store import JobStore, MergeStats, sort_jobs
from . import tiers


@dataclass
class RunReport:
    started: str = ""
    finished: str = ""
    duration_s: float = 0.0
    results: List[ScrapeResult] = field(default_factory=list)
    stats: MergeStats = field(default_factory=MergeStats)
    active_jobs: List[Job] = field(default_factory=list)
    html_path: str = ""
    excel_path: str = ""
    profile: Optional[ResumeProfile] = None
    skipped: bool = False          # another scan held the lock
    duplicates_hidden: int = 0
    notified: Dict[str, str] = field(default_factory=dict)

    @property
    def failures(self) -> List[ScrapeResult]:
        return [r for r in self.results if not r.ok]

    @property
    def scored(self) -> bool:
        return self.profile is not None


def _clear_scores(jobs: Iterable[Job]) -> None:
    """Wipe stale match data when scoring cannot run."""
    for job in jobs:
        job.match_score = 0
        job.match_grade = ""
        job.match_label = ""
        job.matched_skills = []
        job.missing_skills = []
        job.match_reason = ""
        job.match_source = ""
        job.match_concept_score = 0
        job.match_bm25_score = 0
        job.match_gaps = []
        job.match_stage1_score = 0
        job.match_gate = ""
        job.match_resume_score = 0
        job.match_resume_reason = ""
        job.match_ai_score = 0
        job.match_ai_reason = ""
        for key in ("match_evidence", "match_version", "role_fit"):
            job.extra.pop(key, None)


class Pipeline:
    def __init__(self, config: Optional[Config] = None, logger: Optional[logging.Logger] = None):
        self.config = config or load_config()
        self.log = logger or logging.getLogger("jobseeker")
        self.config.ensure_dirs()
        self.match_note = ""

    # ------------------------------------------------------------- watchdog
    def _scrape_with_deadline(self, scraper, budget: float) -> ScrapeResult:
        """Run one source scan under a wall-clock budget.

        Some career sites accept a connection and then stall for many minutes
        (observed on Apple and Google), and a socket timeout does not always
        fire. The scan therefore runs on a daemon thread; when the budget
        expires the thread is abandoned and whatever the scraper had already
        collected is returned as a *partial* result — enough to add and refresh
        jobs, but never enough to delist any.
        """
        import threading

        box: Dict[str, Any] = {}

        def target() -> None:
            try:
                box["result"] = scraper.scrape()
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc

        thread = threading.Thread(target=target, name=f"scrape-{scraper.source}", daemon=True)
        thread.start()

        # Poll against the *wall* clock rather than passing the budget straight to
        # Thread.join(). join() measures with a monotonic clock, which on macOS
        # does not advance while the machine is asleep — so a scan that spanned a
        # sleep would blow far past its budget and still be treated as on time
        # (observed: Bosch "completed" in 2304s against a 300s budget). Sleeping
        # through the budget is exactly the case this watchdog exists for.
        deadline = time.time() + budget
        while thread.is_alive():
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            thread.join(min(1.0, remaining))

        if thread.is_alive():
            partial = scraper.result or ScrapeResult(source=scraper.source)
            partial.partial = True
            partial.ok = bool(partial.jobs)
            if not partial.jobs:
                partial.error = f"扫描超时（>{budget:.0f}s）且未取得结果"
            partial.add_note(f"扫描超时（>{budget:.0f}s），仅使用已完成的部分")
            return partial

        if "error" in box:
            raise box["error"]
        return box["result"]

    # ------------------------------------------------------------------ main
    def run(
        self,
        sources: Optional[List[str]] = None,
        write_html_report: bool = True,
        write_excel_report: bool = True,
    ) -> RunReport:
        """Scan under a single-instance lock.

        macOS suspends a running job while the machine sleeps, so a scan can
        still be alive when the next scheduled run fires. Without the lock the
        two would rewrite ``state.json`` concurrently and one would lose its
        updates.
        """
        report = RunReport(started=utc_now().isoformat())
        lock = ScanLock(self.config.lock_file)
        try:
            lock.acquire()
        except AlreadyRunning as exc:
            self.log.warning("%s —— 本次扫描跳过", exc)
            report.skipped = True
            report.finished = utc_now().isoformat()
            return report

        try:
            # Hold off idle sleep for the whole scan. Without this the machine
            # suspends mid-run (its battery profile sleeps after 1 idle minute)
            # and every source's watchdog expires the moment it wakes.
            with keep_awake(self.log):
                return self._run(report, sources, write_html_report, write_excel_report)
        finally:
            lock.release()

    def _run(
        self,
        report: RunReport,
        sources: Optional[List[str]],
        write_html_report: bool,
        write_excel_report: bool,
    ) -> RunReport:
        started = time.time()

        selected = sources or self.config.enabled_sources()
        selected = [s for s in selected if s in SCRAPERS]
        if not selected:
            self.log.error("没有可用的抓取源")
            report.finished = utc_now().isoformat()
            return report

        store = JobStore(
            self.config.state_file,
            self.config.retention_days,
            logger=self.log,
            source_lookback=self.config.lookback_map(),
        )
        store.load()
        self.log.info(
            "载入本地状态: %d 个岗位 (上次运行 %s)", len(store.jobs), store.last_run or "无"
        )

        http = HttpClient(
            timeout=self.config.http.timeout,
            retries=self.config.http.retries,
            min_interval=self.config.http.min_interval,
            user_agent=self.config.http.user_agent,
            logger=self.log,
            proxy=self.config.http.proxy,
        )

        results: List[ScrapeResult] = []
        def scan_source(name):
            scraper_cls = SCRAPERS[name]
            self.log.info("=== 开始扫描 %s ===", scraper_cls.label)
            started_at = time.time()
            budget = float(self.config.source_cfg(name).get("source_deadline", 420))
            try:
                scraper = scraper_cls(self.config, http.clone(), self.log, known_jobs=store.known(name))
                result = self._scrape_with_deadline(scraper, budget)
            except Exception as exc:  # noqa: BLE001 - isolate per-source failures
                self.log.exception("%s 扫描异常", scraper_cls.label)
                result = ScrapeResult(source=name, ok=False, error=f"{type(exc).__name__}: {exc}")

            elapsed = time.time() - started_at
            if result.partial:
                self.log.warning(
                    "%s 达到时间预算 %.0fs，使用部分结果: %d 个岗位（本次不会删除任何岗位）",
                    scraper_cls.label, budget, len(result.jobs),
                )
            elif result.ok:
                self.log.info(
                    "%s 完成: %d 个岗位, %d 页, 用时 %.1fs",
                    scraper_cls.label, len(result.jobs), result.pages, elapsed,
                )
            else:
                self.log.error("%s 失败: %s", scraper_cls.label, result.error)
            return result

        workers = min(len(selected), max(1, self.config.source_workers))
        if workers == 1:
            results = [scan_source(name) for name in selected]
        else:
            from concurrent.futures import ThreadPoolExecutor
            self.log.info("使用 %d 个 worker 扫描 %d 家来源，空闲后自动领取下一家（独立 HTTP 客户端）",
                          workers, len(selected))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                # map preserves result order; workers still take the next
                # queued source immediately, without waiting for earlier ones.
                results = list(executor.map(scan_source, selected))

        # Retry hard failures once. The common cause is not a broken source but
        # the machine suspending mid-scan: measured on 2026-10-18, 10-19, 10-22
        # and 10-26, every failure landed in a window with 6-8 battery readings
        # and 12-16 sleep events, while the same endpoints answered in under two
        # seconds from a shell minutes later. One second attempt, after the sleep
        # has passed, recovers most of them — and it costs nothing when there is
        # nothing to retry.
        if len(selected) > 1 and self.config.retry_failed_sources > 0:
            failed = [r for r in results if not r.ok]
            for attempt in range(1, self.config.retry_failed_sources + 1):
                if not failed:
                    break
                self.log.info(
                    "重试第 %d 轮：%d 个失败的源（%s）",
                    attempt, len(failed), ", ".join(r.source for r in failed),
                )
                still_failed = []
                for prev in failed:
                    started_at = time.time()
                    name = prev.source
                    scraper_cls = SCRAPERS[name]
                    budget = float(self.config.source_cfg(name).get("source_deadline", 420))
                    try:
                        scraper = scraper_cls(
                            self.config, http, self.log, known_jobs=store.known(name)
                        )
                        result = self._scrape_with_deadline(scraper, budget)
                    except Exception as exc:  # noqa: BLE001
                        result = ScrapeResult(
                            source=name, ok=False, error=f"{type(exc).__name__}: {exc}"
                        )
                    index = results.index(prev)
                    results[index] = result
                    if result.ok:
                        self.log.info(
                            "%s 重试成功: %d 个岗位, 用时 %.1fs（首轮失败原因: %s）",
                            scraper_cls.label, len(result.jobs),
                            time.time() - started_at, prev.error,
                        )
                    else:
                        still_failed.append(result)
                        self.log.warning("%s 重试仍失败: %s", scraper_cls.label, result.error)
                failed = still_failed

        stats = store.merge(results)
        if self.config.dedupe.enabled:
            dedupe_jobs(
                list(store.jobs.values()),
                threshold=self.config.dedupe.similarity,
                logger=self.log,
            )
        profile = self.apply_matching(store)
        store.save()

        self.log.info(
            "合并完成: 新增 %d, 更新 %d, 删除(下线) %d, 删除(超期) %d, 在库 %d%s",
            stats.added, stats.updated, stats.delisted, stats.aged_out, stats.kept,
            f"（另有 {stats.dropped_stale} 条超期岗位未入库）" if stats.dropped_stale else "",
        )
        if stats.failed_sources:
            self.log.warning("以下源本次失败，其岗位未被删除: %s", ", ".join(stats.failed_sources))

        window = self.config.lookback_days
        outlet = self.config.long_open_days
        # Report scope is always the whole store, never just the sources that
        # happened to run. A `--source asml` run used to rebuild jobs.html from
        # ASML alone, silently replacing 1395 rows with 20. A partial run is a
        # scan, not a report refresh.
        report_sources = None if sources else selected
        active = sort_jobs(
            [j for j in store.active_jobs(
                window, sources=report_sources, max_days=outlet)
             if not is_duplicate(j)]
        )
        tier_stats = tiers.annotate(
            active,
            default_days=window,
            max_days=outlet,
            source_windows=self.config.lookback_map(selected if not sources else None),
        )
        active = [j for j in active if (j.extra or {}).get(tiers.TIER_FIELD)]
        self.log.info(
            "岗位分档: 新岗位(≤%d天) %d 条 ｜ 长期在招(%d-%d天) %d 条",
            window, tier_stats.new, window + 1, outlet, tier_stats.long,
        )
        resume_label = ""
        if profile is not None:
            resume_label = os.path.basename(self.config.resume_source_path) or "resume"

        if write_html_report:
            report.html_path = write_html(
                self.config.html_file, active, stats, store.source_status(),
                self.config.lookback_days, resume_label=resume_label, match_note=self.match_note,
                long_open_days=self.config.long_open_days,
            )
            self.log.info("HTML 报告: %s", report.html_path)
        if write_excel_report:
            try:
                report.excel_path = write_excel(
                    self.config.excel_file, active, stats, store.source_status(),
                    self.config.lookback_days, resume_label=resume_label, match_note=self.match_note,
                    long_open_days=self.config.long_open_days,
                )
                self.log.info("Excel 报告: %s", report.excel_path)
            except ImportError as exc:
                self.log.warning("未安装 openpyxl，跳过 Excel 生成: %s", exc)

        report.results = results
        report.stats = stats
        report.active_jobs = active
        report.profile = profile
        report.duplicates_hidden = sum(1 for j in store.jobs.values() if is_duplicate(j))

        highlights = select_highlights(
            active,
            min_grade=self.config.notify.min_grade,
            only_new=self.config.notify.only_new,
            limit=self.config.notify.max_items,
        )
        report.notified = notify(
            highlights,
            total=len(active),
            new_count=stats.added,
            report_path=report.html_path or self.config.html_file,
            config=self.config.notify,
            logger=self.log,
        )
        report.duration_s = time.time() - started
        report.finished = utc_now().isoformat()
        return report

    # --------------------------------------------------------------- reports
    def rebuild_reports(self, store: JobStore) -> RunReport:
        """Regenerate HTML/Excel from the stored state, without scraping.

        Useful after touching the scoring or the report layout: the alternative
        is a full 14-minute scan just to see one column change. Counts that only
        a real scan knows (新增/下线) are reported as 0 and the sheet says so.
        """
        store.load()
        window = self.config.lookback_days
        outlet = self.config.long_open_days
        from .decision import assess_jobs, load_notes
        preferences = getattr(self.config, "preferences", {})
        notes = load_notes(self.config._abs(preferences.get("notes_path", os.path.join(self.config.output_path, "job_notes.json"))), self.log)
        assess_jobs(store.jobs.values(), preferences, notes)
        active = sort_jobs(
            [j for j in store.active_jobs(window, max_days=outlet) if not is_duplicate(j)]
        )
        tiers.annotate(
            active,
            default_days=window,
            max_days=outlet,
            source_windows=self.config.lookback_map(),
        )
        active = [j for j in active if (j.extra or {}).get(tiers.TIER_FIELD)]

        profile_path = self.config.resume_source_path
        resume_label = os.path.basename(profile_path) if profile_path else ""
        note = (self.match_note + " ｜ " if self.match_note else "") + \
            "报表由状态库重生成（未重新抓取，新增/删除统计不适用）"
        stats = MergeStats(kept=len(store.jobs))
        report = RunReport(started=utc_now().isoformat())
        report.html_path = write_html(
            self.config.html_file, active, stats, store.source_status(),
            self.config.lookback_days, resume_label=resume_label, match_note=note,
            long_open_days=outlet,
        )
        self.log.info("HTML 报告: %s", report.html_path)
        try:
            report.excel_path = write_excel(
                self.config.excel_file, active, stats, store.source_status(),
                self.config.lookback_days, resume_label=resume_label, match_note=note,
                long_open_days=outlet,
            )
            self.log.info("Excel 报告: %s", report.excel_path)
        except ImportError as exc:
            self.log.warning("未安装 openpyxl，跳过 Excel 生成: %s", exc)
        report.active_jobs = active
        report.finished = utc_now().isoformat()
        return report

    # -------------------------------------------------------------- matching
    def apply_matching(self, store: JobStore) -> Optional[ResumeProfile]:
        """Re-score every stored job against the resume.

        Scoring runs on the whole store (not just the fresh window) so the
        values persist with the jobs, and it is recomputed on every scan so
        editing the resume immediately re-ranks everything. When matching is
        turned off or the resume is unreadable the old scores are cleared
        rather than left to look current.
        """
        text = None
        from .decision import assess_jobs, load_notes
        preferences = getattr(self.config, "preferences", {})
        notes_path = self.config._abs(preferences.get("notes_path", os.path.join(self.config.output_path, "job_notes.json")))
        notes = load_notes(notes_path, self.log)
        if self.config.resume.enabled:
            text = ensure_resume_text(
                self.config.resume_text_path,
                self.config.resume_source_path,
                logger=self.log,
            )
        else:
            self.log.info("简历匹配度计算已关闭 (resume.enabled=false)")

        if not text:
            _clear_scores(store.jobs.values())
            assess_jobs(store.jobs.values(), preferences, notes)
            return None

        profile = build_profile(text)
        self.log.info(
            "简历画像: 覆盖 %d 个能力方向，其中核心方向 %d 个（%s）",
            len(profile.concepts), len(profile.core), profile.summary,
        )

        llm_client, llm_cache = self._build_llm()
        scored_jobs = [j for j in store.jobs.values() if not is_duplicate(j)]
        stats = score_jobs(
            scored_jobs,
            profile,
            llm_client=llm_client,
            llm_cache=llm_cache,
            logger=self.log,
        )
        assess_jobs(scored_jobs, preferences, notes)

        hidden = len(store.jobs) - len(scored_jobs)
        self.log.info(
            "匹配度: 已计算 %d 个岗位（概念匹配 + BM25 语料 %d 篇）%s",
            stats.scored, stats.bm25_docs,
            f"，跳过 {hidden} 条重复" if hidden else "",
        )
        note_parts = [f"概念匹配（{len(profile.core)} 个核心方向）", "BM25 语料相关度"]
        if stats.llm_enabled:
            self.log.info(
                "细化打分: 候选 %d 条（门槛出局 %d 条），本轮入队 %d 条 —— "
                "新判定 %d 条，命中缓存 %d 条，失败 %d 条",
                stats.llm_candidates, stats.llm_gated, stats.llm_shortlist,
                stats.llm_judged, stats.llm_cached, stats.llm_failed,
            )
            note_parts.append(
                f"两层打分：粗筛（概念+BM25，全部岗位）+ 细化"
                f"（{getattr(llm_client.cfg, 'model', '')}，新增复核 {stats.llm_judged} 条，缓存 {stats.llm_cached} 条，失败 {stats.llm_failed} 条）"
            )
        elif stats.llm_note:
            self.log.info("LLM 精排未启用: %s", stats.llm_note)
            note_parts.append(f"LLM 暂不可用，复用已核验缓存 {stats.llm_cached} 条")
        if stats.llm_note:
            note_parts.append(stats.llm_note)
        self.match_note = " + ".join(note_parts)
        return profile

    def _build_llm(self):
        """Create the optional LLM client and its verdict cache."""
        if not self.config.llm.enabled:
            return None, None
        import os

        from .llm import JudgeCache, LLMClient

        cfg = self.config.llm
        # Resolve relative paths against the project root so the scheduled task
        # behaves the same from any working directory.
        cfg.api_key_file = cfg.resolved_key_file(PROJECT_ROOT)
        cfg.cache_path = cfg.resolved_cache_path(PROJECT_ROOT)

        if cfg.provider.lower() == "codex":
            from .codex_client import CodexClient
            client = CodexClient(cfg, self.log)
        else:
            client = LLMClient(cfg, self.log)
        # Availability is reported once by apply_matching, not here.
        cache = JudgeCache(cfg.cache_path, self.log)
        return client, cache
