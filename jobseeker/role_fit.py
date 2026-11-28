"""Conservative role routing for recall, independent of technical verdicts.

Routes describe work, not employability. Never discard a collected job here.
Body evidence must occur in the same clause; employer marketing and isolated
words such as Python, yield or NPI do not establish manufacturing-test work.
"""
from __future__ import annotations

import re

VERSION = "mte-evidence-v2-cjk"

FAMILIES = {
    "mte": ("MTE／量产测试", 0),
    "test_systems": ("测试系统／测试软件", 1),
    "hardware_validation": ("整机／板级验证与声学测试", 1),
    "quality_npi": ("质量／可靠性／NPI", 2),
    "embedded": ("嵌入式／诊断软件", 2),
    "software_qa": ("软件 QA／SDET", 3),
    "specialist": ("其他专业领域，需核实专项经验", 4),
    "other": ("其他方向待复核", 4),
}


def hit(pattern, text):
    return bool(re.search(pattern, text, re.I))


def route_job(job):
    title = job.title or ""
    body = "\n".join(filter(None, [job.description, job.qualifications]))
    clauses = list(dict.fromkeys(s.strip() for s in re.split(r"[\n;。]|(?<=[.!?])\s+", body) if s.strip()))
    # Require actionable work. Mere references to a factory/customer's test
    # department should not reclassify a sales or process-engineering posting.
    duties = [s for s in clauses if hit(
        r"develop|design|own|qualif|implement|maintain|debug|validat|support|drive|convert|translate|oversee|audit|establish|"
        r"responsib|improv|定义|开发|设计|负责|验证|调试|维护|导入|编写|拟定|认证|改善|确认|提升|优化|分析", s)]
    production = r"manufactur|production|factory|\bfatp\b|量产|产线|工厂"
    test = r"test\s*(?:station|system|software|fixture|flow|coverage|equipment|program)|"
    test += r"functional\s+test|test\s+(?:limits|readiness|setups|solutions)|station\s+(?:correlation|DRI)|测试(?:系统|工站|软件|夹具|流程|设备|计划|方案)|工站"
    anchors = [s for s in duties if hit(production, s) and hit(test, s)]
    test_duties = [s for s in duties if hit(test, s)]
    specialist = r"post[- ]silicon|wafer|\b(?:DFT|RTL|UVM|Verilog)\b|"
    specialist += r"ATE\s+(?:test\s+)?(?:program|content|pattern)|silicon\s+(?:characterization|validation)|晶圆|芯片设计"
    specialist_duties = [s for s in duties if hit(specialist, s)]
    mte_title = hit(r"manufacturing\s+test|production\s+test|\bmte\b|量产测试|制造测试|生产测试|\bTE\s*工程师", title)
    station_title = hit(r"test[- ]?(?:station|system|software|platform|automation)|diagnostic.*(?:engineer|software)|测试(?:系统|软件|开发|自动化)|工站", title)
    sw_title = hit(r"\bsdet\b|\bswqa\b|software.*(?:test|qa)|test.*software|软件测试", title)
    test_title = hit(r"test|instrumentation|diagnostic|测试|工站|\bTE\s*工程师", title)
    production_test = test_title and hit(production, body) and len(test_duties) >= 2
    if hit(specialist + r"|\bASIC\b|\bSoC\b.*(?:validation|design)", title) or (len(specialist_duties) >= 2 and not anchors):
        family, evidence = "specialist", specialist_duties[:3]
    elif (mte_title and anchors) or (production_test and not sw_title) or (test_title and anchors and not sw_title):
        family, evidence = "mte", (anchors or test_duties)[:3]
    elif station_title and not sw_title or (sw_title and anchors):
        family, evidence = "test_systems", anchors[:3]
    elif sw_title and hit(r"acoustic|audio|embedded|firmware", title):
        family, evidence = "hardware_validation", []
    elif sw_title:
        family, evidence = "software_qa", []
    elif hit(r"(?:system|hardware|\bhw\b|board|acoustic|audio|electrical).*?(?:test|validat)|(?:test|validat).*?(?:hardware|acoustic|electronic)|声学|硬件验证|板级", title):
        family, evidence = "hardware_validation", []
    elif hit(r"quality|reliability|failure\s+analysis|\bnpi\b|product\s+engineer|manufacturing|process\s+engineer|质量|可靠性|工艺|\b(?:SQE|DQE)\b", title):
        family, evidence = "quality_npi", []
    elif hit(r"embedded|firmware|嵌入式|固件", title):
        family, evidence = "embedded", []
    elif mte_title:
        family, evidence = "mte", []  # Keep title-only opportunities in recall.
    else:
        family, evidence = "other", []
    label, rank = FAMILIES[family]
    return {"version": VERSION, "family": family, "label": label, "rank": rank,
            "related": rank <= 2, "evidence": evidence,
            "confidence": "正文支持" if evidence else "标题线索，职责待核实"}


def screening_score(coarse, route, profile):
    """Improve recall without presenting a rule score as a reviewed verdict."""
    if route["family"] == "mte" and route["evidence"] and "manufacturing_test" in profile.concepts:
        return min(68, max(coarse, 54 + min(3, len(route["evidence"])) * 3))
    return coarse
