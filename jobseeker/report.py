"""Render the current job set to HTML and Excel."""

from __future__ import annotations

import datetime as _dt
import html
import json
import os
from typing import Dict, Iterable, List, Optional

from .matching import grade_for
from .models import Job, parse_date_loose, utc_now
from .store import MergeStats

EXCEL_CELL_LIMIT = 32000

COLUMNS = [
    ("company", "公司", 12),
    ("title", "职位", 38),
    ("match", "技术参考分", 14),
    ("stage1_score", "粗筛分", 10),
    ("ai_score", "细化分(AI)", 11),
    ("match_grade", "评级", 20),
    ("match_source", "评分方式", 12),
    ("concept_score", "概念分", 8),
    ("bm25_score", "语料相关", 9),
    ("city", "城市", 12),
    ("posted", "发布日期", 13),
    ("date_source", "日期来源", 12),
    ("matched_skills", "命中方向", 34),
    ("missing_skills", "未覆盖方向", 28),
    ("match_gaps", "岗位主体领域", 24),
    ("team", "团队 / 类别", 22),
    ("employment_type", "类型", 12),
    ("location", "工作地点", 26),
    ("first_seen", "首次发现", 18),
    ("url", "岗位链接", 46),
    ("description", "职位描述", 70),
    ("qualifications", "任职要求", 60),
    ("duplicates", "重复", 8),
    ("tier", "类型", 12),
    ("information", "JD 信息完整性", 20),
    ("action", "下一步", 24),
    ("route", "技术方向", 24),
    ("preferred_location", "常驻城市评估", 30),
    ("salary", "待遇核实", 36),
    ("stage", "求职进度", 18),
    ("questions", "待确认事项", 65),
    ("feedback", "人工反馈", 65),
    ("confidence", "证据状态", 45),
    ("evidence", "逐项要求与简历证据", 100),
]

# 1-based indices of a few columns that need special treatment.
_COL_SCORE = 3
_COL_RESUME = 4
_COL_AI = 5
_COL_URL = 20

_MATCH_SOURCE_LABELS = {"offline": "粗筛待复核", "llm": "粗筛+模型复核", "": "未评分"}


def _source_label(job) -> str:
    """How this score was produced, gate first (a gated job is never refined)."""
    if job.match_gate:
        return "门槛出局"
    if (job.extra or {}).get("match_evidence"):
        return "逐项证据复核"
    return _MATCH_SOURCE_LABELS.get(job.match_source, job.match_source or "")

SOURCE_LABELS = {
    "apple": "Apple",
    "pmi": "PMI",
    "keysight": "Keysight",
    "garmin": "Garmin",
    "asml": "ASML",
    "qualcomm": "Qualcomm",
    "harman": "Harman",
    "microsoft": "Microsoft",
    "plexus": "Plexus",
    "hp": "HP",
    "google": "Google",
    "nvidia": "NVIDIA",
    "meta": "Meta",
    "amazon": "Amazon",
    "bosch": "Bosch",
    "westerndigital": "Western Digital",
    "teradyne": "Teradyne",
    "celestica": "Celestica",
    "dell": "Dell",
    "zebra": "Zebra",
    "sanmina": "Sanmina",
    "siemens": "Siemens",
    "nokia": "Nokia",
    "dyson": "Dyson",
    "seagate": "Seagate",
    "logitech": "Logitech",
    "bose": "Bose",
    "sonos": "Sonos",
    "signify": "Signify",
    "shure": "Shure",
    "wsaudiology": "WS Audiology",
    "philips": "Philips",
    "bissell": "BISSELL",
    "intel": "Intel",
    "jabil": "Jabil",
    "flex": "Flex",
    "te": "TE Connectivity",
    "emerson": "Emerson",
    "ericsson": "Ericsson",
    "abb": "ABB",
    "airbus": "Airbus",
    "ti": "Texas Instruments (TI)",
    "suunto": "Suunto（中资控股）",
}

_DATE_SOURCE_LABELS = {
    "posted": "官网发布日",
    "posted_relative": "官网相对日期",
    "first_seen": "首次发现日",
    "unknown": "无日期",
}

# Grade colours reused by the Excel score cell and the HTML badge.
_GRADE_COLORS = {"A": "1E7B34", "B": "1D6FA5", "C": "9A6700", "D": "9AA0A6"}


def _fmt_date(value: Optional[str]) -> str:
    parsed = parse_date_loose(value)
    return parsed.isoformat() if parsed else ""


def _fmt_datetime(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return _dt.datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

def write_html(
    path: str,
    jobs: List[Job],
    stats: MergeStats,
    sources: Dict[str, dict],
    lookback_days: int,
    now: Optional[_dt.datetime] = None,
    resume_label: str = "",
    match_note: str = "",
    long_open_days: int = 90,
) -> str:
    now = now or utc_now()
    payload = [_job_payload(job, stats) for job in jobs]
    companies = []
    for source, state in sources.items():
        name = next((job.company for job in jobs if job.source == source),
                    SOURCE_LABELS.get(source, source))
        reference = "suunto_reference_jobs.html" if source == "suunto" else None
        if reference and not os.path.isfile(os.path.join(os.path.dirname(path), reference)):
            reference = None
        companies.append({"name": name, "source": source,
                          "notes": state.get("notes") or [], "reference": reference})
    entries = list(sources.items())
    exceptions = _exceptions(entries)
    healthy, source_total = _source_health(entries)
    generated = now.strftime("%Y-%m-%d %H:%M UTC")

    document = _HTML_TEMPLATE.format(
        window=lookback_days,
        outlet=long_open_days,
        generated=html.escape(generated),
        total=len(jobs),
        added=stats.added,
        removed=stats.removed,
        delisted=stats.delisted,
        aged=stats.aged_out,
        lookback=lookback_days,
        exceptions=exceptions,
        healthy=healthy,
        source_total=source_total,
        source_note=(
            "" if healthy == source_total
            else f'<span class="err">· {source_total - healthy} 家需要关注</span>'
        ),
        resume_note=(
            f"匹配度基于简历 <b>{html.escape(resume_label)}</b> —— {html.escape(match_note)}"
            if resume_label
            else "未找到简历，匹配度暂不可用"
        ),
        data=json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c"),
        companies=json.dumps(companies, ensure_ascii=False).replace("<", "\\u003c"),
    )

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(document)
    return path


def _tier_label(job: Job) -> str:
    """Human label for the new/long-open tier, used by the Excel export."""
    extra = job.extra or {}
    if extra.get("tier") != "long":
        return "新岗位"
    age = extra.get("age_days")
    return f"长期在招({age}天)" if age is not None else "长期在招"


def _job_payload(job: Job, stats: MergeStats) -> dict:
    effective = job.effective_date()
    decision = (job.extra or {}).get("decision") or {}
    pending = decision.get("information_status") == "needs_jd" and not job.match_gate
    is_new = bool(stats.added) and job.first_seen and _is_recent(job.first_seen)
    return {
        "decision": decision,
        "role_fit": (job.extra or {}).get("role_fit", {}),
        "evidence": (job.extra or {}).get("match_evidence", {}),
        "information": decision.get("information", ""),
        "action": decision.get("action", ""),
        "company": job.company,
        "source": job.source,
        "title": job.title,
        "city": job.city or "—",
        "location": job.location or "—",
        "posted": effective.isoformat() if effective else "",
        "date_source": _DATE_SOURCE_LABELS.get(job.date_source, job.date_source),
        "team": job.team or "—",
        "employment_type": job.employment_type or "—",
        "first_seen": _fmt_datetime(job.first_seen),
        "url": job.url,
        "description": job.description or "",
        "qualifications": job.qualifications or "",
        "summary": job.summary(260),
        "is_new": is_new,
        "extra": {k: v for k, v in (job.extra or {}).items() if v},
        "match": job.match_score if job.match_grade and not pending else "",
        "grade": job.match_grade,
        "grade_label": job.match_label,
        # 两层打分：粗筛分（每个岗位都有）与细化分（只有送判过的岗位才有），
        # 最终匹配度是两者按权重合成的统一分。
        "stage1_score": job.match_stage1_score if job.match_grade and not pending else "",
        "stage1_grade": grade_for(job.match_stage1_score) if job.match_grade else "",
        "gate": job.match_gate or "",
        "resume_score": job.match_resume_score if job.match_grade else "",
        "resume_reason": job.match_resume_reason or "",
        "ai_score": job.match_ai_score if job.match_source == "llm" or job.match_ai_score else "",
        "ai_grade": grade_for(job.match_ai_score) if job.match_source == "llm" or job.match_ai_score else "",
        "ai_reason": job.match_ai_reason or "",
        "matched": job.matched_skills or [],
        "missing": job.missing_skills or [],
        "gaps": job.match_gaps or [],
        "match_reason": job.match_reason or "",
        "match_source": _source_label(job),
        "concept_score": job.match_concept_score,
        "bm25_score": job.match_bm25_score,
        "duplicates": len((job.extra or {}).get("duplicate_ids") or []),
        "tier": (job.extra or {}).get("tier", "new"),
        "age_days": (job.extra or {}).get("age_days"),
    }


def _is_recent(iso_value: str, hours: int = 36) -> bool:
    try:
        stamp = _dt.datetime.fromisoformat(iso_value)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_dt.timezone.utc)
    return (utc_now() - stamp) <= _dt.timedelta(hours=hours)


