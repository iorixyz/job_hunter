#!/usr/bin/env python3
"""Offline replay: uses a stored snapshot, never scrapes or calls an LLM."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jobseeker.config import load_config
from jobseeker.decision import assess_jobs, load_notes
from jobseeker.dedupe import is_duplicate
from jobseeker.matching import build_profile, score_jobs
from jobseeker.report import write_html
from jobseeker.resume import extract_text
from jobseeker.store import JobStore, MergeStats
from jobseeker import tiers


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    store = JobStore(cfg.state_file, cfg.retention_days, source_lookback=cfg.lookback_map())
    store.load()
    jobs = [j for j in store.active_jobs(cfg.lookback_days, max_days=cfg.long_open_days) if not is_duplicate(j)]
    score_jobs(jobs, build_profile(extract_text(cfg.resume_source_path)))
    notes = load_notes(cfg._abs(cfg.preferences.get('notes_path', str(Path(cfg.output_path) / 'job_notes.json'))))
    assess_jobs(jobs, cfg.preferences, notes)
    tiers.annotate(jobs, cfg.lookback_days, cfg.long_open_days, cfg.lookback_map())
    jobs = [j for j in jobs if (j.extra or {}).get('tier')]
    path = str(Path(cfg.output_path) / 'optimized-preview.html')
    write_html(path, jobs, MergeStats(), store.source_status(), cfg.lookback_days,
               resume_label=Path(cfg.resume_source_path).name,
               match_note='离线回放；未调用模型、未重新抓取、未改写岗位状态；原始快照 '+str(store.last_run),
               long_open_days=cfg.long_open_days)
    print(path)
    print('已离线回放 %s 条岗位；待补齐 JD %s 条' % (
        len(jobs), sum(j.extra['decision']['information_status']=='needs_jd' for j in jobs)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
