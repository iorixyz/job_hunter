#!/usr/bin/env python3
"""Record interview evidence without changing a job's technical score."""
import argparse
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jobseeker.config import load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_key", help="岗位标识，例如 bose:R29215")
    parser.add_argument("--config")
    parser.add_argument("--stage", choices=["待了解", "准备投递", "已投递", "面试中", "已获邀约", "已拒绝", "已撤回", "已关闭"])
    parser.add_argument("--annual-total", type=float, help="已了解的税前年包，人民币元；请另记录现金/奖金/股权结构")
    for key in ("manager", "team", "stability"):
        parser.add_argument("--" + key, choices=["待了解", "符合", "不符合"])
    parser.add_argument("--source", help="信息来源和日期，例如招聘经理面试，2026-11-08")
    parser.add_argument("--notes", help="具体反馈、拒绝原因或待遇结构")
    args = parser.parse_args(argv)
    if ":" not in args.job_key:
        parser.error("job_key 需采用 source:job_id 格式")
    if args.annual_total is not None and (not math.isfinite(args.annual_total) or args.annual_total <= 0):
        parser.error("年包必须是正数，单位为人民币元")
    cfg = load_config(args.config)
    path = Path(cfg._abs(cfg.preferences.get("notes_path", str(Path(cfg.output_path) / "job_notes.json"))))
    data = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(data, dict):
        parser.error("反馈文件格式不正确，未覆盖原文件")
    previous = data.get(args.job_key, {})
    if not isinstance(previous, dict):
        parser.error("该岗位反馈格式不正确，未覆盖原文件")
    entry = dict(previous)
    for key in ("stage", "manager", "team", "stability", "source", "notes"):
        value = getattr(args, key)
        if value is not None:
            entry[key] = value
    if args.annual_total is not None:
        entry["annual_total_cny"] = args.annual_total
    data[args.job_key] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(temporary, path)
    print("已保存反馈：" + args.job_key + "；运行 run.py --report-only 更新报告")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