def _exceptions(entries: List[tuple]) -> str:
    """Render only the sources that need attention.

    The report used to list every source with a green dot. That stops scaling as
    companies are added — 26 rows of "正常" is noise that pushes the job table
    down the page. Healthy sources are now silent; only failures and partial
    (time-budgeted) scans appear.
    """
    order = ["apple", "google", "nvidia", "meta", "amazon", "pmi", "keysight", "garmin",
             "asml", "qualcomm", "harman", "microsoft", "hp", "plexus", "bosch",
             "westerndigital", "teradyne", "celestica", "dell", "zebra", "sanmina",
             "siemens", "nokia", "dyson", "seagate", "logitech", "bose", "sonos", "signify", "shure", "wsaudiology", "philips", "bissell", "intel", "jabil", "flex", "te", "emerson", "ericsson", "abb", "airbus", "ti"]
    entries = sorted(entries, key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)

    rows = []
    for name, state in entries:
        ok = state.get("ok")
        partial = state.get("partial")
        if ok and not partial and not state.get("notes"):
            continue  # healthy sources are not rendered at all

        label = SOURCE_LABELS.get(name, name)
        scanned = state.get("scanned", 0)
        when = _fmt_datetime(state.get("last_run"))

        if ok and not partial:
            badge, title = "warn", "来源提示"
            note = html.escape("；".join(map(str, state.get("notes") or [])))
        elif partial and ok:
            badge, title = "warn", "部分结果"
            note = "达到时间预算，本次不删除该公司的岗位"
        elif partial:
            badge, title = "warn", "超时且无结果"
            note = "本次未能取到数据"
        else:
            badge, title = "bad", "抓取失败"
            note = html.escape(str(state.get("error", ""))[:200]) or "未取得数据"

        note_class = "muted" if ok and not partial else "err"
        rows.append(
            f'<div class="src"><span class="dot {badge}"></span>'
            f'<strong>{html.escape(label)}</strong>'
            f'<span class="muted">{title} · 扫描 {scanned} 条 · {html.escape(when)}</span>'
            f'<span class="{note_class}">{note}</span></div>'
        )
    return "\n".join(rows)


