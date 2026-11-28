"""Competency concepts with cross-company alias sets.

The first version of the scorer matched atomic skills one keyword at a time,
which broke down because the five companies describe the same requirement with
different words. Mining the collected corpus showed almost no overlap:

    量产测试     Amazon: FATP, functional test   Meta: DFX, manufacturing test
    测量系统     Amazon: MSA, Gage R&R, Cpk      Meta: correlation, MSA, SPC
    良率/失效    Amazon: 8D, DOE, root cause     Apple: yield
    硅后验证     NVIDIA: silicon validation      Apple: characterization

So scoring happens at the level of *concepts*: one concept owns a large alias
set covering every phrasing observed in the corpus, and a hit on any alias
lights up the whole concept regardless of which company wrote the posting.

Two kinds of concept:

* ``fit`` — a competency area the candidate has. Covering more of the posting's
  fit concepts raises the score.
* ``gap`` — an area the candidate does not have. A posting dominated by gap
  concepts is a different job, and is penalised by ``gap_ratio`` rather than by
  each stray word (which is what caused "works with the supply-chain team" to be
  reported as a missing requirement).

Three evidence tiers per concept, because a single generic phrase must not
imply a whole domain:

* ``strong_aliases`` — decisive on their own ("test station", "FATP", "MSA").
* ``aliases`` — generic ("test plan", "root cause", "python"); ``min_hits`` of
  them are required before the concept counts.
* ``case_sensitive`` — acronyms that collide with ordinary words once
  lowercased ("ATE" vs "ate").

Known false friends this guards against, all observed in the real corpus:
``swift`` (adjective, not the language), ``gage`` (matches "engage"),
``rub`` (matches "Ruby"), ``PVT`` (process/voltage/temperature in silicon roles,
production validation test in Meta's), and software "test plan"/"test coverage".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

PATTERN_CACHE: Dict[str, Tuple[re.Pattern, ...]] = {}
STRONG_CACHE: Dict[str, Tuple[re.Pattern, ...]] = {}
CASE_CACHE: Dict[str, Tuple[re.Pattern, ...]] = {}


@dataclass(frozen=True)
class Concept:
    id: str
    name: str
    weight: float
    aliases: Tuple[str, ...] = ()
    kind: str = "fit"          # fit | gap
    core: bool = False         # one of the candidate's headline strengths
    min_hits: int = 1          # weak-alias mentions required
    strong_aliases: Tuple[str, ...] = ()
    case_sensitive: Tuple[str, ...] = ()
    note: str = ""

    # ------------------------------------------------------------- matching
    def count(self, text: str) -> int:
        return (
            sum(len(p.findall(text)) for p in self._weak())
            + sum(len(p.findall(text)) for p in self._strong())
            + sum(len(p.findall(text)) for p in self._case())
        )

    def find(self, text: str) -> bool:
        if self.strong_hit(text):
            return True
        return sum(len(p.findall(text)) for p in self._weak()) >= self.min_hits

    def strong_hit(self, text: str) -> bool:
        return any(p.search(text) for p in self._strong()) or any(p.search(text) for p in self._case())

    def matched_aliases(self, text: str, limit: int = 6) -> List[str]:
        """Alias literals that fired, for debugging and explanation."""
        hits: List[str] = []
        for group, patterns, compiled in (
            ("strong", self.strong_aliases, self._strong()),
            ("weak", self.aliases, self._weak()),
            ("case", self.case_sensitive, self._case()),
        ):
            for raw, pattern in zip(patterns, compiled):
                if pattern.search(text):
                    hits.append(f"{group}:{raw}")
                    if len(hits) >= limit:
                        return hits
        return hits

    # ------------------------------------------------------------ compilation
    def _weak(self) -> Tuple[re.Pattern, ...]:
        cached = PATTERN_CACHE.get(self.id)
        if cached is None:
            cached = tuple(re.compile(a, re.I) for a in self.aliases)
            PATTERN_CACHE[self.id] = cached
        return cached

    def _strong(self) -> Tuple[re.Pattern, ...]:
        cached = STRONG_CACHE.get(self.id)
        if cached is None:
            cached = tuple(re.compile(a, re.I) for a in self.strong_aliases)
            STRONG_CACHE[self.id] = cached
        return cached

    def _case(self) -> Tuple[re.Pattern, ...]:
        cached = CASE_CACHE.get(self.id)
        if cached is None:
            cached = tuple(re.compile(a) for a in self.case_sensitive)
            CASE_CACHE[self.id] = cached
        return cached


# --------------------------------------------------------------------------
# Fit concepts — areas the candidate demonstrably has.
# --------------------------------------------------------------------------

FIT_CONCEPTS: Tuple[Concept, ...] = (
    Concept(
        "manufacturing_test", "量产/制造测试工程", 3.0,
        aliases=(
            r"test\s+(?:plan|program|coverage|strategy|methodology|solution|process|flow)",
            r"test\s+development", r"manufacturing\s+engineering", r"final\s+test",
        ),
        strong_aliases=(
            r"量产测试|制造测试|生产测试|功能测试|板级测试|整机测试|测试工站",
            r"\bfatp\b", r"final\s+assembly\s+test", r"\bmte\b", r"manufacturing\s+test",
            r"production\s+test", r"assembly\s+test", r"line\s+test", r"test\s+station",
            r"station\s+(?:development|qualification|integration|bring)",
            r"\bdfx\b", r"design\s+for\s+(?:x|manufactur|test|assembly)",
            r"\bict\b", r"in-?circuit\s+test", r"\bfct\b", r"functional\s+test",
            r"board\s+test", r"automated\s+test\s+equipment", r"\bmp\s+test\b",
            r"test\s+engineering", r"test\s+engineer",
        ),
        case_sensitive=(r"\bATE\b",),
        core=True, min_hits=2,
        note="A software posting saying 'execute test plans' must not count; "
             "'ATE' is case-sensitive because the word 'ate' is also English.",
    ),
    Concept(
        "measurement_systems", "测量系统与工站认证", 3.0,
        aliases=(r"correlation", r"calibration"),
        strong_aliases=(
            r"测量系统|量测系统|工站相关性|重复性与再现性",
            r"\bmsa\b", r"measurement\s+system\s+analysis",
            r"\bgage\s+r\s*&?\s*r\b", r"\bgr\s*&?\s*r\b", r"gauge\s+r\s*&?\s*r",
            r"repeatability\s+and\s+reproducibility",
            r"golden\s+(?:unit|sample|device)", r"station[- ]to[- ]station",
            r"\bcpk\b", r"process\s+capability", r"capability\s+(?:study|analysis)",
            r"\bspc\b", r"statistical\s+process\s+control",
            r"measurement\s+(?:repeatability|uncertainty|system)",
            r"\bppk\b", r"measurement\s+system\s+capability", r"attribute\s+msa",
            # Specific enough that a single mention is meaningful.
            r"\bmetrology\b",
        ),
        core=True, min_hits=2,
        note="'gage' needs a word boundary or it matches 'engage'.",
    ),
    Concept(
        "yield_failure", "良率提升与失效分析", 3.0,
        aliases=(r"root[- ]cause", r"failure\s+(?:mode|investigation)"),
        strong_aliases=(
            r"良率|失效分析|不良品|不良率|异常原因分析",
            r"\bfpy\b", r"first\s+pass\s+yield", r"\brty\b", r"\bdppm\b", r"escape\s+rate",
            r"failure\s+analysis", r"\brcca\b", r"\b8d\b", r"false\s+reject",
            r"defect\s+analysis", r"electrical\s+failure\s+analysis", r"\befa\b",
            r"\bfmea\b", r"corrective\s+action",
            # 'yield' only matches the bare noun (not "yields"), so one hit is
            # meaningful; "root cause" is generic engineering and stays weak.
            r"\byield\b", r"\bdoe\b", r"design\s+of\s+experiments",
            # Amazon's yield vocabulary (defect escapes / containment).
            r"defect\s+escape", r"\bcontainment\b", r"nonconformance",
            r"\bline[- ]down\b", r"ship[- ]hold",
        ),
        core=True, min_hits=2,
        note="'root cause' alone is generic engineering; require two weak hits "
             "or a manufacturing-specific term.",
    ),
    Concept(
        "npi_ramp", "NPI 与量产导入", 3.0,
        aliases=(r"bring[- ]?up", r"\bramp\b", r"product\s+launch",
                 r"design\s+validation", r"new\s+product\s+development",
                 r"sustaining", r"production\s+line\s+development"),
        strong_aliases=(
            r"新产品导入|新品导入|试产|量产导入|首量爬坡",
            r"\bnpi\b", r"new\s+product\s+introduction", r"production\s+bring[- ]?up",
            r"production\s+ramp", r"mass\s+production", r"volume\s+production",
            r"volume\s+manufacturing", r"prototype\s+to\s+mp",
            r"\bevt\b", r"\bdvt\b", r"production\s+validation\s+test",
            r"pvt\s+(?:build|stage|test)", r"\bmp\b\s+(?:stage|build|readiness)",
            r"pilot\s+(?:run|build|line)", r"proto(?:type)?\s+build",
            r"sustaining\s+engineering", r"\bnpd\b",
            # `first silicon` / `post-silicon validation` used to sit here,
            # annotated "NVIDIA describes the same phase as silicon bring-up".
            # They are *silicon* milestones and this candidate runs system-level
            # production test, so a post-silicon posting was being credited with
            # NPI experience — part of how a silicon role reached grade A. They
            # now live in `silicon_test`, where they belong.
            r"productization",
        ),
        core=True, min_hits=2,
        note="Bare 'PVT' is a false friend: process/voltage/temperature corners "
             "in silicon roles vs production validation test.",
    ),
    Concept(
        "test_automation", "测试自动化与脚本开发", 3.0,
        aliases=(r"\bpython\b", r"\bc\+\+", r"\bc\s*/\s*c\+\+", r"\bc#", r"\bbash\b",
                 r"script(?:ing)?\s+development", r"tooling\s+development",
                 r"\bpytest\b", r"\bselenium\b", r"software\s+automation",
                 r"measurement\s+automation", r"automation\s+script", r"\bmatlab\b"),
        strong_aliases=(
            r"自动化测试|测试自动化|自动化脚本|测试软(?:件|体)",
            r"test\s+automation", r"automat(?:ed|ion)\s+(?:test|testing|script)",
            r"automation\s+framework", r"test\s+(?:script|harness)",
            r"\blabview\b", r"\bteststand\b", r"\bshell\s+script",
            r"automated\s+measurement\s+system", r"flow\s+automation",
        ),
        core=True, min_hits=2,
        note="Python/C++ are real strengths but appear in almost every posting, "
             "so two of them are needed unless real test-automation vocabulary appears.",
    ),
    Concept(
        "acoustic_test", "声学/音频/传感器测试", 2.5,
        aliases=(r"\bchamber\b", r"sensor\s+(?:test|characteri)"),
        strong_aliases=(
            r"声学|电声|频响|谐波失真|骨传导",
            r"acoustic", r"\baudio\s+test", r"frequency\s+response", r"\bthd\b",
            r"total\s+harmonic", r"rub\s*&+\s*buzz", r"\brstech\b",
            r"sound\s+(?:quality|pressure|level)", r"microphone", r"\bspeaker\b",
            r"transducer", r"vibration\s+isolation", r"anechoic",
        ),
        core=True, min_hits=2,
        note="Bare 'rub' matches 'Ruby'; require the full 'rub & buzz' phrase.",
    ),
    Concept(
        "instrumentation", "仪器与测量设备", 2.5,
        aliases=(r"instrument\s+control", r"power\s+(?:supply|analyzer)",
                 r"test\s+(?:fixture|jig|rack|socket)", r"\bfixture\b", r"\bjig\b",
                 r"custom\s+equipment", r"fixture\s+design", r"machine\s+design"),
        strong_aliases=(
            r"测试仪器|电子仪器|测量仪器|示波器|万用表|夹治具|测试夹具",
            r"\bvisa\b", r"\bscpi\b", r"\bdmm\b", r"multimeter", r"ammeter",
            r"oscilloscope", r"\bdaq\b", r"data\s+acquisition", r"\bpxi\b",
            r"\bgpib\b", r"\bsmu\b", r"signal\s+(?:generator|analyzer)",
            r"probe\s+card", r"load\s+board",
            # Measurement instrumentation the corpus actually names
            # (Amazon's Optical Metrology role is built on these).
            r"\bcmm\b", r"\bomm\b", r"\bct\s+scan", r"optical\s+measurement",
            r"spectroradiometer", r"colorimeter", r"goniophotometer",
            r"integrating\s+sphere", r"\bmtf\b", r"measurement\s+(?:equipment|bench|system)",
            r"in-?line\s+monitoring",
        ),
        core=True, min_hits=2,
    ),
    Concept(
        "embedded_firmware", "嵌入式与固件", 2.5,
        aliases=(r"\bfirmware\b", r"driver\s+development", r"low[- ]level\s+(?:driver|software|debug)",
                 r"\barm\b", r"\bcortex\b"),
        strong_aliases=(
            r"嵌入式|固件|驱动(?:开发|程序)",
            r"embedded\s+(?:system|software|linux|development|platform)",
            r"\brtos\b", r"\bbsp\b", r"board\s+support\s+package", r"device\s+driver",
            r"bare\s+metal", r"\bmcu\b", r"microcontroller", r"\bbootloader\b",
            r"kernel[- ]level", r"\bjtag\b", r"cross[- ]compil", r"embedded\s+c\b",
        ),
        core=True, min_hits=2,
    ),
    Concept(
        "hardware_ee", "硬件/电子工程", 2.0,
        aliases=(r"analog\s+(?:circuit|design)", r"digital\s+(?:circuit|design)",
                 r"circuit\s+(?:analysis|design|debug)", r"thermal\s+(?:test|analysis|design)",
                 r"electronic\s+engineering", r"hardware\s+(?:validation|debug)"),
        strong_aliases=(
            r"原理图|电路设计|板级|硬件调试",
            r"electrical\s+engineering", r"\bschematic\b", r"board[- ]level",
            r"\bpcba\b", r"\bpcb\b", r"signal\s+integrity", r"power\s+integrity",
            r"\bemc\b", r"\besd\b", r"hardware[- ]software\s+(?:integration|co-design)",
        ),
        min_hits=2,
    ),
    Concept(
        "data_factory_systems", "数据分析与产线系统", 2.0,
        aliases=(r"data\s+(?:analysis|analytics|visuali)", r"\bdashboard\b", r"\bpandas\b",
                 r"\bmatplotlib\b", r"\bplotly\b", r"\bsql\b", r"statistical\s+analysis",
                 r"\bdata\s+mining\b"),
        strong_aliases=(
            r"测试数据分析|产线数据|生产数据|追溯系统",
            r"\bmes\b", r"manufacturing\s+execution", r"shop[- ]floor", r"traceability",
            r"yield\s+analytics", r"test\s+data\s+(?:management|analysis)",
            r"data\s+tracking", r"factory\s+control\s+system",
            r"production\s+telemetry", r"lot-?level",
        ),
        min_hits=2,
    ),
    Concept(
        "supplier_collab", "供应商与跨职能协作", 1.5,
        aliases=(r"\bcm\b\s+(?:partner|team|factory)", r"supplier\s+(?:collaboration|management)",
                 r"cross[- ]functional", r"cross[- ]team", r"stakeholder",
                 r"factory\s+(?:operations|team)", r"partner\s+with\s+(?:suppliers|vendors|factories)",
                 r"on-?site\s+at\s+(?:the\s+)?supplier", r"\btier\s*2\b", r"vendor\s+engineer"),
        strong_aliases=(
            r"供应商(?:质量|稽核|审核|管理)|代工厂",
            r"contract\s+manufacturer", r"contract\s+manufactur", r"\bodm\b", r"\bjdm\b",
            r"supplier\s+(?:quality|development|site|base)", r"vendor\s+management",
        ),
        min_hits=2,
        note="'cross-functional' is near-universal; require corroboration.",
    ),
    Concept(
        "reliability_env", "可靠性与环境验证", 2.0,
        aliases=(r"thermal\s+cycling", r"environmental\s+stress", r"\bess\b",
                 r"environmental\s+qualification"),
        strong_aliases=(
            r"可靠性测试|环境试验|温度循环|气密性测试|防水测试",
            r"\bhalt\b", r"\bhass\b", r"\balt\b\s+testing", r"weibull", r"\bmtbf\b",
            r"reliability\s+(?:engineering|test|qualification)", r"\bacceleration\s+test",
            r"temperature\s+(?:cycling|humidity|shock)", r"\bhtol\b", r"\bltsp\b",
        ),
        min_hits=2,
        note="The candidate has AC-chamber and environmental station experience, "
             "so this is a fit direction rather than a gap.",
    ),
    Concept(
        "bilingual_travel", "中英双语与驻厂出差", 1.0,
        aliases=(r"mandarin", r"business[- ](?:effective|level)\s+english",
                 r"fluent\s+in\s+(?:both\s+)?(?:written|spoken)",
                 r"travel\s+(?:is\s+)?required", r"\d{2}\s*%[-\s]*\d{0,2}\s*%?\s*travel",
                 r"on-?site\s+at\s+(?:the\s+)?supplier"),
        min_hits=2,
        note="A hard gate in Shenzhen/Shanghai manufacturing roles; the resume "
             "states native Mandarin, professional English and 30-50% travel.",
    ),
    Concept(
        "realtime_systems", "实时/高吞吐系统软件", 1.0,
        aliases=(r"real[- ]time", r"high[- ]concurrency", r"high[- ]throughput",
                 r"\bredis\b", r"message\s+queue", r"\bkafka\b",
                 r"performance\s+optimization", r"multithread"),
        strong_aliases=(r"\bzeromq\b", r"\blibevent\b", r"real[- ]time\s+system", r"low[- ]latency"),
        min_hits=2,
    ),
    Concept(
        "ai_tools", "AI 工具应用能力", 1.5,
        # Daily use of AI tools for analysis plus a production-line AI vision
        # pilot. Phrasing kept close to how the candidate actually described it.
        aliases=(r"ai\s+tool", r"generative\s+ai", r"prompt\s+(?:engineering|context)",
                 r"agent\s+orchestration", r"ai[- ]enabled\s+skill", r"ai[- ]driven\s+flow",
                 r"integrate\s+ai", r"ai\s+skill", r"ai[- ]assisted", r"ai\s+vision",
                 r"vision\s+recognition", r"image\s+recognition", r"machine\s+vision",
                 r"responsible\s+ai", r"ethical\s+ai"),
        min_hits=1,
        note="Meta attaches this to every hardware JD and NVIDIA/Amazon ask for it. "
             "The candidate uses AI tools for analysis and ran an AI-vision pilot "
             "on a production line, so this is a fit direction, not a gap.",
    ),
)

GAP_CONCEPTS: Tuple[Concept, ...] = (
    Concept(
        "ai_ml", "AI/机器学习研发", 3.0,
        aliases=(r"\bai\s+(?:model|research|training)", r"inference\s+optimization"),
        strong_aliases=(
            r"machine\s+learning", r"deep\s+learning", r"\bllm\b",
            r"large\s+language\s+model", r"neural\s+network", r"\bpytorch\b",
            r"\btensorflow\b", r"\btransformer\b", r"reinforcement\s+learning",
            r"model\s+training", r"computer\s+vision", r"\bnlp\b",
            r"recommendation\s+system",
            # NVIDIA's GPU/AI software stack, explicitly a mismatch bucket.
            r"\bcuda\b", r"gpu\s+kernel", r"kernel\s+librar", r"\btensorrt\b",
        ),
        kind="gap", min_hits=2,
        note="Building AI/ML systems is a different job from using AI tools; "
             "the candidate does the latter, not the former.",
    ),
    Concept(
        "cloud_backend", "云原生/后端服务", 2.5,
        aliases=(r"cloud\s+(?:infrastructure|platform|service)", r"distributed\s+system",
                 r"rest\s+api", r"\bbackend\b", r"server[- ]side",
                 r"scalab(?:le|ility)\s+service"),
        strong_aliases=(
            r"kubernetes", r"\bk8s\b", r"\bdocker\b", r"container\s+orchestration",
            r"\baws\b", r"\bgcp\b", r"\bazure\b", r"terraform", r"microservice",
        ),
        kind="gap", min_hits=2,
    ),
    Concept(
        "frontend_mobile", "前端/移动端开发", 2.5,
        aliases=(r"front[- ]end", r"javascript", r"typescript", r"\bhtml\b", r"\bcss\b",
                 r"node\.?js", r"mobile\s+app"),
        strong_aliases=(
            r"\breact\b", r"\bvue\b", r"\bios\b\s+(?:app|development)",
            r"\bandroid\b\s+(?:app|development)", r"\bswiftui\b",
            r"swift\s+(?:programming|language|developer)", r"\bkotlin\b",
        ),
        kind="gap", min_hits=2,
        note="Bare 'swift' is an adjective in this corpus ('swift and effective responses').",
    ),
    Concept(
        "chip_design_dv", "芯片前端设计/验证", 2.5,
        aliases=(r"physical\s+design", r"logic\s+design", r"layout\s+design",
                 r"analog\s+ic\s+design", r"circuit\s+design\s+engineer"),
        strong_aliases=(
            r"\brtl\b", r"systemverilog", r"\buvm\b", r"\bverilog\b", r"\bvhdl\b",
            r"place\s+and\s+route", r"timing\s+closure", r"\bdft\b",
            r"formal\s+verification",
        ),
        kind="gap", min_hits=2,
        note="Post-silicon validation/characterization is NOT this concept; it "
             "belongs to NPI/test.",
    ),
    Concept(
        "compiler_systems", "编译器/系统软件研究", 2.0,
        aliases=(r"language\s+runtime", r"programming\s+language\s+design"),
        strong_aliases=(r"compiler", r"\bllvm\b", r"code\s+generation", r"\bjit\b"),
        kind="gap", min_hits=2,
    ),
    Concept(
        "sales_bd", "销售/商务拓展", 3.0,
        aliases=(r"\bsales\b", r"business\s+development", r"account\s+executive",
                 r"account\s+manager", r"revenue\s+(?:target|growth)", r"\bquota\b",
                 r"\bseller\b", r"customer\s+acquisition", r"\bpre[- ]sales\b",
                 r"go[- ]to[- ]market", r"commercial\s+(?:strategy|lead)"),
        kind="gap", min_hits=2,
    ),
    Concept(
        "marketing", "市场/品牌", 3.0,
        aliases=(r"marketing", r"\bbrand\b", r"campaign", r"demand\s+generation",
                 r"social\s+media", r"content\s+strategy", r"public\s+relations"),
        kind="gap", min_hits=2,
    ),
    Concept(
        "finance_legal_hr", "财务/法务/人事", 3.0,
        aliases=(r"accounting", r"\baudit\b", r"financial\s+reporting", r"\btax\b",
                 r"treasury", r"legal\s+counsel", r"litigation",
                 r"\bpatent\s+(?:portfolio|prosecution)", r"regulatory\s+affairs",
                 r"compliance\s+program", r"recruit", r"talent\s+acquisition",
                 r"human\s+resources", r"compensation\s+and\s+benefit"),
        kind="gap", min_hits=2,
    ),
    Concept(
        "retail_customer", "零售/客服", 3.0,
        aliases=(r"retail\s+store", r"store\s+(?:leader|manager|specialist)",
                 r"sales\s+specialist", r"customer\s+(?:service|success|support)",
                 r"call\s+center", r"help\s*desk", r"store\s+operations",
                 r"customer\s+experience\s+specialist"),
        kind="gap", min_hits=1,
    ),
    Concept(
        "supply_chain_primary", "供应链/采购/物流(主业)", 2.0,
        aliases=(r"supply\s+chain\s+(?:manager|planning|operations|strategy)",
                 r"sourcing\s+manager", r"procurement", r"logistics",
                 r"inventory\s+planning", r"warehouse", r"capex\s+sourcing",
                 r"strategic\s+sourcing"),
        kind="gap", min_hits=2,
    ),
    Concept(
        "product_ops", "产品/业务运营", 2.0,
        aliases=(r"product\s+manager", r"product\s+owner", r"growth\s+manager",
                 r"business\s+operations",
                 r"program\s+manager\s+[-\u2013]\s*(?:marketing|sales)",
                 r"strategy\s+and\s+operations"),
        kind="gap", min_hits=2,
    ),
    Concept(
        "data_science", "数据科学/算法", 2.5,
        aliases=(r"statistical\s+model", r"regression\s+model", r"forecasting\s+model",
                 r"\ba/b\s+test"),
        strong_aliases=(r"data\s+scientist", r"data\s+science"),
        kind="gap", min_hits=2,
    ),
    # --- concepts discovered by mining the corpus -------------------------
    Concept(
        "mechanical_process", "机械制造工艺/结构设计", 2.0,
        aliases=(r"tooling", r"\bcmf\b", r"surface\s+finish", r"anodiz", r"plating",
                 r"3d\s+print", r"vacuum\s+casting", r"inspection\s+methodolog"),
        strong_aliases=(
            r"\bcnc\b", r"injection\s+molding", r"die\s+casting", r"sheet\s+metal",
            r"\bstamping\b", r"mold\s+design", r"tolerance\s+(?:analysis|stack)",
            r"gd\s*&?\s*t\b", r"dimensional\s+tolerance", r"mechanical\s+design",
            # Mechanical *design* postings must be recognised by what they ask
            # the candidate to do, not by their title. Without these the list
            # covered only factory processes (CNC, stamping), so an Apple
            # "Product Design Engineer" JD — whose requirements are CAD, statics
            # and strength of materials — registered a single hit and passed as a
            # strong match on the manufacturing words it happens to mention.
            # Deliberately content-based: a test or quality JD asking for none of
            # this is unaffected, whatever its title says.
            r"\bcad\b", r"3d\s+cad", r"\bsolidworks\b", r"\bcreo\b", r"\bcattia\b",
            r"\bnx\s+(?:cad|software)\b", r"\bdfm\b", r"design\s+for\s+manufactur",
            r"mechanical\s+engineering", r"strength\s+of\s+materials",
            r"\bstatics\b", r"\bkinematics\b", r"heat\s+transfer",
            r"material\s+science", r"spatial\s+reasoning", r"tolerance\s+stack",
            r"geometric\s+dimensioning",
        ),
        kind="gap", min_hits=2,
        note="The candidate is a test engineer, not a mechanical/process engineer; "
             "Meta and Amazon mechanical-quality roles list these as required.",
    ),
    Concept(
        "silicon_test", "硅片级测试/量产筛选", 2.5,
        aliases=(r"\bwafer\b", r"\bdie\b", r"\btapeout\b", r"tape-?out",
                 r"test\s+program", r"test\s+content", r"\bshmoo\b",
                 r"process\s+node", r"\b\d+\s*nm\b", r"scan\s+chain",
                 r"silicon\s+characteri", r"device\s+under\s+test"),
        strong_aliases=(
            # The decisive signal is the *object* of test, not the verb. A JD can
            # be saturated with test / validation / yield / characterization and
            # still be about silicon, which this candidate has never worked on.
            r"\bate\b", r"post-?silicon", r"silicon\s+validation",
            r"silicon\s+bring[- ]?up", r"silicon\s+features?", r"first\s+silicon",
            r"\bdfp\b", r"design\s+for\s+productization", r"\batpg\b",
            r"\bpdk\b", r"wafer\s+(?:sort|probe|test|level)",
            r"screening\s+of\s+new\s+silicon", r"\bip\s+or\s+fullchip",
            r"full-?chip", r"high-?volume\s+manufacturing\s+flows?",
            r"\bbinning\b", r"speed\s+bin", r"probe\s+card", r"load\s+board",
            r"\basic\b", r"silicon\s+debug", r"circuit\s+characterization",
            # Bare "silicon" is decisive — every phrase it appears in (silicon
            # validation, silicon bring-up, silicon debug, silicon methodology)
            # is chip work. "Silicon Valley" is a location, not a domain.
            r"silicon(?!\s+valley)",
        ),
        kind="gap", min_hits=2,
        note="硅片级测试：对象是晶圆/芯片（ATE 测试程序、后硅验证、表征、分档、DFP），"
             "与候选人做的系统/整机级量产测试是不同对象，词面重合不代表能力可迁移。",
    ),
    Concept(
        "quality_system", "质量体系与认证", 2.0,
        aliases=(r"\bapqp\b", r"\bppap\b", r"quality\s+core\s+tools",
                 r"quality\s+system\s+audit", r"process\s+audit"),
        strong_aliases=(
            r"iso\s*9001", r"iatf\s*16949", r"as\s*9100", r"mil-?std-?810",
            r"j-?std-?001", r"ipc[/-]?whma", r"\bcqe\b", r"\bcre\b",
            r"six\s+sigma", r"\b6\s*sigma\b", r"black\s+belt",
        ),
        kind="gap", min_hits=2,
        note="Cheap, high-frequency resume gap: these certificates appear across "
             "Amazon and Meta quality roles but not in the resume.",
    ),
)


ALL_CONCEPTS: Tuple[Concept, ...] = FIT_CONCEPTS + GAP_CONCEPTS
CORE_CONCEPTS: Tuple[Concept, ...] = tuple(c for c in FIT_CONCEPTS if c.core)
CONCEPT_BY_ID: Dict[str, Concept] = {c.id: c for c in ALL_CONCEPTS}


def concepts_in(text: str) -> List[Concept]:
    """Concepts evidenced by ``text`` (used for both the resume and a JD).

    ``Concept.find`` applies the strong/weak/case-sensitive rules, so the
    distinction between "a software posting mentions a test plan" and "this is
    a manufacturing test role" is made here.
    """
    return [concept for concept in ALL_CONCEPTS if concept.find(text)]


def fit_concepts_in(text: str) -> List[Concept]:
    return [c for c in concepts_in(text) if c.kind == "fit"]


# --------------------------------------------------------------------------
# Title role families (also vocabulary-tolerant).
# --------------------------------------------------------------------------

TITLE_STRONG: Tuple[Tuple[str, float], ...] = (
    (r"\bTE\s*工程师", 1.0), (r"(?:测试|声学|嵌入式|固件|设备|工艺)工程师", 0.8),
    (r"\bDQE\b|供应商质量工程师", 0.8),
    (r"manufacturing\s+test", 1.0), (r"test\s+engineer", 1.0), (r"test\s+engineering", 1.0),
    (r"test\s+station", 1.0), (r"\bfatp\b", 1.0), (r"\bate\b", 1.0), (r"acoustic", 1.0),
    (r"\bdri\b", 1.0), (r"test\s+(?:lead|manager|development)", 0.95),
    (r"validation\s+engineer", 0.95), (r"\bnpi\b", 0.95), (r"\bmde\b", 0.9),
    (r"manufacturing\s+(?:design|process|systems?)\s+engineer", 0.9),
    (r"\bdfx\b", 0.9), (r"\bsqe\b", 0.9), (r"supplier\s+quality", 0.9),
    (r"failure\s+analysis", 0.9), (r"reliability\s+engineer", 0.85),
    (r"process\s+engineer", 0.85), (r"equipment\s+engineer", 0.85),
    (r"quality\s+(?:engineer|lead|manager)", 0.8), (r"\bmetrology\b", 0.85),
    (r"sustaining\s+engineer", 0.8), (r"product\s+engineer", 0.8),
    (r"manufacturing\s+engineer", 0.9), (r"\bmte\b", 0.9),
    (r"field\s+(?:application|service)\s+engineer", 0.6),
)

TITLE_MEDIUM: Tuple[Tuple[str, float], ...] = (
    (r"\btest\b", 0.7), (r"validation", 0.7), (r"qualification", 0.7),
    (r"\bmanufacturing\b", 0.7), (r"characterization", 0.7), (r"calibration", 0.7),
    (r"embedded", 0.65), (r"firmware", 0.65), (r"automation", 0.65),
    (r"hardware", 0.6), (r"electrical", 0.6), (r"mechanical", 0.55),
    (r"software\s+engineer", 0.55), (r"systems?\s+engineer", 0.55),
    (r"silicon", 0.6), (r"operations", 0.5), (r"\bquality\b", 0.65),
)

TITLE_NEGATIVE: Tuple[Tuple[str, float], ...] = (
    (r"销售|营销|市场推广|人力资源|招聘|财务|会计|法务", 1.0),
    (r"\bsales\b", 1.0), (r"account\s+(executive|manager)", 1.0),
    (r"business\s+development", 1.0), (r"marketing", 1.0), (r"\bbrand\b", 0.9),
    (r"recruit", 1.0), (r"\bhr\b", 0.9), (r"finance|financial|accounting|audit", 1.0),
    (r"legal|counsel|compliance", 1.0), (r"store\s+(leader|manager)|retail", 1.0),
    (r"customer\s+(success|service|support)", 0.8), (r"business\s+operations", 0.8),
    (r"supply\s+chain|procurement|logistics|sourcing", 0.8),
    (r"program\s+manager", 0.5), (r"product\s+manager", 0.6),
    (r"designer|design\s+lead", 0.6),
)

SENIORITY_POSITIVE = (
    r"\bsenior\b", r"\bsr\.?\b", r"\bstaff\b", r"\bprincipal\b", r"\blead\b",
    r"\bmanager\b", r"\bdirector\b", r"\bhead\s+of\b",
)
SENIORITY_NEGATIVE = (
    r"\bintern\b", r"\binternship\b", r"\bnew\s+grad",
    # "New College Grad 2027" misses `\bgraduate\b`: the word is truncated.
    # Observed on a real NVIDIA posting that then scored 30/C instead of being
    # gated out — the model had to do the work the gate was supposed to do.
    r"college\s*grad",
    r"\bgraduate\s+program", r"\bfresh\s+grad", r"\brecent\s+grad",
    r"\bstudent\b", r"\bcampus\b", r"\bapprentice\b", r"\bjunior\b",
    # 中文标题常用「校招」，与「应届」同义（ASML: 「应用工程师-光刻方向（2027校招）」）。
    r"\bentry[- ]level\b", r"应届", r"校招", r"\bgraduate\b",
)

#: Score ceiling for a mis-levelled posting. Intern and fresh-graduate roles are
#: not "a somewhat worse match" for an experienced candidate — they are the wrong
#: job entirely, so a hard cap is the right shape. An additive penalty cannot do
#: this: measured on a real posting, an intern role scored 94 before the -22
#: adjustment and still landed at 72 (grade A) while its own explanation read
#: "实习/初级岗位，与候选人的资历级别不匹配".
SENIORITY_CAP = 25.0


def title_score(title: str) -> Tuple[float, float]:
    """Return (score 0..1, penalty 0..1) for a job title."""
    text = (title or "").lower()
    best = 0.0
    hits = 0
    for pattern, value in TITLE_STRONG + TITLE_MEDIUM:
        if re.search(pattern, text):
            best = max(best, value)
            hits += 1

    penalty = 0.0
    for pattern, value in TITLE_NEGATIVE:
        if re.search(pattern, text):
            penalty = max(penalty, value)

    if penalty and best < 0.9:
        best = min(best, 0.15)
    if hits >= 2 and best > 0:
        best = min(1.0, best + 0.1)
    return best, penalty


def seniority_adjust(title: str) -> Tuple[float, str, Optional[float]]:
    """Return (score adjustment, note, hard cap).

    The cap exists because an additive penalty cannot dominate a high raw score;
    see ``SENIORITY_CAP``. ``None`` means "no cap".
    """
    text = (title or "").lower()
    if any(re.search(p, text) for p in SENIORITY_NEGATIVE):
        return -22.0, "实习/初级岗位，与候选人的资历级别不匹配", SENIORITY_CAP
    if any(re.search(p, text) for p in SENIORITY_POSITIVE):
        return 3.0, "", None
    return 0.0, "", None
