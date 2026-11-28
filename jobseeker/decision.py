"""Career preferences and human evidence, kept separate from technical fit.

No company-culture or salary guesses are made from branding or JD prose.
The optional notes file is keyed by Job.key and survives subsequent scans.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re

from .matching import jd_information
from .role_fit import route_job


def load_notes(path, logger=None):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as stream:
            notes = json.load(stream)
        if not isinstance(notes, dict):
            raise ValueError("反馈文件必须是以岗位 key 为键的 JSON 对象")
        return notes
    except (OSError, ValueError) as exc:
        (logger or logging.getLogger(__name__)).warning("求职反馈未载入: %s", exc)
        return {}


def assess_jobs(jobs, preferences=None, notes=None):
    preferences, notes = preferences or {}, notes or {}
    preferred = preferences.get("preferred_cities") or []
    floor = preferences.get("minimum_annual_total_cny")
    target = preferences.get("target_annual_total_cny")
    aliases = {"Shenzhen": ("shenzhen", "深圳"), "Shanghai": ("shanghai", "上海")}
    for job in jobs:
        raw = notes.get(job.key, {})
        note = raw if isinstance(raw, dict) else {}
        info = jd_information(job)
        review = job.extra.get("match_evidence") or {}
        missing_essential = any(r.get("kind") == "essential" and r.get("status") == "unknown"
                                for r in review.get("requirements", []))
        location = (job.location or job.city or "").lower()
        home = any(any(alias in location for alias in aliases.get(city, (city.lower(),)))
                   for city in preferred)
        multi = home and (bool(re.search(r"[/;]|various|multiple", location)) or
                          any(city in location for city in ("shanghai", "suzhou", "上海", "苏州")))
        location_label = ("可选常驻城市待确认" if multi else "优先城市") if home else (
            "异地，需核算家庭与居住成本" if location else "常驻城市待确认")
        if not preferred:
            location_label = "未设置城市偏好"
        questions = []
        if job.match_source == "offline" and not job.match_gate:
            questions.append("逐项核对 JD 必需条件、经验深度与职责范围；当前仅完成粗筛")
        if preferred and (not home or multi):
            questions.append("确认实际常驻城市、连续驻厂时长和差旅安排")
        # Only explicit, user-recorded CNY annual compensation is compared.
        annual = note.get("annual_total_cny")
        if (isinstance(annual, bool) or not isinstance(annual, (int, float))
                or not math.isfinite(annual) or annual <= 0):
            annual = None
        salary = "待遇待确认"
        excluded = False
        if annual is not None:
            salary = "已记录税前年包 %.1f 万元" % (annual / 10000)
            questions.append("确认年包中的保证现金、浮动奖金和股权结构")
            if floor and annual < floor:
                salary += "，低于收入下限"
                excluded = True
            elif target and annual < target:
                salary += "，需结合团队和生活成本评估"
        else:
            questions.append("确认固定薪资、保证与浮动奖金、股权和异地额外成本")
        for field, label in (("manager", "直属老板"), ("team", "团队氛围"),
                             ("stability", "岗位预算与业务持续性")):
            value = note.get(field)
            if value == "不符合":
                excluded = True
            elif value != "符合":
                questions.append("核实" + label)
        stage = str(note.get("stage") or "未记录")
        if stage in ("已拒绝", "已撤回", "已关闭"):
            excluded = True
        if excluded:
            action, rank = "条件不符／已结束", 4
        elif job.match_gate:
            action, rank = "技术门槛不符", 3
        elif info["status"] == "needs_jd":
            action, rank = "先补齐 JD", 1
        elif job.match_grade and job.match_score >= 50:
            action, rank = ("核实必需条件" if job.match_source == "offline" or missing_essential else "核实团队与待遇"), 0
        else:
            action, rank = "人工复核技术匹配", 2
        route = job.extra.get("role_fit") or route_job(job)
        job.extra["role_fit"] = route
        if review.get("caps"):
            questions.extend(review["caps"])
        # A role's route is not a technical verdict; a low scoring related role
        # remains visible in the related-role filter.
        job.extra["decision"] = {
            "information": info["label"], "information_status": info["status"],
            "information_reason": info["reason"], "location": location_label,
            "location_rank": 0 if home else (1 if not location else 2),
            "salary": salary, "route": route["label"], "route_rank": route["rank"], "action": action, "rank": rank,
            "evidence_rank": (0 if review and job.match_score >= 70 else 1 if review else 2),
            "stage": stage, "questions": questions,
            "feedback": str(note.get("notes") or ""),
            "evidence_source": str(note.get("source") or "未记录"),
        }
