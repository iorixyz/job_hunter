"""Configuration loading and path handling.

All paths are resolved relative to the project root (the directory that holds
``config.json``) so the tool behaves identically when launched from cron/launchd
with an arbitrary working directory.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .notify import NotifyConfig
from typing import Any, Dict, List, Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")


@dataclass
class HttpConfig:
    timeout: int = 45
    retries: int = 3
    min_interval: float = 1.0
    user_agent: str = "Mozilla/5.0"
    # "auto" = 直连优先，失败再走系统代理（推荐）；"direct" 强制直连；
    # "system" 强制走系统代理；也可以直接写 "http://127.0.0.1:7897"。
    proxy: str = "auto"
    # JS 渲染：auto = 自动找系统 Chrome；off = 关闭；也可写浏览器可执行文件路径。
    browser: str = "auto"
    browser_timeout: int = 60


@dataclass
class ResumeConfig:
    """Where the resume lives and whether match scoring is enabled."""

    enabled: bool = True
    text_path: str = "resume/resume.txt"
    source_path: str = "resume/resume.docx"


@dataclass
class DedupeConfig:
    """Collapse the same requisition listed under several ids."""

    enabled: bool = True
    similarity: float = 0.90


@dataclass
class LLMConfig:
    """Optional LLM re-ranking of the shortlist.

    Disabled by default and skipped entirely when no key is present, so the
    scheduled scan never depends on the network beyond the career sites.
    """

    enabled: bool = False
    provider: str = "openai"                       # openai | anthropic | codex
    codex_binary: str = "codex"
    codex_reasoning_effort: str = "high"
    model: str = "deepseek-chat"
    base_url: str = "https://api.deepseek.com/v1"
    api_key_env: str = "JOBSEEKER_LLM_API_KEY"
    api_key_file: str = "secrets.json"
    # 两层打分：粗筛达到 stage_min_score 的岗位才做细化；新发现的岗位不受阈值
    # 限制（粗筛是召回筛，可能恰好漏掉它）。
    stage_min_score: int = 45
    # 单次扫描最多细化多少条，防止某天新增爆量把 API 预算打穿。
    max_judgments: int = 120
    # "新岗位"的判定窗口（首次发现于 N 天内），单位：天。
    new_job_days: int = 2
    # 新岗位在送判优先级上只拿「加分」，不是绝对优先——否则导入一个新源
    # （TE 一次 240 条）就能把细化预算全部吃掉。
    fresh_bonus: float = 8.0
    # 粗筛分低于这个值的新岗位，不再享受阈值豁免。
    fresh_floor: int = 25
    # 统一分里细化分占的权重：最终 = alpha*细化 + (1-alpha)*粗筛。
    blend_alpha: float = 0.7
    timeout: int = 90
    # Wall-clock budget for the whole re-ranking phase. macOS suspends a running
    # job when the machine sleeps; without this the phase would resume across
    # many brief DarkWake windows and stretch the run by hours.
    total_deadline: int = 300
    max_consecutive_failures: int = 3
    workers: int = 1
    max_tokens: int = 3000
    max_chars: int = 12000
    max_resume_chars: int = 12000
    json_mode: bool = True
    system_prompt: str = ""
    cache_path: str = "output/llm_cache.json"

    def resolved_cache_path(self, base_dir: str) -> str:
        import os

        return self.cache_path if os.path.isabs(self.cache_path) else os.path.join(base_dir, self.cache_path)

    def resolved_key_file(self, base_dir: str) -> str:
        import os

        return self.api_key_file if os.path.isabs(self.api_key_file) else os.path.join(base_dir, self.api_key_file)


@dataclass
class Config:
    cities: List[str] = field(default_factory=lambda: ["Shanghai", "Shenzhen"])
    lookback_days: int = 14
    #: Outer bound of the "long-open" tier. Senior roles commonly stay posted for
    #: months, so a 14-day-only view hides most of a large employer's openings —
    #: measured on NVIDIA: 210 open roles in Shanghai, of which only 39 were
    #: inside 14 days and 140 had been open 30+ days.
    long_open_days: int = 90
    retention_days: int = 120
    #: How many times to retry a source that failed outright in the same run.
    #:
    #: Failures cluster around machine suspend, not around broken endpoints: the
    #: same Workday tenants answer in ~2s from a shell right after a run reports
    #: them as timed out. A second attempt after the machine wakes recovers them.
    retry_failed_sources: int = 1
    source_workers: int = 1
    output_dir: str = "output"
    log_dir: str = "logs"
    http: HttpConfig = field(default_factory=HttpConfig)
    sources: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    resume: ResumeConfig = field(default_factory=ResumeConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    dedupe: DedupeConfig = field(default_factory=DedupeConfig)
    notify: "NotifyConfig" = field(default_factory=lambda: NotifyConfig())
    preferences: Dict[str, Any] = field(default_factory=dict)

    # ---- derived absolute paths -------------------------------------------
    @property
    def output_path(self) -> str:
        return self._abs(self.output_dir)

    @property
    def log_path(self) -> str:
        return self._abs(self.log_dir)

    @property
    def resume_text_path(self) -> str:
        return self._abs(self.resume.text_path)

    @property
    def resume_source_path(self) -> str:
        return self._abs(self.resume.source_path)

    @property
    def state_file(self) -> str:
        return os.path.join(self.output_path, "state.json")

    @property
    def lock_file(self) -> str:
        """Guards against two scans (e.g. a suspended one and the next day's)."""
        return os.path.join(self.output_path, ".scan.lock")

    @property
    def html_file(self) -> str:
        return os.path.join(self.output_path, "jobs.html")

    @property
    def excel_file(self) -> str:
        return os.path.join(self.output_path, "jobs.xlsx")

    def _abs(self, p: str) -> str:
        return p if os.path.isabs(p) else os.path.join(PROJECT_ROOT, p)

    def source_cfg(self, name: str) -> Dict[str, Any]:
        return self.sources.get(name, {}) or {}

    @property
    def fetch_days(self) -> int:
        """How far back scrapers should collect.

        Must cover the widest window anything is displayed in, otherwise the
        long-open tier would be empty no matter what the report is told to show.
        """
        widest = self.long_open_days
        for name in self.sources:
            widest = max(widest, self.source_lookback(name))
        return max(self.lookback_days, widest)

    def source_lookback(self, name: str) -> int:
        """Freshness window for one source, defaulting to the global one.

        Some employers post to a region only a few times a year (PMI averages
        under one China posting a month), so a 14-day window would almost always
        show nothing. A per-source override keeps those visible without widening
        the window for the high-volume sources.
        """
        raw = self.source_cfg(name).get("lookback_days")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return self.lookback_days
        return max(1, value)

    def lookback_map(self, sources: Optional[List[str]] = None) -> Dict[str, int]:
        names = sources or self.enabled_sources()
        return {name: self.source_lookback(name) for name in names}

    def is_enabled(self, name: str) -> bool:
        return bool(self.source_cfg(name).get("enabled", True))

    def enabled_sources(self) -> List[str]:
        return [s for s in self.sources if self.is_enabled(s)]

    def ensure_dirs(self) -> None:
        os.makedirs(self.output_path, exist_ok=True)
        os.makedirs(self.log_path, exist_ok=True)


def load_config(path: str | None = None) -> Config:
    """Load ``config.json``, falling back to built-in defaults when absent."""
    cfg_path = path or DEFAULT_CONFIG_PATH
    raw: Dict[str, Any] = {}
    if os.path.exists(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)

    http_raw = raw.get("http", {}) or {}
    http = HttpConfig(
        timeout=int(http_raw.get("timeout", 45)),
        retries=int(http_raw.get("retries", 3)),
        min_interval=float(http_raw.get("min_interval", 1.0)),
        user_agent=http_raw.get("user_agent", "Mozilla/5.0"),
        proxy=str(http_raw.get("proxy", "auto")),
        browser=str(http_raw.get("browser", "auto")),
        browser_timeout=int(http_raw.get("browser_timeout", 60)),
    )

    default_sources = {
        "suunto": {"enabled": True, "source_deadline": 180},
        "ti": {"enabled": True, "max_pages": 10, "detail_workers": 3,
               "detail_deadline": 240, "source_deadline": 420},
        "bosch": {
            "enabled": 'True',
            "max_pages": 6,
            "detail_workers": 4,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "westerndigital": {
            "enabled": 'True',
            "max_pages": 6,
            "detail_workers": 4,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "teradyne": {
            "enabled": 'True',
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 360,
        },
        "celestica": {
            "enabled": 'True',
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 360,
        },
        "dell": {
            "enabled": 'True',
            "max_pages": 5,
            "detail_workers": 3,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "zebra": {
            "enabled": 'True',
            "max_pages": 15,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 300,
        },
        "sanmina": {
            "enabled": 'True',
            "max_pages": 10,
            "detail_workers": 4,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "siemens": {
            "enabled": 'True',
            "max_pages": 12,
            "detail_workers": 3,
            "detail_deadline": 240,
            "source_deadline": 420,
        },
        "nokia": {
            "enabled": 'True',
            "max_pages": 5,
            "detail_workers": 3,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "dyson": {
            "enabled": 'True',
            "max_pages": 15,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 420,
        },
        "seagate": {
            "enabled": 'True',
            "country_code": 'CN',
            "source_deadline": 300,
        },
        "logitech": {
            "enabled": True,
            "max_pages": 15,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 420,
        },
        "bose": {
            "enabled": True,
            "max_pages": 6,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 300,
        },
        "sonos": {
            "enabled": True,
            "max_pages": 10,
            "detail_workers": 3,
            "detail_deadline": 180,
            "source_deadline": 240,
        },
        "signify": {
            "enabled": True,
            "max_pages": 15,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 360,
        },
        "shure": {
            "enabled": True,
            "max_pages": 6,
            "detail_workers": 3,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "wsaudiology": {
            "enabled": True,
            "max_pages": 30,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 360,
        },
        "philips": {
            "enabled": True,
            "max_pages": 20,
            "detail_workers": 4,
            "detail_deadline": 300,
            "source_deadline": 420,
        },
        "bissell": {
            "enabled": True,
            "max_pages": 10,
            "detail_workers": 3,
            "detail_deadline": 180,
            "source_deadline": 240,
        },
        "intel": {
            "enabled": True,
            "max_pages": 20,
            "detail_workers": 4,
            "detail_deadline": 300,
            "source_deadline": 420,
        },
        "ericsson": {
            "enabled": True,
            "max_pages": 12,
            "detail_workers": 2,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "abb": {
            "enabled": True,
            "max_pages": 40,
            "detail_workers": 3,
            "detail_deadline": 240,
            "source_deadline": 480,
        },
        "airbus": {
            "enabled": True,
            "max_pages": 6,
            "detail_workers": 3,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "apple": {
            "enabled": True,
            "max_pages": 25,
            "detail_workers": 4,
            "max_detail_fetches": 60,
            "detail_deadline": 300,
            "source_deadline": 480,
        },
        "google": {"enabled": True, "max_pages": 5, "source_deadline": 240},
        "nvidia": {
            "enabled": True,
            "max_pages": 15,
            "detail_workers": 4,
            "detail_deadline": 240,
            "source_deadline": 300,
        },
        "meta": {
            "enabled": True,
            "max_detail_fetches": 60,
            "detail_min_interval": 3.0,
            "source_deadline": 420,
        },
        "amazon": {"enabled": True, "page_size": 100, "max_pages": 8, "source_deadline": 240},
        "keysight": {
            "enabled": True,
            "page_size": 100,
            "max_pages": 12,
            "source_deadline": 240,
        },
        "garmin": {
            "enabled": True,
            "page_size": 100,
            "max_pages": 12,
            "source_deadline": 240,
        },
        "asml": {
            "enabled": True,
            "max_pages": 4,
            "source_deadline": 240,
        },
        "qualcomm": {
            "enabled": True,
            "max_pages": 12,
            "detail_workers": 2,
            "detail_deadline": 180,
            "source_deadline": 300,
            "extra_locations": {"Guangdong": "Shenzhen"},
        },
        "harman": {
            "enabled": True,
            "max_pages": 20,
            "detail_workers": 3,
            "detail_deadline": 120,
            "source_deadline": 240,
            "search_country": True,
            "full_scan": False,
        },
        "microsoft": {
            "enabled": True,
            "max_pages": 15,
            "detail_workers": 2,
            "detail_deadline": 240,
            "source_deadline": 360,
        },
        "hp": {
            "enabled": True,
            "max_pages": 15,
            "detail_workers": 2,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "plexus": {
            "enabled": True,
            "max_pages": 15,
            "detail_workers": 2,
            "detail_deadline": 180,
            "source_deadline": 300,
        },
        "pmi": {
            "enabled": True,
            "max_pages": 10,
            "detail_workers": 4,
            "detail_deadline": 180,
            "source_deadline": 240,
            # PMI posts to China only a few times a year; see source_lookback().
            "lookback_days": 60,
        },
    }
    sources = dict(default_sources)
    for name, overrides in (raw.get("sources") or {}).items():
        merged = dict(sources.get(name, {}))
        merged.update(overrides or {})
        sources[name] = merged

    resume_raw = raw.get("resume") or {}
    resume = ResumeConfig(
        enabled=bool(resume_raw.get("enabled", True)),
        text_path=resume_raw.get("text_path", "resume/resume.txt"),
        source_path=resume_raw.get("source_path", "resume/resume.docx"),
    )

    llm_raw = raw.get("llm") or {}
    llm = LLMConfig(
        workers=min(8, max(1, int(llm_raw.get("workers", 1)))),
        max_consecutive_failures=max(1, int(llm_raw.get("max_consecutive_failures", 3))),
        enabled=bool(llm_raw.get("enabled", False)),
        provider=llm_raw.get("provider", "openai"),
        codex_binary=llm_raw.get("codex_binary", "codex"),
        codex_reasoning_effort=llm_raw.get("codex_reasoning_effort", "high"),
        model=llm_raw.get("model", "deepseek-chat"),
        base_url=llm_raw.get("base_url", "https://api.deepseek.com/v1"),
        api_key_env=llm_raw.get("api_key_env", "JOBSEEKER_LLM_API_KEY"),
        api_key_file=llm_raw.get("api_key_file", "secrets.json"),
        stage_min_score=int(llm_raw.get("stage_min_score", 45)),
        max_judgments=int(llm_raw.get("max_judgments", 120)),
        new_job_days=int(llm_raw.get("new_job_days", 2)),
        fresh_bonus=float(llm_raw.get("fresh_bonus", 8)),
        fresh_floor=int(llm_raw.get("fresh_floor", 25)),
        blend_alpha=float(llm_raw.get("blend_alpha", 0.7)),
        timeout=int(llm_raw.get("timeout", 90)),
        total_deadline=int(llm_raw.get("total_deadline", 300)),
        max_tokens=int(llm_raw.get("max_tokens", 3000)),
        max_chars=int(llm_raw.get("max_chars", 12000)),
        max_resume_chars=int(llm_raw.get("max_resume_chars", 12000)),
        json_mode=bool(llm_raw.get("json_mode", True)),
        system_prompt=llm_raw.get("system_prompt", "") or "",
        cache_path=llm_raw.get("cache_path", "output/llm_cache.json"),
    )

    dedupe_raw = raw.get("dedupe") or {}
    dedupe = DedupeConfig(
        enabled=bool(dedupe_raw.get("enabled", True)),
        similarity=float(dedupe_raw.get("similarity", 0.90)),
    )

    notify_raw = raw.get("notify") or {}
    notify = NotifyConfig(
        enabled=bool(notify_raw.get("enabled", True)),
        desktop=bool(notify_raw.get("desktop", notify_raw.get("macos", True))),
        sound=notify_raw.get("sound", "Glass"),
        min_grade=notify_raw.get("min_grade", "B"),
        max_items=int(notify_raw.get("max_items", 5)),
        only_new=bool(notify_raw.get("only_new", True)),
        email_enabled=bool(notify_raw.get("email_enabled", False)),
        smtp_host=notify_raw.get("smtp_host", ""),
        smtp_port=int(notify_raw.get("smtp_port", 587)),
        smtp_user=notify_raw.get("smtp_user", ""),
        smtp_password_env=notify_raw.get("smtp_password_env", "JOBSEEKER_SMTP_PASSWORD"),
        smtp_password_file=notify_raw.get("smtp_password_file", "secrets.json"),
        use_tls=bool(notify_raw.get("use_tls", True)),
        mail_from=notify_raw.get("mail_from", ""),
        mail_to=list(notify_raw.get("mail_to") or []),
    )

    return Config(
        cities=list(raw.get("cities") or ["Shanghai", "Shenzhen"]),
        lookback_days=int(raw.get("lookback_days", 14)),
        long_open_days=int(raw.get("long_open_days", 90)),
        retention_days=int(raw.get("retention_days", 120)),
        retry_failed_sources=int(raw.get("retry_failed_sources", 1)),
        source_workers=min(8, max(1, int(raw.get("source_workers", 1)))),
        output_dir=raw.get("output_dir", "output"),
        log_dir=raw.get("log_dir", "logs"),
        http=http,
        sources=sources,
        resume=resume,
        llm=llm,
        dedupe=dedupe,
        notify=notify,
        preferences=dict(raw.get("preferences") or {}),
    )
