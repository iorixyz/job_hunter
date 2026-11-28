#!/usr/bin/env python3
"""Command line entry point for the multi-company job scanner.

Examples
--------
    ./run.py                      # full scan of every enabled source
    ./run.py --source apple meta  # scan only some sources
    ./run.py --list               # show what is currently stored
    ./run.py --verbose            # debug logging
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from jobseeker.config import load_config  # noqa: E402
from jobseeker.logging_setup import setup_logging  # noqa: E402
from jobseeker.models import parse_date_loose  # noqa: E402
from jobseeker.pipeline import Pipeline  # noqa: E402
from jobseeker.scrapers import SCRAPERS  # noqa: E402
from jobseeker.store import JobStore, sort_jobs  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description="抓取 Apple / Google / NVIDIA / Meta / Amazon 官网在上海、深圳的岗位，"
                    "生成 HTML 与 Excel 汇总，并清理过期岗位。",
    )
    parser.add_argument("--source", "-s", nargs="+", metavar="NAME",
                        help=f"只扫描指定源，可选: {', '.join(SCRAPERS)}")
    parser.add_argument("--config", "-c", help="配置文件路径 (默认 config.json)")
    parser.add_argument("--verbose", "-v", action="store_true", help="输出调试日志")
    parser.add_argument("--html-only", action="store_true", help="只生成 HTML")
    parser.add_argument("--excel-only", action="store_true", help="只生成 Excel")
    parser.add_argument("--no-save", action="store_true",
                        help="不写回状态文件（仅用于试跑，不会删除过期岗位）")
    parser.add_argument("--rescore", action="store_true",
                        help="不抓取，只重新计算匹配度并重生成报告（改了打分逻辑后用）")
    parser.add_argument("--offline", action="store_true", help="配合 --rescore：仅本地重算，禁用模型调用，不修改配置文件")
    parser.add_argument("--report-only", action="store_true",
                        help="不抓取，只用 state.json 里的数据重生成 HTML/Excel 报告")
    parser.add_argument("--list", action="store_true", help="列出当前已存储的岗位后退出")
    parser.add_argument("--top", type=int, metavar="N",
                        help="按简历匹配度列出前 N 个岗位后退出")
    parser.add_argument("--check-updates", action="store_true", help="手动检查 Git 远端更新并提示")
    parser.add_argument("--no-update-check", action="store_true", help="本次不进行启动升级检查")
    return parser


def cmd_top(config, logger, limit: int) -> int:
    store = JobStore(
        config.state_file,
        config.retention_days,
        logger=logger,
        source_lookback=config.lookback_map(),
    )
    store.load()
    jobs = [j for j in store.active_jobs(config.lookback_days, max_days=config.long_open_days) if j.match_grade]
    if not jobs:
        print("尚无匹配度数据。请先运行一次 ./run.py（并确保 resume/ 下有简历）。")
        return 1

    jobs.sort(key=lambda j: (-j.match_score, j.company, j.title))
    print(f"匹配度 Top {min(limit, len(jobs))}（共 {len(jobs)} 个岗位，窗口 {config.long_open_days} 天，按综合分排序）\n")
    for rank, job in enumerate(jobs[:limit], 1):
        stage1 = f"{job.match_stage1_score:>3}" if job.match_grade else "  —"
        ai = f"{job.match_ai_score:>3}" if job.match_source == "llm" else "  —"
        print(f"{rank:2}. 粗筛 {stage1} ｜ 细化 {ai} ｜ 最终 {job.match_score:>3} {job.match_grade}"
              f" ｜ {job.company} ｜ {job.city} ｜ {job.effective_date()}"
              f"  (概念 {job.match_concept_score} / 语料 {job.match_bm25_score})")
        print(f"    {job.title}")
        print(f"    {job.url}")
        if job.matched_skills:
            print(f"    命中方向: {'、'.join(job.matched_skills[:6])}")
        if job.missing_skills:
            print(f"    未覆盖:   {'、'.join(job.missing_skills[:6])}")
        if job.match_gaps:
            print(f"    岗位主体领域: {'、'.join(job.match_gaps[:4])}")
        print()
    return 0


def cmd_list(config, logger) -> int:
    store = JobStore(
        config.state_file,
        config.retention_days,
        logger=logger,
        source_lookback=config.lookback_map(),
    )
    store.load()
    active = sort_jobs(store.active_jobs(config.lookback_days))
    print(f"状态文件: {config.state_file}")
    print(f"上次运行: {store.last_run or '无'}")
    print(f"在库总数: {len(store.jobs)}    窗口内({config.lookback_days}天): {len(active)}\n")

    by_source: dict = {}
    for job in active:
        by_source.setdefault(job.source, []).append(job)
    for source in SCRAPERS:
        jobs = by_source.get(source, [])
        state = store.source_status().get(source, {})
        flag = "ok" if state.get("ok") else ("failed" if state else "never run")
        print(f"[{source:<7}] {len(jobs):>3} 个岗位  ({flag})")
        for job in jobs[:5]:
            posted = parse_date_loose(job.posted_date)
            grade = f"{job.match_score:>3}{job.match_grade}" if job.match_grade else "  — "
            print(f"    [{grade}] {job.title[:50]:<50} {job.city:<16} {posted or '首见日'}")
        if len(jobs) > 5:
            print(f"    … 其余 {len(jobs) - 5} 个")
    print(f"\nHTML : {config.html_file}")
    print(f"Excel: {config.excel_file}")
    if any(j.match_grade for j in active):
        print(f"提示: 用 ./run.py --top 15 查看匹配度最高的岗位")
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.offline and not args.rescore:
        parser.error("--offline 需与 --rescore 一起使用")
    if args.check_updates:
        from update_check import main as check_updates
        project = os.path.dirname(os.path.abspath(__file__))
        repo = project if os.path.exists(os.path.join(project, '.git')) else os.path.join(project, 'release')
        return check_updates(['--repo-dir', repo])
    if not args.no_update_check and not args.offline:
        from update_check import launch_on_startup
        launch_on_startup(os.path.dirname(os.path.abspath(__file__)), args.config)
    config = load_config(args.config)
    if args.offline:
        config.llm.enabled = False
    config.ensure_dirs()
    logger = setup_logging(config.log_path, verbose=args.verbose)

    if args.list:
        return cmd_list(config, logger)

    if args.top:
        return cmd_top(config, logger, args.top)

    if args.source:
        unknown = [s for s in args.source if s not in SCRAPERS]
        if unknown:
            logger.error("未知的数据源: %s (可选: %s)", ", ".join(unknown), ", ".join(SCRAPERS))
            return 2

    pipeline = Pipeline(config, logger)

    if args.rescore or args.report_only:
        return _rebuild_only(config, logger, pipeline, rescore=args.rescore)

    if args.no_save:
        # Trial mode: run the scrapers but leave the persisted state untouched.
        logger.warning("--no-save 模式：本次结果不会写回状态文件，也不会删除过期岗位")
        return _trial_run(pipeline, args, logger)

    report = pipeline.run(
        sources=args.source,
        write_html_report=not args.excel_only,
        write_excel_report=not args.html_only,
    )

    if report.skipped:
        # Expected when a previous (possibly sleep-suspended) scan is still
        # running. Not an error: exit 0 so the scheduler does not alarm.
        print("另一次扫描仍在进行中，本次跳过（避免同时写 state.json）")
        return 0

    print()
    print("=" * 66)
    print(f"在库岗位 (最近 {config.lookback_days} 天): {len(report.active_jobs)}")
    print(f"新增 {report.stats.added} ｜ 删除(下线) {report.stats.delisted} ｜ 删除(超期) {report.stats.aged_out}"
          + (f" ｜ 合并重复 {report.duplicates_hidden}" if report.duplicates_hidden else ""))
    if report.html_path:
        print(f"HTML : {report.html_path}")
    if report.excel_path:
        print(f"Excel: {report.excel_path}")
    if report.notified:
        state = "、".join(f"{k}={'成功' if v == 'sent' else v}" for k, v in report.notified.items())
        print(f"已推送提醒: {state}")
    if report.failures:
        for failure in report.failures:
            print(f"  ⚠ {failure.source}: {failure.error}")
    print("=" * 66)

    return 1 if len(report.failures) == len(report.results) else 0


def _rebuild_only(config, logger, pipeline, rescore=False):
    from jobseeker.locking import AlreadyRunning, ScanLock
    try:
        with ScanLock(config.lock_file):
            store = JobStore(config.state_file, config.retention_days, logger=logger,
                             source_lookback=config.lookback_map())
            if rescore:
                store.load()
                pipeline.apply_matching(store)
                store.save()
            report = pipeline.rebuild_reports(store)
    except AlreadyRunning:
        print("另一次扫描仍在进行中，本次未改写状态或报告；请稍后重试")
        return 1
    print("已重算并生成报告（未重新抓取）" if rescore else "报告已重生成（未重新抓取）")
    print("HTML : " + str(report.html_path))
    print("Excel: " + str(report.excel_path))
    return 0


def _trial_run(pipeline: Pipeline, args, logger) -> int:
    """Scrape without mutating persistent state."""
    from jobseeker.http import HttpClient
    from jobseeker.store import JobStore

    config = pipeline.config
    store = JobStore(
        config.state_file,
        config.retention_days,
        logger=logger,
        source_lookback=config.lookback_map(),
    )
    store.load()

    http = HttpClient(
        timeout=config.http.timeout,
        retries=config.http.retries,
        min_interval=config.http.min_interval,
        user_agent=config.http.user_agent,
        logger=logger,
        proxy=config.http.proxy,
    )

    selected = args.source or config.enabled_sources()
    collected = []
    failures = []
    for name in selected:
        if name not in SCRAPERS:
            continue
        scraper_cls = SCRAPERS[name]
        logger.info("=== [试跑] 扫描 %s ===", scraper_cls.label)
        budget = float(config.source_cfg(name).get("source_deadline", 420))
        try:
            scraper = scraper_cls(config, http, logger, known_jobs=store.known(name))
            result = pipeline._scrape_with_deadline(scraper, budget)
        except Exception as exc:  # noqa: BLE001
            logger.exception("%s 试跑异常", scraper_cls.label)
            result = None
            failures.append(f"{name}: {exc}")
        if result is None:
            continue
        if not result.ok:
            failures.append(f"{name}: {result.error}")
        if result.partial:
            logger.warning("%s 达到时间预算，仅使用部分结果", scraper_cls.label)
        logger.info("%s: %d 个岗位", scraper_cls.label, len(result.jobs))
        collected.extend(result.jobs)

    print(f"\n[试跑] 共 {len(collected)} 个岗位（未写入状态文件）")
    for job in sorted(collected, key=lambda j: (j.source, j.title))[:25]:
        print(f"  {job.company:<8} {job.title[:52]:<52} {job.city:<16} {job.posted_date or '首见日'}")
    if failures:
        print("\n失败:")
        for failure in failures:
            print(f"  ⚠ {failure}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
