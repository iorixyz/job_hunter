"""Domain model and small shared helpers."""

from __future__ import annotations

import datetime as _dt
import hashlib
import html
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

CITY_SHANGHAI = "Shanghai"
CITY_SHENZHEN = "Shenzhen"

# City spellings that appear across the five career sites.
_CITY_ALIASES = {
    CITY_SHANGHAI: ["shanghai", "上海"],
    CITY_SHENZHEN: ["shenzhen", "guangdong", "深圳"],
}

_COMPANY_NAMES = {
    "ti": "Texas Instruments (TI)",
    "apple": "Apple",
    "google": "Google",
    "nvidia": "NVIDIA",
    "meta": "Meta",
    "amazon": "Amazon",
    "pmi": "PMI",
    "keysight": "Keysight",
    "garmin": "Garmin",
    "suunto": "Suunto（中资控股）",
    "asml": "ASML",
    "qualcomm": "Qualcomm",
    "harman": "Harman",
    "microsoft": "Microsoft",
    "hp": "HP",
    "plexus": "Plexus",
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
}


def utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def utc_today() -> _dt.date:
    return utc_now().date()


def now_iso() -> str:
    return utc_now().replace(microsecond=0).isoformat()


def detect_cities(text: str, wanted: list[str]) -> list[str]:
    """Return which of ``wanted`` cities are mentioned in ``text``."""
    low = (text or "").lower()
    found = []
    for city in wanted:
        for alias in _CITY_ALIASES.get(city, [city.lower()]):
            if alias in low:
                found.append(city)
                break
    return found


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\u00a0]+")
_NL_RE = re.compile(r"\n{3,}")


def strip_html(value: Optional[str]) -> str:
    """Convert an HTML fragment to readable plain text."""
    if not value:
        return ""
    text = value
    # Block-level tags become newlines so bullet lists stay legible.
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|ul|ol|h[1-6]|tr)>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "• ", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = _NL_RE.sub("\n\n", text)
    return text.strip()


def clean_text(value: Optional[str]) -> str:
    """Normalise plain text coming from JSON payloads."""
    if not value:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = _NL_RE.sub("\n\n", text)
    return text.strip()


def parse_date_loose(value: Any) -> Optional[_dt.date]:
    """Parse the many date shapes the five sites return.

    Accepts ISO strings, ``Oct 06, 2026``, ``October  1, 2026``, unix
    timestamps (int/float or ``[seconds, nanos]``), and ``date`` objects.
    """
    if value is None or value == "":
        return None
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, (int, float)):
        return _from_unix(value)
    if isinstance(value, (list, tuple)) and value:
        head = value[0]
        if isinstance(head, (int, float)):
            return _from_unix(head)
        return parse_date_loose(head)
    if isinstance(value, dict):
        return None

    text = str(value).strip()
    if not text:
        return None

    # ISO first.
    iso = text.replace("Z", "+00:00")
    try:
        return _dt.datetime.fromisoformat(iso).date()
    except ValueError:
        pass
    try:
        return _dt.date.fromisoformat(text[:10])
    except ValueError:
        pass

    # Pure digits -> unix seconds/millis.
    if text.isdigit():
        return _from_unix(int(text))

    # Trailing timezone like "2026-08-05T17:13:13.208Z" already handled; strip
    # ordinal suffixes then try a list of explicit layouts.
    cleaned = re.sub(r"(\d{1,2})(st|nd|rd|th)\b", r"\1", text, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    for fmt in (
        "%b %d, %Y",
        "%B %d, %Y",
        "%d %b %Y",
        "%d %B %Y",
        # Harman (Avature) renders "24-Sep-2026".
        "%d-%b-%Y",
        "%d-%B-%Y",
        "%b-%d-%Y",
        "%Y/%m/%d",
        "%m/%d/%Y",
        "%b %d %Y",
        "%B %d %Y",
    ):
        try:
            return _dt.datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _from_unix(value: float) -> Optional[_dt.date]:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    if ts > 1e11:  # milliseconds
        ts /= 1000.0
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


def content_hash(*parts: str) -> str:
    h = hashlib.sha1()
    for part in parts:
        h.update((part or "").encode("utf-8", "ignore"))
        h.update(b"\x1f")
    return h.hexdigest()[:16]


@dataclass
class Job:
    """A single job posting, normalised across all sources."""

    source: str
    job_id: str
    title: str
    company: str = ""
    city: str = ""
    location: str = ""
    url: str = ""
    description: str = ""
    qualifications: str = ""
    team: str = ""
    employment_type: str = ""
    posted_date: Optional[str] = None  # ISO YYYY-MM-DD
    date_source: str = "unknown"  # posted | first_seen | unknown
    first_seen: str = ""
    last_seen: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    # Resume match (filled in by jobseeker.matching; 0 = not scored).
    match_score: int = 0
    match_grade: str = ""
    match_label: str = ""
    matched_skills: List[str] = field(default_factory=list)
    missing_skills: List[str] = field(default_factory=list)
    match_reason: str = ""
    match_source: str = ""          # offline | llm
    match_concept_score: int = 0    # layer 1 (concept match) only
    match_bm25_score: int = 0       # layer 2 (corpus relevance), 0-100
    match_gaps: List[str] = field(default_factory=list)

    # 两层打分的中间结果:
    # * match_stage1_score — 粗筛分：过门槛、并校准到与细化分同一刻度后的分数，
    #   每个岗位都有。没被细化过的岗位，最终分就等于它。
    # * match_gate — 门槛出局的原因（实习/非技术岗/领域不符），空串表示没过门槛。
    # * match_resume_score — 原始离线分（概念匹配 + BM25），保留用于追溯。
    # * match_ai_score — 细化分（大模型读 JD 后的判断），未判定为 0。
    # * match_score — 统一分：0.7*细化 + 0.3*粗筛；未细化时等于粗筛分。
    #   排序、筛选、通知一律用它。
    match_stage1_score: int = 0
    match_gate: str = ""
    match_resume_score: int = 0
    match_resume_reason: str = ""
    match_ai_score: int = 0
    match_ai_reason: str = ""

    # Transient: set by the store when a job is first added in this run.
    # Deliberately not persisted (see to_dict).
    matched_this_run: bool = False

    def __post_init__(self) -> None:
        if not self.company:
            self.company = _COMPANY_NAMES.get(self.source, self.source.title())

    @property
    def key(self) -> str:
        return f"{self.source}:{self.job_id}"

    # Effective date used for the "posted within N days" window. When a site
    # publishes no date (Meta) we fall back to the day we first observed it.
    def effective_date(self) -> Optional[_dt.date]:
        return parse_date_loose(self.posted_date) or parse_date_loose(self.first_seen)

    def summary(self, length: int = 220) -> str:
        text = self.description or self.qualifications or ""
        text = " ".join(text.split())
        return text[:length] + ("…" if len(text) > length else "")

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data.pop("matched_this_run", None)
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Job":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        payload = {k: v for k, v in (data or {}).items() if k in known}
        payload.setdefault("source", "unknown")
        payload.setdefault("job_id", "")
        payload.setdefault("title", "")
        return cls(**payload)