def _source_health(entries: List[tuple]) -> tuple:
    """(healthy, total) source counts, for the single summary line."""
    total = len(entries)
    healthy = sum(1 for _n, st in entries if st.get("ok") and not st.get("partial"))
    return healthy, total


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>目标公司岗位汇总 · 上海 / 深圳</title>
<style>
  :root {{
    --bg:#f5f6f8; --card:#ffffff; --ink:#16181d; --muted:#6b7280;
    --line:#e4e7ec; --accent:#2b6cb0; --ok:#16a34a; --bad:#dc2626; --new:#b45309;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink);
    font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif; }}
  header {{ background:#fff; border-bottom:1px solid var(--line); padding:22px 28px 18px; }}
  h1 {{ margin:0 0 6px; font-size:21px; letter-spacing:-.01em; }}
  .sub {{ color:var(--muted); font-size:13px; }}
  .stats {{ display:flex; gap:22px; flex-wrap:wrap; margin:16px 0 0; }}
  .stat {{ background:var(--bg); border:1px solid var(--line); border-radius:10px; padding:9px 15px; min-width:96px; }}
  .stat b {{ display:block; font-size:20px; line-height:1.2; }}
  .stat span {{ color:var(--muted); font-size:12px; }}
  .srcs {{ margin-top:16px; display:flex; flex-direction:column; gap:6px; }}
  .src {{ display:flex; align-items:center; gap:9px; font-size:13px; flex-wrap:wrap; }}
  .dot {{ width:9px; height:9px; border-radius:50%; flex:none; }}
  .dot.ok {{ background:var(--ok); }} .dot.bad {{ background:var(--bad); }}
  .dot.warn {{ background:#d97706; }}
  .err {{ color:var(--bad); font-size:12px; }}
  .muted {{ color:var(--muted); }}
  main {{ padding:20px 28px 60px; }}
  .toolbar {{ display:flex; gap:10px; flex-wrap:wrap; align-items:center; margin-bottom:14px; }}
  input[type=search], select {{ padding:8px 11px; border:1px solid var(--line); border-radius:8px;
    background:#fff; font-size:14px; color:var(--ink); }}
  input[type=search] {{ min-width:260px; }}
  .chips {{ display:flex; gap:6px; flex-wrap:wrap; }}
  .chip {{ border:1px solid var(--line); background:#fff; border-radius:20px; padding:6px 13px;
    font-size:13px; cursor:pointer; user-select:none; }}
  .chip.on {{ background:var(--accent); border-color:var(--accent); color:#fff; }}
  .tag.long {{ background:#fff4e5; color:#8a5300; border:1px solid #ffd9a8; }}
  /* Excel 式列筛选 */
  .fbtn {{ display:inline-block; margin-left:5px; padding:1px 6px; border-radius:5px;
    color:#64748b; font-size:11px; line-height:1.4; cursor:pointer;
    border:1px solid var(--line); background:#fff; }}
  .fbtn:hover {{ background:#e8eef7; color:var(--accent); border-color:var(--accent); }}
  .fbtn.on {{ background:var(--accent); color:#fff; border-color:var(--accent); }}
  .fpop {{ position:absolute; z-index:60; min-width:230px; max-width:340px; background:#fff;
    border:1px solid var(--line); border-radius:10px; box-shadow:0 10px 30px rgba(16,24,40,.14);
    padding:10px; display:none; }}
  .fpop.open {{ display:block; }}
  /* Scope to the search box: a bare `.fpop input` also hits the checkboxes,
     gives them width:100% and breaks the flex row (checkbox pushed away from
     its label). */
  .fpop input[type=search] {{ width:100%; padding:6px 9px; margin-bottom:7px; }}
  .fpop input[type=checkbox] {{ width:auto; flex:none; margin:0; }}
  .fpop .fhead {{ display:flex; justify-content:space-between; align-items:center;
    font-size:12px; margin-bottom:6px; }}
  .fpop .fhead a {{ color:var(--accent); cursor:pointer; text-decoration:none; }}
  .fpop .flist {{ max-height:250px; overflow:auto; border-top:1px solid var(--line); padding-top:6px; }}
  .fpop label {{ display:flex; align-items:center; gap:7px; padding:3px 2px; font-size:13px;
    cursor:pointer; border-radius:5px; }}
  .fpop label:hover {{ background:#f6f8fa; }}
  .fpop label .n {{ margin-left:auto; color:var(--muted); font-size:11px; }}
  .fpop .fempty {{ color:var(--muted); font-size:12px; padding:6px 2px; }}
  .count {{ color:var(--muted); font-size:13px; margin-left:auto; }}
  .company-notice {{ margin:0 0 14px; padding:14px 16px; background:#fff8eb;
    border:1px solid #ecd8b7; border-radius:10px; overflow-wrap:anywhere; }}
  .company-notice p {{ margin:5px 0; }}
  .company-notice a {{ display:inline-block; margin-top:5px; color:var(--accent); }}
  .legend {{ font-size:12px; color:var(--muted); margin:0 0 12px; }}
  .legend b {{ font-weight:600; }}
  .gA {{ color:#1E7B34; }} .gB {{ color:#1D6FA5; }} .gC {{ color:#9A6700; }} .gD {{ color:#9AA0A6; }}
  .badge {{ display:inline-block; min-width:34px; text-align:center; font-weight:700;
    border-radius:6px; padding:2px 7px; font-size:13px; color:#fff; }}
  .badge.A {{ background:#1E7B34; }} .badge.B {{ background:#1D6FA5; }}
  .badge.C {{ background:#9A6700; }} .badge.D {{ background:#9AA0A6; }}
  .badge.na {{ background:#e5e7eb; color:#9AA0A6; }}
  .grade {{ font-size:11px; color:var(--muted); display:block; margin-top:2px; }}
  .skill {{ display:inline-block; font-size:12px; padding:2px 8px; border-radius:999px;
    margin:2px 4px 2px 0; background:#e8f2ea; color:#1E7B34; }}
  .skill.gap {{ background:#fdeaea; color:#b3261e; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line);
    border-radius:12px; overflow:hidden; }}
  th, td {{ text-align:left; padding:11px 13px; border-bottom:1px solid var(--line); vertical-align:top; }}
  th {{ background:#fafbfc; font-size:12px; text-transform:uppercase; letter-spacing:.05em;
    color:var(--muted); cursor:pointer; white-space:nowrap; position:sticky; top:0; }}
  tbody tr.job:hover {{ background:#fafbfc; }}
  tbody tr.detail {{ display:none; background:#fcfcfd; }}
  tbody tr.detail.open {{ display:table-row; }}
  tbody tr.detail td {{ padding:18px 22px; }}
  .co {{ font-weight:600; white-space:nowrap; }}
  .ttl {{ font-weight:600; }}
  .ttl a {{ color:var(--ink); text-decoration:none; }}
  .ttl a:hover {{ color:var(--accent); text-decoration:underline; }}
  .tag {{ display:inline-block; font-size:11px; padding:1px 7px; border-radius:999px;
    background:#eef2f7; color:#475569; margin-left:7px; vertical-align:1px; }}
  .tag.new {{ background:#fef3c7; color:var(--new); font-weight:600; }}
  .tag.un {{ background:#f1f5f9; color:#64748b; }}
  .desc {{ white-space:pre-wrap; max-width:1100px; font-size:14px; }}
  .block {{ margin-bottom:16px; }}
  .block h4 {{ margin:0 0 6px; font-size:13px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); }}
  .empty {{ padding:40px; text-align:center; color:var(--muted); background:#fff;
    border:1px solid var(--line); border-radius:12px; }}
  a.link {{ color:var(--accent); }}
</style>
</head>
<body>
<header>
  <h1>目标公司岗位汇总 · 上海 / 深圳</h1>
  <div class="sub">新岗位 ≤{lookback} 天 ｜ 长期在招 {lookback}-{outlet} 天 · 生成时间 {generated}</div>
  <div class="stats">
    <div class="stat"><b>{total}</b><span>在库岗位</span></div>
    <div class="stat"><b>{added}</b><span>本次新增</span></div>
    <div class="stat"><b>{delisted}</b><span>已下线删除</span></div>
    <div class="stat"><b>{aged}</b><span>超期删除</span></div>
  </div>
  <div class="sub" style="margin-top:8px">
    来源 {healthy}/{source_total} 家正常
    {source_note}
  </div>
  <div class="srcs" id="srcs">
{exceptions}
  </div>
</header>
<main>
  <div class="toolbar">
    <input type="search" id="q" placeholder="搜索职位 / 团队 / 描述…">
    <label class="chip" id="newOnly">只看本次新增</label>
    <label class="chip" id="tierNew">只看新岗位（≤{window}天）</label>
    <label class="chip" id="tierLong">只看长期在招（{window}-{outlet}天）</label>
    <label class="chip" id="strongOnly">只看 B 级以上</label>
    <button class="chip" id="resetAll" title="清除全部筛选与排序，恢复默认视图">清除筛选</button>
    <label class="chip" id="homeOnly">只看优先城市</label>
    <label class="chip" id="needsJdOnly">只看待补齐 JD</label>
    <label class="chip" id="relatedOnly">只看 MTE 及相关岗位</label>
    <button class="chip" id="decisionSort">按 MTE 择业顺序</button>
    <span class="count" id="count"></span>
  </div>
  <div class="company-notice" id="companyNotice" role="status" hidden></div>
  <div class="legend">
    {resume_note}<br>
    技术分不代表录用概率。JD 不完整的岗位标记为「待补齐」，优先城市不代表团队或待遇已确认。<br>
    择业顺序：先按技术评估分组，已复核强匹配优先，再看 MTE 主线及相关方向、优先城市、技术分；待补齐 JD 保留待查。<br>
    <b>粗筛分</b> = 概念匹配 + BM25 + MTE 职责召回，最高 68；仅用于排队，不能代替必需条件复核 ·
    <b>细化分</b> = 逐项引用 JD 与简历，区分直接证据、可迁移、未体现；核心职责权重4、必需3、优选1 ·
    <b>参考分</b> = 新版证据复核分（不再混入粗筛）；未复核显示粗筛候选。旧版自定义模型接口仍可按配置混合。
    <br>上述映射是筛选规则，未按录用结果做统计校准；分数不表示要求覆盖百分比。模型复核也需要人工核对。
    <br>
    <b class="gA">A ≥70 技术强匹配</b> ·
    <b class="gB">B 50–69 较匹配</b> ·
    <b class="gC">C 30–49 一般</b> ·
    <b class="gD">D &lt;30 弱匹配</b>
    &nbsp;｜&nbsp;点「参考分」「粗筛分」「细化分」表头可分别排序
  </div>
  <table>
    <thead><tr>
      <th data-k="match"><span class="thlabel">参考分</span></th>
      <th data-k="company"><span class="thlabel">公司</span><span class="fbtn" data-col="company" title="筛选公司">▾</span></th>
      <th data-k="title"><span class="thlabel">职位</span></th>
      <th data-k="information"><span class="thlabel">JD 信息</span></th>
      <th data-k="action"><span class="thlabel">下一步</span></th>
      <th data-k="stage1"><span class="thlabel">粗筛分</span></th>
      <th data-k="ai"><span class="thlabel">细化分</span></th>
      <th data-k="city"><span class="thlabel">城市</span><span class="fbtn" data-col="city" title="筛选城市">▾</span></th>
      <th data-k="posted"><span class="thlabel">发布日期</span></th>
      <th data-k="team"><span class="thlabel">团队</span><span class="fbtn" data-col="team" title="筛选团队">▾</span></th>
      <th data-k="location"><span class="thlabel">工作地点</span></th>
      <th></th>
    </tr></thead>
    <tbody id="rows"></tbody>
  </table>
  <div class="empty" id="empty" style="display:none">没有符合条件的岗位</div>
  <div class="fpop" id="fpop"></div>
</main>
<script>
const JOBS = {data};
const MONITORED_COMPANIES = {companies};
// Default: newest first (sortDir -1 = descending).
let newOnly = false, strongOnly = false, tierFilter = "", sortKey = "posted", sortDir = -1;
//: URL of the expanded detail row, and the scroll offset — both are lost on a
//: viewer-caused reload, which is what made a reload feel like being "cut away"
//: from the posting being read.
let homeOnly = false, needsJdOnly = false, relatedOnly = false;
let openKey = null;
let restorePosition = true;

// ---------------------------------------------------------------- 列筛选
// Excel 式：点表头的小箭头弹出勾选列表，支持搜索和多选。
// 公司会越来越多，chip 平铺放不下，所以改成按列组织。
const COLS = {{
  company: {{ label: "公司", values: () => JOBS.map(j => j.company) }},
  city:    {{ label: "城市", values: () => JOBS.flatMap(j => (j.city||"").split("/").map(s=>s.trim())).filter(Boolean) }},
  team:    {{ label: "团队", values: () => JOBS.map(j => j.team).filter(v => v && v !== "—") }},
}};
// null = 未筛选（全选）；Set = 只保留集合内的值
const SEL = {{ company: null, city: null, team: null }};

function distinctValues(col) {{
  const counts = new Map();
  COLS[col].values().forEach(v => counts.set(v, (counts.get(v) || 0) + 1));
  if (col === "company") {{
    MONITORED_COMPANIES.forEach(company => {{
      if (!counts.has(company.name)) counts.set(company.name, 0);
    }});
  }}
  return [...counts.entries()].sort((a, b) =>
    a[0].localeCompare(b[0], "zh-Hans-CN"));
}}

function closePops() {{
  document.querySelectorAll(".fpop.open").forEach(p => p.classList.remove("open"));
}}

function openPop(col, anchor) {{
  closePops();
  const pop = document.getElementById("fpop");
  pop.innerHTML = "";
  pop.dataset.col = col;

  const head = document.createElement("div");
  head.className = "fhead";
  const all = document.createElement("a"); all.textContent = "全选";
  const none = document.createElement("a"); none.textContent = "清空";
  const cnt = document.createElement("span"); cnt.className = "muted";
  head.append(all, none, cnt);
  pop.appendChild(head);

  const box = document.createElement("input");
  box.type = "search"; box.placeholder = "搜索…";
  pop.appendChild(box);

  const list = document.createElement("div");
  list.className = "flist";
  pop.appendChild(list);

  const entries = distinctValues(col);
  const chosen = SEL[col] ? new Set(SEL[col]) : new Set(entries.map(e => e[0]));
  const boxes = new Map();

  function paint() {{
    const qq = box.value.trim().toLowerCase();
    list.innerHTML = "";
    boxes.clear();
    let shown = 0;
    entries.forEach(([val, n]) => {{
      if (qq && !String(val).toLowerCase().includes(qq)) return;
      shown++;
      const lab = document.createElement("label");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = chosen.has(val);
      cb.onchange = () => {{
        if (cb.checked) chosen.add(val); else chosen.delete(val);
        apply();
      }};
      const span = document.createElement("span"); span.textContent = val;
      const num = document.createElement("span"); num.className = "n"; num.textContent = n;
      lab.append(cb, span, num);
      list.appendChild(lab);
      boxes.set(val, cb);
    }});
    if (!shown) {{
      const e = document.createElement("div");
      e.className = "fempty"; e.textContent = "没有匹配的值";
      list.appendChild(e);
    }}
    cnt.textContent = chosen.size + "/" + entries.length;
  }}

  function apply() {{
    // 全选等同于不筛选，这样新增的公司不会被自动排除掉
    SEL[col] = (chosen.size === entries.length) ? null : new Set(chosen);
    const btn = document.querySelector('.fbtn[data-col="' + col + '"]');
    if (btn) btn.classList.toggle("on", SEL[col] !== null);
    cnt.textContent = chosen.size + "/" + entries.length;
    render();
  }}

  all.onclick = () => {{ entries.forEach(([v]) => chosen.add(v)); paint(); apply(); }};
  none.onclick = () => {{ chosen.clear(); paint(); apply(); }};
  box.oninput = paint;

  // 定位到表头下方
  const r = anchor.getBoundingClientRect();
  pop.classList.add("open");
  pop.style.left = Math.max(8, Math.min(r.left + window.scrollX - 10,
      window.scrollX + document.documentElement.clientWidth - pop.offsetWidth - 12)) + "px";
  pop.style.top = (r.bottom + window.scrollY + 6) + "px";

  paint();
}}

document.querySelectorAll(".fbtn").forEach(btn => {{
  btn.onclick = (ev) => {{
    ev.stopPropagation();
    const pop = document.getElementById("fpop");
    if (pop.classList.contains("open") && pop.dataset.col === btn.dataset.col) {{
      closePops();
    }} else {{
      openPop(btn.dataset.col, btn);
    }}
  }};
}});

document.addEventListener("click", (ev) => {{
  if (!ev.target.closest(".fpop") && !ev.target.closest(".fbtn")) closePops();
}});
window.addEventListener("resize", closePops);

function matches(j) {{
  const d = j.decision || {{}};
  if (relatedOnly && !(j.role_fit || {{}}).related) return false;
  if (homeOnly && d.location_rank !== 0) return false;
  if (needsJdOnly && d.information_status !== "needs_jd") return false;
  if (SEL.company && !SEL.company.has(j.company)) return false;
  if (SEL.city) {{
    const jc = (j.city||"").split("/").map(s => s.trim()).filter(Boolean);
    if (!jc.some(c => SEL.city.has(c))) return false;
  }}
  if (SEL.team && !SEL.team.has(j.team)) return false;
  if (newOnly && !j.is_new) return false;
  if (strongOnly && (!["A","B"].includes(j.grade) || d.information_status === "needs_jd")) return false;
  if (tierFilter && (j.tier || "new") !== tierFilter) return false;
  const q = document.getElementById("q").value.trim().toLowerCase();
  if (q) {{
    const hay = (j.title+" "+j.team+" "+j.location+" "+j.description+" "+j.qualifications
                 +" "+(j.matched||[]).join(" ")+" "+(j.missing||[]).join(" ")).toLowerCase();
    if (!hay.includes(q)) return false;
  }}
  return true;
}}

// 表头 data-k → JOBS 里的字段名。少了这层映射，排序会去读 a["ai"]（undefined），
// 所有行都被当成同一个值，于是「点表头没反应」。
const SORT_FIELDS = {{ match: "match", stage1: "stage1_score", ai: "ai_score" }};

function sortField(k) {{ return SORT_FIELDS[k] || k; }}

function compareJobs(a, b) {{
  if (sortKey === "decision") {{
    const x = a.decision || {{}}, y = b.decision || {{}};
    return ((x.rank ?? 2) - (y.rank ?? 2))
        || ((x.evidence_rank ?? 2) - (y.evidence_rank ?? 2))
        || ((x.route_rank ?? 4) - (y.route_rank ?? 4))
        || ((x.location_rank ?? 1) - (y.location_rank ?? 1))
        || (Number(b.match || 0) - Number(a.match || 0))
        || a.title.localeCompare(b.title);
  }}
  if (sortKey === "information" || sortKey === "action") {{
    return String((a.decision || {{}})[sortKey] || "").localeCompare(
        String((b.decision || {{}})[sortKey] || "")) * sortDir;
  }}
  const field = sortField(sortKey);
  const numeric = Object.prototype.hasOwnProperty.call(SORT_FIELDS, sortKey);
  let x = a[field], y = b[field];
  if (numeric) {{
    // 未评分不是 0 分：AI 分「—」的行无论升序降序都排在最后。
    const xn = (x === "" || x === undefined || x === null) ? null : Number(x);
    const yn = (y === "" || y === undefined || y === null) ? null : Number(y);
    if (xn === null || yn === null) {{
      if (xn === yn) return (a.title || "").localeCompare(b.title || "");
      return xn === null ? 1 : -1;
    }}
    if (xn === yn) return (a.title || "").localeCompare(b.title || "");
    return (xn < yn ? -1 : 1) * sortDir;
  }}
  x = x || ""; y = y || "";
  if (x === y) return (a.title || "").localeCompare(b.title || "");
  // sortDir: -1 = descending (newest / highest first), 1 = ascending.
  return (x < y ? -1 : 1) * sortDir;
}}

function selectedCompanyNotice() {{
  if (!SEL.company || SEL.company.size !== 1) return null;
  const name = [...SEL.company][0];
  if (JOBS.some(job => job.company === name)) return null;
  return MONITORED_COMPANIES.find(company => company.name === name) || null;
}}

function renderCompanyNotice() {{
  const element = document.getElementById("companyNotice");
  const company = selectedCompanyNotice();
  element.hidden = !company;
  element.innerHTML = company ? '<strong>' + esc(company.name) + '：暂无当前时间窗口内的岗位</strong>'
    + '<p>该公司已纳入监控，后续发现符合时间窗口的职位会显示在主列表。</p>'
    + company.notes.map(note => '<p>' + esc(note) + '</p>').join('')
    + (company.reference ? '<a href="' + esc(company.reference)
      + '" target="_blank" rel="noopener">查看历史职位参考（在招状态待确认） ↗</a>' : '') : '';
}}

function render() {{
  const list = JOBS.filter(matches).sort(compareJobs);
  renderCompanyNotice();
  applySortIndicator();
  const rows = document.getElementById("rows");
  rows.innerHTML = "";
  list.forEach((j, i) => {{
    const tr = document.createElement("tr");
    tr.className = "job";
    const badge = j.is_new ? '<span class="tag new">NEW</span>' : '';
    const un = (j.date_source === "首次发现日") ? '<span class="tag un">首见日</span>' : '';
    const dup = j.duplicates ? '<span class="tag" title="同一岗位的其它挂出记录，已合并">同岗 +'+j.duplicates+'</span>' : '';
    const longOpen = (j.tier === "long")
        ? '<span class="tag long" title="该岗位已挂出较久。资深岗位在招周期通常较长，挂出时长无法证明竞争大小或招聘预算，需要核实岗位是否仍有效">已挂 '+(j.age_days==null?"?":j.age_days)+' 天</span>'
        : '';
    const pending = (j.decision || {{}}).information_status === "needs_jd" && !j.gate;
    const matchCell = pending ? '<span class="badge na">待补齐</span>' : (j.match === "" || j.match === undefined)
      ? '<span class="badge na">—</span>'
      : '<span class="badge '+esc(j.grade)+'" title="技术证据匹配分；实际计算过程见详情">'
          +esc(j.match)+'</span>'
        + '<span class="grade">'+esc(j.grade)+'</span>'
        + ((j.ai_score === "" || j.ai_score === undefined) && !j.gate ? '<span class="tag un">待复核</span>' : '');
    const stage1Cell = (j.stage1_score === "" || j.stage1_score === undefined)
      ? '<span class="badge na">—</span>'
      : '<span class="badge '+esc(j.stage1_grade)+'" title="粗筛：门槛 + 概念匹配 + BM25">'
          +esc(j.stage1_score)+'</span>';
    const aiCell = (j.ai_score === "" || j.ai_score === undefined)
      ? '<span class="badge na" title="本次未做模型细化，具体原因需结合 JD、门槛与运行日志判断">—</span>'
      : '<span class="badge '+esc(j.ai_grade)+'" title="细化分：大模型读 JD 后的判断">'
          +esc(j.ai_score)+'</span>';
    tr.innerHTML =
      '<td style="white-space:nowrap">'+matchCell+'</td>' +
      '<td class="co">'+esc(j.company)+'</td>' +
      '<td class="ttl"><a href="'+esc(j.url)+'" target="_blank" rel="noopener">'+esc(j.title)+'</a>'+badge+longOpen+dup+'</td>' +
      '<td>'+esc((j.decision || {{}}).information || '未评估')+'</td>' +
      '<td>'+esc((j.decision || {{}}).action || '待评估')+'</td>' +
      '<td style="white-space:nowrap">'+stage1Cell+'</td>' +
      '<td style="white-space:nowrap">'+aiCell+'</td>' +
      '<td>'+esc(j.city)+'</td>' +
      '<td>'+esc(j.posted)+un+'</td>' +
      '<td>'+esc(j.team)+'</td>' +
      '<td>'+esc(j.location)+'</td>' +
      '<td style="white-space:nowrap"><span class="link">详情 ▾</span></td>';
    const det = document.createElement("tr");
    det.className = "detail";
    det.innerHTML = '<td colspan="12">' + detailHtml(j) + '</td>';
    tr.dataset.k = j.url;
    if (openKey && openKey === j.url) det.classList.add("open");
    tr.onclick = (e) => {{
      if (e.target.tagName === "A") return;
      const nowOpen = det.classList.toggle("open");
      openKey = nowOpen ? j.url : null;
      saveState();
    }};
    rows.appendChild(tr); rows.appendChild(det);
  }});
  document.getElementById("count").textContent = list.length + " / " + JOBS.length + " 个岗位";
  document.getElementById("empty").style.display = list.length ? "none" : "block";

  // Put the reader back where they were. Only on the first render: doing it on
  // every render would fight the user as they scroll.
  if (restorePosition) {{
    restorePosition = false;
    const open = openKey && rows.querySelector('tr.job[data-k="' + CSS.escape(openKey) + '"]');
    if (open) {{
      open.scrollIntoView({{block: "center"}});
    }} else {{
      let y = 0;
      try {{ y = parseInt(localStorage.getItem(SCROLL_KEY) || "0", 10) || 0; }} catch (e) {{}}
      if (y > 0) window.scrollTo(0, y);
    }}
  }}
  saveState();
}}

function detailHtml(j) {{
  let h = "";
  const d = j.decision || {{}};
  if (d.action) {{
    h += '<div class="block"><h4>择业条件与待确认事项</h4><div>'
      + esc(d.information) + '：' + esc(d.information_reason) + '</div><div>'
      + esc(d.route) + ' ｜ ' + esc(d.location) + ' ｜ ' + esc(d.salary)
      + ' ｜ 求职进度：' + esc(d.stage) + '</div>'
      + '<ul>' + (d.questions || []).map(q => '<li>'+esc(q)+'</li>').join('') + '</ul>'
      + (d.feedback ? '<div>人工反馈：'+esc(d.feedback)+'（来源：'+esc(d.evidence_source)+'）</div>' : '')
      + '</div>';
  }}
  const route = j.role_fit || {{}};
  h += '<div class="block"><h4>岗位方向与判断依据</h4><div>' + esc(route.label || '待识别')
    + ' ｜ ' + esc(route.confidence || '') + '</div>'
    + (route.evidence || []).map(q => '<div class="muted">JD：' + esc(q) + '</div>').join('') + '</div>';
  const review = j.evidence || {{}};
  if ((review.requirements || []).length) {{
    h += '<div class="block"><h4>逐项要求与简历证据</h4><div>' + esc(review.confidence)
      + '</div><div class="muted">' + esc(review.rubric) + '</div>'
      + review.requirements.map(r => '<div style="margin-top:12px"><b>'
        + esc(({{responsibility:'核心职责', essential:'必需条件', preferred:'优选'}})[r.kind])
        + ' · ' + esc(r.label) + '</b><div>JD：' + esc(r.jd_quote) + '</div>'
        + '<div>简历：' + esc(r.resume_quote || '未找到明确证据，需核实')
        + '</div><div class="muted">' + esc(r.explanation) + '</div></div>').join('') + '</div>';
  }}
  if (j.stage1_score !== "" && j.stage1_score !== undefined) {{
    // 两层：粗筛分每个岗位都有；细化分只有达到阈值、或是新发现的岗位才有。
    h += '<div class="block"><h4>粗筛分（离线，全部岗位）</h4>' +
      '<div><span class="badge '+esc(j.stage1_grade)+'">'+esc(j.stage1_score)+'</span>' +
      '<span class="muted" style="margin-left:8px;font-size:12px">原始离线分 '+esc(j.resume_score)+
      '（概念 '+esc(j.concept_score)+' ｜ 语料 '+esc(j.bm25_score)+'）；仅表示技术证据重合度</span></div>' +
      (j.gate ? '<div class="muted" style="margin-top:6px;color:#b45309">门槛出局：'+esc(j.gate)+'</div>' : '') +
      (j.resume_reason ? '<div class="muted" style="margin-top:6px">'+esc(j.resume_reason)+'</div>' : '') +
      '</div>';

    h += '<div class="block"><h4>细化分（大模型读 JD）</h4>';
    if (j.ai_score !== "" && j.ai_score !== undefined) {{
      h += '<div><span class="badge '+esc(j.ai_grade)+'">'+esc(j.ai_score)+'</span>' +
        (j.ai_reason ? '<span class="muted" style="margin-left:8px">'+esc(j.ai_reason)+'</span>' : '') +
        '</div>';
    }} else {{
      h += '<div class="muted">未做细化；可能为信息不足、门槛不符、阈值或预算限制，或模型未启用</div>';
    }}
    h += '</div>';

    h += '<div class="block"><h4>技术参考分（'+esc(j.match_source || "粗筛待复核")+'）</h4>' +
      '<div><span class="badge '+esc(j.grade)+'">'+esc(j.match)+'</span> ' +
      '<b class="g'+esc(j.grade)+'">'+esc(j.grade_label||j.grade)+'</b></div>';
    if ((j.matched||[]).length) {{
      h += '<div style="margin-top:8px"><span class="muted">命中方向：</span>' +
           j.matched.map(s => '<span class="skill">'+esc(s)+'</span>').join('') + '</div>';
    }}
    if ((j.missing||[]).length) {{
      h += '<div style="margin-top:6px"><span class="muted">岗位涉及但简历未体现：</span>' +
           j.missing.map(s => '<span class="skill gap">'+esc(s)+'</span>').join('') + '</div>';
    }}
    if ((j.gaps||[]).length) {{
      h += '<div style="margin-top:6px"><span class="muted">岗位主体领域（与简历不同）：</span>' +
           j.gaps.map(s => '<span class="skill gap">'+esc(s)+'</span>').join('') + '</div>';
    }}
    h += '</div>';
  }}
  h += '<div class="block"><h4>岗位信息</h4><div>' +
    '城市：'+esc(j.city)+' ｜ 工作地点：'+esc(j.location)+' ｜ 类型：'+esc(j.employment_type) +
    ' ｜ 发布日期：'+esc(j.posted)+' ('+esc(j.date_source)+') ｜ 首次发现：'+esc(j.first_seen) + '</div>' +
    '<div style="margin-top:6px"><a class="link" href="'+esc(j.url)+'" target="_blank" rel="noopener">'+esc(j.url)+'</a></div></div>';
  const ex = Object.entries(j.extra||{{}}).filter(([k,v]) => v && !["externalPath","postedOn","detail_fetched","decision","jd_information","role_fit","match_evidence","match_version"].includes(k));
  if (ex.length) h += '<div class="block"><h4>其他</h4><div>' + ex.map(([k,v]) => esc(k)+'：'+esc(String(v))).join(' ｜ ') + '</div></div>';
  if (j.description) h += '<div class="block"><h4>职位描述</h4><div class="desc">'+esc(j.description)+'</div></div>';
  if (j.qualifications) h += '<div class="block"><h4>任职要求</h4><div class="desc">'+esc(j.qualifications)+'</div></div>';
  return h;
}}

function esc(s) {{ return String(s==null?"":s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[c]); }}

document.getElementById("q").oninput = render;
document.getElementById("homeOnly").onclick = () => {{
  homeOnly = !homeOnly; document.getElementById("homeOnly").classList.toggle("on", homeOnly); render();
}};
document.getElementById("needsJdOnly").onclick = () => {{
  needsJdOnly = !needsJdOnly; document.getElementById("needsJdOnly").classList.toggle("on", needsJdOnly); render();
}};
document.getElementById("relatedOnly").onclick = () => {{
  relatedOnly = !relatedOnly; document.getElementById("relatedOnly").classList.toggle("on", relatedOnly); render();
}};
document.getElementById("decisionSort").onclick = () => {{ sortKey = "decision"; render(); }};
const nEl = document.getElementById("newOnly");
nEl.onclick = () => {{ newOnly = !newOnly; nEl.classList.toggle("on", newOnly); render(); }};
const sEl = document.getElementById("strongOnly");
sEl.onclick = () => {{ strongOnly = !strongOnly; sEl.classList.toggle("on", strongOnly); render(); }};
const tNew = document.getElementById("tierNew"), tLong = document.getElementById("tierLong");
function setTier(v) {{
  tierFilter = (tierFilter === v) ? "" : v;
  tNew.classList.toggle("on", tierFilter === "new");
  tLong.classList.toggle("on", tierFilter === "long");
  render();
}}
tNew.onclick = () => setTier("new");
tLong.onclick = () => setTier("long");
function thLabel(th) {{
  const s = th.querySelector(".thlabel");
  return s ? s.textContent : th.textContent;
}}
document.querySelectorAll("th[data-k]").forEach(th => {{
  th.dataset.label = thLabel(th);
  th.onclick = () => {{
    const k = th.dataset.k;
    if (sortKey === k) sortDir = -sortDir;
    else {{ sortKey = k; sortDir = (k === "posted" || k === "match" || k === "resume" || k === "ai") ? -1 : 1; }}
    render();
  }};
}});

function applySortIndicator() {{
  document.getElementById("decisionSort").classList.toggle("on", sortKey === "decision");
  document.querySelectorAll("th[data-k]").forEach(th => {{
    const base = th.dataset.label || thLabel(th);
    const text = base + (th.dataset.k === sortKey ? (sortDir === -1 ? " ▼" : " ▲") : "");
    // Update only the label span: assigning th.textContent would delete the
    // column-filter button that lives inside the same header cell.
    const span = th.querySelector(".thlabel");
    if (span) span.textContent = text;
    else th.textContent = text;
  }});
}}

// ------------------------------------------------------- 状态记忆
// The page can be re-rendered or reloaded by the viewer (tab discarded under
// memory pressure, a preview pane refreshing), which silently threw away the
// filters and sort order the user had just set. Persisting them means a reload
// comes back to the same view instead of the default one.
const STATE_KEY = "jobseeker.ui.v1";
const SCROLL_KEY = "jobseeker.scroll.v1";

//: Scroll offset is kept out of the hash and written on a throttle: putting it in
//: the URL would rewrite the address on every wheel event for no benefit.
let _scrollTimer = null;
function saveScroll() {{
  if (_scrollTimer) return;
  _scrollTimer = setTimeout(() => {{
    _scrollTimer = null;
    try {{ localStorage.setItem(SCROLL_KEY, String(Math.round(window.scrollY))); }} catch (e) {{}}
  }}, 400);
}}
window.addEventListener("scroll", saveScroll, {{passive: true}});
window.addEventListener("pagehide", saveScroll);

function currentState() {{
  return {{
    homeOnly: homeOnly, needsJdOnly: needsJdOnly, relatedOnly: relatedOnly,
    q: document.getElementById("q").value,
    newOnly: newOnly, strongOnly: strongOnly, tierFilter: tierFilter,
    sortKey: sortKey, sortDir: sortDir,
    company: SEL.company ? [...SEL.company] : null,
    city: SEL.city ? [...SEL.city] : null,
    team: SEL.team ? [...SEL.team] : null,
    openKey: openKey,
  }};
}}

//: The view the page opens with. Persisting it would be pointless and would
//: leave a long encoded blob in the URL for no benefit.
const DEFAULT_STATE = {{
  q: "", newOnly: false, strongOnly: false, tierFilter: "",
  sortKey: "posted", sortDir: -1, company: null, city: null, team: null,
}};

function isDefaultState(s) {{
  return s.q === "" && !s.relatedOnly && !s.homeOnly && !s.needsJdOnly && !s.newOnly && !s.strongOnly && !s.tierFilter
      && s.sortKey === DEFAULT_STATE.sortKey && s.sortDir === DEFAULT_STATE.sortDir
      && !s.company && !s.city && !s.team && !s.openKey;
}}

function saveState() {{
  const state = currentState();

  // Reset calls render(), which calls this. Without this branch the reset would
  // immediately re-persist itself and the "cleared" URL would keep its blob.
  if (isDefaultState(state)) {{ clearState(); return; }}

  const payload = JSON.stringify(state);
  // Two channels, because neither alone is reliable here:
  //  * localStorage — blocked on file:// by Safari and by Chrome in private mode
  //  * the URL hash — survives a tab reload, which is exactly the failure being
  //    defended against, and works wherever localStorage does not
  try {{ localStorage.setItem(STATE_KEY, payload); }} catch (e) {{}}
  try {{
    // replaceState, not an assignment: writing location.hash on every render
    // would fill the back button with one entry per keystroke.
    const next = "#" + encodeURIComponent(payload);
    if (location.hash !== next) history.replaceState(null, "", next);
  }} catch (e) {{}}
}}

function clearState() {{
  try {{ localStorage.removeItem(STATE_KEY); }} catch (e) {{}}
  try {{ history.replaceState(null, "", location.pathname + location.search); }} catch (e) {{}}
}}

function restoreState() {{
  let s = null;
  try {{ s = JSON.parse(localStorage.getItem(STATE_KEY) || "null"); }} catch (e) {{ s = null; }}
  if (!s || typeof s !== "object") {{
    // Fall back to the hash, which is all Safari and private-mode Chrome leave.
    try {{
      if (location.hash.length > 1) s = JSON.parse(decodeURIComponent(location.hash.slice(1)));
    }} catch (e) {{ s = null; }}
  }}
  if (!s || typeof s !== "object") return;

  // Only re-apply a saved column filter if its values still exist in the data,
  // otherwise a stale list would hide every row with no visible cause.
  const known = {{}};
  Object.keys(COLS).forEach(col => {{
    known[col] = new Set(distinctValues(col).map(e => e[0]));
  }});
  ["company", "city", "team"].forEach(col => {{
    const saved = s[col];
    if (!Array.isArray(saved)) return;
    const usable = saved.filter(v => known[col].has(v));
    if (!usable.length) return;              // 全被删掉了 → 保持不筛选
    if (usable.length === known[col].size) return;   // 等价于全选
    SEL[col] = new Set(usable);
  }});

  if (typeof s.q === "string") document.getElementById("q").value = s.q;
  homeOnly = !!s.homeOnly; needsJdOnly = !!s.needsJdOnly; relatedOnly = !!s.relatedOnly;
  document.getElementById("relatedOnly").classList.toggle("on", relatedOnly);
  document.getElementById("homeOnly").classList.toggle("on", homeOnly);
  document.getElementById("needsJdOnly").classList.toggle("on", needsJdOnly);
  newOnly = !!s.newOnly;
  strongOnly = !!s.strongOnly;
  tierFilter = (s.tierFilter === "new" || s.tierFilter === "long") ? s.tierFilter : "";
  if (typeof s.sortKey === "string" && s.sortKey) sortKey = s.sortKey;
  sortDir = (s.sortDir === 1) ? 1 : -1;
  if (typeof s.openKey === "string") openKey = s.openKey;

  // Reflect the restored state back onto the controls.
  document.getElementById("newOnly").classList.toggle("on", newOnly);
  document.getElementById("strongOnly").classList.toggle("on", strongOnly);
  document.getElementById("tierNew").classList.toggle("on", tierFilter === "new");
  document.getElementById("tierLong").classList.toggle("on", tierFilter === "long");
  Object.keys(COLS).forEach(col => {{
    const btn = document.querySelector('.fbtn[data-col="' + col + '"]');
    if (btn) btn.classList.toggle("on", SEL[col] !== null);
  }});
}}

function resetAll() {{
  Object.keys(SEL).forEach(k => SEL[k] = null);
  document.querySelectorAll(".fbtn").forEach(b => b.classList.remove("on"));
  homeOnly = false; needsJdOnly = false; relatedOnly = false;
  document.getElementById("relatedOnly").classList.remove("on");
  document.getElementById("homeOnly").classList.remove("on");
  document.getElementById("needsJdOnly").classList.remove("on");
  newOnly = false; strongOnly = false; tierFilter = "";
  document.getElementById("newOnly").classList.remove("on");
  document.getElementById("strongOnly").classList.remove("on");
  document.getElementById("tierNew").classList.remove("on");
  document.getElementById("tierLong").classList.remove("on");
  document.getElementById("q").value = "";
  sortKey = "posted"; sortDir = -1;
  openKey = null;
  try {{ localStorage.removeItem(SCROLL_KEY); }} catch (e) {{}}
  closePops();
  clearState();
  render();
}}

document.getElementById("resetAll").onclick = resetAll;

restoreState();
render();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------

def write_excel(
    path: str,
    jobs: List[Job],
    stats: MergeStats,
    sources: Dict[str, dict],
    lookback_days: int,
    now: Optional[_dt.datetime] = None,
    resume_label: str = "",
    match_note: str = "",
    long_open_days: int = 90,
) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    now = now or utc_now()
    wb = Workbook()

    # ---- Jobs sheet ----
    ws = wb.active
    ws.title = "岗位汇总"

    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(color="FFFFFF", bold=True, size=11)
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append([label for _, label, _ in COLUMNS])
    for col, (_, _, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col)
        cell.fill = head_fill
        cell.font = head_font
        cell.alignment = Alignment(vertical="center", horizontal="center")
        cell.border = border
        ws.column_dimensions[get_column_letter(col)].width = width

    scored = any(job.match_grade for job in jobs)

    for job in jobs:
        d = (job.extra or {}).get("decision") or {}
        pending = d.get("information_status") == "needs_jd" and not job.match_gate
        row = [
            job.company,
            job.title,
            "待补齐 JD" if pending else (job.match_score if job.match_grade else ""),
            job.match_stage1_score if job.match_grade and not pending else "",
            job.match_ai_score if job.match_source == "llm" and not pending else "",
            job.match_label or (job.match_grade or ""),
            _source_label(job),
            job.match_concept_score if job.match_grade else "",
            job.match_bm25_score if job.match_grade else "",
            job.city,
            _fmt_date(job.posted_date) or _fmt_date(job.first_seen),
            _DATE_SOURCE_LABELS.get(job.date_source, job.date_source),
            "、".join(job.matched_skills or []),
            "、".join(job.missing_skills or []),
            "、".join(job.match_gaps or []),
            job.team,
            job.employment_type,
            job.location,
            _fmt_datetime(job.first_seen),
            job.url,
            _clip(job.description),
            _clip(job.qualifications),
            len((job.extra or {}).get("duplicate_ids") or []) or "",
            _tier_label(job),
            d.get("information", ""), d.get("action", ""), d.get("route", ""),
            d.get("location", ""), d.get("salary", ""), d.get("stage", ""),
            "；".join(d.get("questions", [])), d.get("feedback", ""),
            (job.extra.get("match_evidence") or {}).get("confidence", "仅粗筛，待复核"),
            _clip("\n\n".join(
                f"{r['label']} [{r['kind']}]\nJD: {r['jd_quote']}\n简历: {r['resume_quote'] or '未体现'}\n说明: {r['explanation']}"
                for r in (job.extra.get("match_evidence") or {}).get("requirements", []))),
        ]
        ws.append(row)
        r = ws.max_row
        for col in range(1, len(COLUMNS) + 1):
            cell = ws.cell(row=r, column=col)
            cell.border = border
            cell.alignment = Alignment(
                vertical="top",
                horizontal="center" if col in (3, 4, 5, 7, 8, 9, 11, 23) else "general",
                wrap_text=col in (2, 6, 13, 14, 15, 16, 18, 21, 22),
            )
        if job.match_grade:
            ws.cell(row=r, column=_COL_SCORE).font = Font(
                bold=True, color=_GRADE_COLORS.get(job.match_grade, "000000")
            )
            ws.cell(row=r, column=_COL_RESUME).font = Font(
                bold=True, color=_GRADE_COLORS.get(grade_for(job.match_resume_score), "000000")
            )
            if job.match_ai_score:
                ws.cell(row=r, column=_COL_AI).font = Font(
                    bold=True, color=_GRADE_COLORS.get(grade_for(job.match_ai_score), "000000")
                )
        link_cell = ws.cell(row=r, column=_COL_URL)
        if job.url:
            link_cell.hyperlink = job.url
            link_cell.font = Font(color="0563C1", underline="single")

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(ws.max_row, 1)}"

    # ---- Summary sheet ----
    ss = wb.create_sheet("汇总信息")
    ss.column_dimensions["A"].width = 22
    ss.column_dimensions["B"].width = 68
    title_font = Font(bold=True, size=12)
    rows = [
        ("生成时间 (UTC)", now.strftime("%Y-%m-%d %H:%M")),
        ("筛选范围", f"新岗位 ≤{lookback_days} 天；长期在招 {lookback_days}-{long_open_days} 天"),
        ("城市", "上海 / 深圳"),
        ("在库岗位数", len(jobs)),
        ("本次新增", stats.added),
        ("本次删除(下线)", stats.delisted),
        ("本次删除(超期)", stats.aged_out),
        ("简历匹配", f"基于 {resume_label} 计算" if resume_label else "未启用（未找到简历）"),
        ("匹配度算法", match_note or "概念匹配 + BM25 语料相关度"),
        ("两层打分", "粗筛分 = 门槛（实习/非技术岗/领域不符直接出局）+ 概念匹配 + BM25，校准到与细化分同一刻度，覆盖全部岗位；"
                    "细化分 = 大模型读 JD 后的判断，只判粗筛达标的岗位和新岗位；"
                    "新版证据分直接作为技术参考分（核心职责4、必需3、优选1；直接1、迁移0.6、未体现0）；未复核时为粗筛候选，最高68；自定义旧版提示词仍支持混合分"),
        ("匹配度说明", "A ≥70 强匹配 ｜ B 50–69 较匹配 ｜ C 30–49 一般 ｜ D <30 弱匹配"),
        ("列说明", "命中方向/未覆盖方向=能力概念（已合并各公司不同叫法）；岗位主体领域=该岗位主要在做而候选人没有的方向"),
        ("", ""),
        ("数据源状态", ""),
    ]
    for label, value in rows:
        ss.append([label, value])
    # Bold the "数据源状态" section header wherever it landed.
    for row in ss.iter_rows(min_row=1, max_row=ss.max_row, min_col=1, max_col=1):
        if row[0].value == "数据源状态":
            row[0].font = title_font
            break

    order = ["apple", "google", "nvidia", "meta", "amazon", "pmi", "keysight", "garmin", "asml", "qualcomm", "harman", "microsoft", "hp", "plexus", "bosch", "westerndigital", "teradyne", "celestica", "dell", "zebra", "sanmina", "siemens", "nokia", "dyson", "seagate", "logitech", "bose", "sonos", "signify", "shure", "wsaudiology", "philips", "bissell", "intel", "jabil", "flex", "te", "emerson", "ericsson", "abb", "airbus", "ti"]
    for name, state in sorted(sources.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99):
        if state.get("ok") and state.get("partial"):
            status = "部分结果(达时间预算,不删除岗位)"
        elif state.get("ok"):
            status = "正常"
        else:
            status = "失败"
        note = state.get("error") or "; ".join(state.get("notes") or [])
        ss.append([
            SOURCE_LABELS.get(name, name),
            f"{status} · 扫描 {state.get('scanned', 0)} 条 · {_fmt_datetime(state.get('last_run'))}"
            + (f" · {note}" if note else ""),
        ])

    ss.append(["", ""])
    ss.append(["说明", "Meta 官网不公开发布日期，日期列为首次发现日（date_source=首次发现日）。"])
    for row in ss.iter_rows(min_row=1, max_row=ss.max_row, min_col=1, max_col=1):
        row[0].font = Font(bold=True)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    wb.save(path)
    return path


def _clip(text: str, limit: int = EXCEL_CELL_LIMIT) -> str:
    if not text:
        return ""
    text = text.replace("\x00", "")
    if len(text) <= limit:
        return text
    return text[: limit - 20] + "\n…（内容过长已截断）"
