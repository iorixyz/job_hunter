"""Seagate careers scraper (SAP SuccessFactors job feed, XML).

Seagate runs on SAP SuccessFactors Career Site Builder, but its JSON search
endpoint (``/services/jobs/search``) answers ``{"jobList": []}`` unconditionally
for every payload shape tried — it is effectively dead. What does work is the
site's job feed, which is served under a misleading name::

    GET https://seagatecareers.com/sitemap_index.xml

Despite the filename this is **not** a sitemap index — it is an RSS 2.0 /
Google-Base XML document holding every posting (~264) **with the full job
description inline** (HTML-escaped inside ``CDATA``), plus ``g:location`` and a
job id. One request returns the whole board, so no pagination is needed.

The catch: **that feed carries no posting date.** A second, narrower feed does::

    GET https://seagatecareers.com/services/rss/job/?locale=en_US&keywords=(country:CN)

It returns ``pubDate`` per item but is hard-capped at 20 items (``limit``,
``num``, ``pageSize`` etc. are all ignored), so it cannot replace the full feed.
This scraper therefore reads the full feed for content and merges in dates from
the filtered feed where the ids match; jobs with no date fall back to first-seen.

Dead ends recorded so they are not retried: Seagate is **not** on Workday
(``seagate.wd1/wd3/wd5`` all return HTTP 422 = tenant not found) and not on
Eightfold (``seagate.eightfold.ai`` does not resolve). Its careers pages 302 to a
geo-localised marketing page with no ATS links.
"""

from __future__ import annotations

import html as _html
import re
import xml.etree.ElementTree as _ET
from typing import Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

FEED_URL = "https://seagatecareers.com/sitemap_index.xml"
DATED_FEED_URL = "https://seagatecareers.com/services/rss/job/"
_GOOGLE_NS = "{http://base.google.com/ns/1.0}"


class SeagateScraper(BaseScraper):
    """Seagate Technology — hard drives and storage hardware."""

    source = "seagate"
    label = "Seagate"
    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        body = self._fetch(FEED_URL, result)
        items = self._parse_items(body)

        dates = self._dated_ids(result)
        if dates:
            self.log.debug("%s: 从搜索 feed 取得 %d 个发布日期", self.label, len(dates))

        found: Dict[str, Job] = {}
        for item in items:
            job = self._build_job(item, dates)
            if job is not None:
                found.setdefault(job.key, job)

        result.scanned = len(found)
        self.log.info(
            "%s: %d postings in %s (of %d on the board)",
            self.label, len(found), ", ".join(self.config.cities), len(items),
        )
        if items and not found:
            self.log.info(
                "%s: 全站 %d 条岗位中没有 %s 的职位（已在客户端逐条核对）",
                self.label, len(items), " / ".join(self.config.cities),
            )

        result.jobs.extend(found.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ feed
    def _fetch(self, url: str, result: ScrapeResult, params=None) -> str:
        response = self.http.get(
            url, params=params, headers={"Accept": "application/xml,text/xml"}
        )
        result.pages += 1
        return response.text or ""

    def _dated_ids(self, result: ScrapeResult) -> Dict[str, str]:
        """Map job id -> pubDate using the narrow, dated feed (best effort)."""
        country = self.cfg.get("country_code", "CN")
        try:
            body = self._fetch(
                DATED_FEED_URL,
                result,
                params={"locale": "en_US", "keywords": f"(country:{country})"},
            )
        except Exception as exc:  # noqa: BLE001 - dates are a bonus, not required
            self.log.debug("%s: 带日期的 feed 获取失败: %s", self.label, exc)
            return {}

        dates: Dict[str, str] = {}
        for item in self._parse_items(body):
            guid = item.get("guid")
            published = item.get("pubDate")
            if guid and published:
                dates[guid] = published
        return dates

    @staticmethod
    def _parse_items(body: str) -> List[Dict[str, str]]:
        if not body.strip():
            return []
        try:
            root = _ET.fromstring(body)
        except _ET.ParseError:
            return []
        items: List[Dict[str, str]] = []
        for node in root.iter("item"):
            record: Dict[str, str] = {}
            for child in node:
                tag = child.tag.split("}")[-1]
                record[tag] = child.text or ""
            record["location"] = node.findtext(f"{_GOOGLE_NS}location") or record.get("location", "")
            items.append(record)
        return items

    # ----------------------------------------------------------------- build
    def _build_job(self, item: Dict[str, str], dates: Dict[str, str]) -> Optional[Job]:
        title = clean_text(_html.unescape(item.get("title") or ""))
        link = clean_text(item.get("link"))
        location = clean_text(item.get("location"))
        if not title or not link:
            return None

        cities = [c for c in self.config.cities if c.lower() in location.lower()]
        if not cities:
            return None

        job_id = clean_text(item.get("guid")) or link.rstrip("/").rsplit("/", 1)[-1]
        description = strip_html(_html.unescape(item.get("description") or ""))

        posted = parse_date_loose(dates.get(job_id))
        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(cities),
            location=location,
            url=link,
            description=description,
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={
                "employer": clean_text(item.get("employer")),
                # The feed ships the full body inline.
                "detail_fetched": True,
                "detail_version": self.detail_version,
            },
        )
