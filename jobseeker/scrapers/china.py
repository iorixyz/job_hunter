"""Official mainland Garmin board, combined with its international Jibe board."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser

from ..models import Job, strip_html
from .base import BaseScraper, ScrapeResult
from .jibe import GarminScraper


CITY_NAMES = {"Shanghai": "上海", "Shenzhen": "深圳", "Dongguan": "东莞",
              "Guangzhou": "广州", "Huizhou": "惠州"}


def target_cities(location, wanted):
    return [city for city in wanted if city.lower() in location.lower()
            or CITY_NAMES.get(city, city) in location]


class _GarminTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.rows, self.row, self.cell = [], None, None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.depth or "specStyle" in dict(attrs).get("class", "").split():
                self.depth += 1
        elif self.depth:
            if tag == "tr":
                self.row = []
            elif tag in ("td", "th"):
                self.cell = []
            elif self.cell is not None:
                self.cell.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag == "table" and self.depth:
            self.depth -= 1
        elif self.depth and tag in ("td", "th") and self.cell is not None:
            if self.row is not None:
                self.row.append(strip_html("".join(self.cell)))
            self.cell = None
        elif self.depth and tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif self.cell is not None:
            self.cell.append(f"</{tag}>")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


class GarminChinaScraper(BaseScraper):
    source = "garmin"
    label = "Garmin 中国官网"
    page = "https://www.garmin.com.cn/job/"

    def parse_jobs(self, html):
        table = _GarminTable()
        table.feed(html)
        if not table.rows or not any("职位" in row for row in table.rows):
            raise ValueError("佳明中国官网职位表缺失，不能视为零岗位")
        jobs, department = [], ""
        for cells in table.rows:
            if "职位" in cells:
                continue
            if len(cells) == 5 and department:
                cells = [department, *cells]
            if len(cells) != 6:
                raise ValueError("佳明中国职位表结构变化，保留既有岗位")
            department, title, body, requirements, location, count = cells
            cities = target_cities(location, self.config.cities)
            regional = "华南" in location and any(
                c in self.config.cities for c in ("Shenzhen", "Dongguan", "Guangzhou", "Huizhou"))
            if not cities and not regional:
                continue
            identity = hashlib.sha256(f"{title}|{location}".encode()).hexdigest()[:16]
            jobs.append(Job(
                source=self.source, job_id=f"cn-{identity}", title=title,
                city=" / ".join(cities) if cities else "华南（具体城市待确认）",
                location=location, url=self.page, description=body,
                qualifications=requirements, team=department, date_source="unknown",
                extra={"detail_fetched": True, "detail_version": "1", "hiring_count": count,
                       "board": "china", "location_uncertain": not bool(cities),
                       "posting_date_note": "中国官网未提供发布日期；首次发现不代表新发布"}))
        return jobs

    def scrape(self):
        result = self.new_result()
        response = self.http.get(self.page)
        result.pages = 1
        result.jobs = self.parse_jobs(response.text)
        result.scanned = len(result.jobs)
        result.ok = True
        result.add_note("中国官网岗位未提供发布日期；华南居家岗位的具体常驻城市待确认")
        return result


class GarminCombinedScraper(BaseScraper):
    source = "garmin"
    label = "Garmin"

    def scrape(self):
        result = self.new_result()
        completed = 0
        failures = []
        for cls in (GarminScraper, GarminChinaScraper):
            try:
                child = cls(self.config, self.http, self.log, self.known_jobs).scrape()
                if not child.ok:
                    raise ValueError(child.error or "未取得有效列表")
                completed += 1
                result.jobs.extend(child.jobs)
                result.pages += child.pages
                result.scanned += child.scanned
                result.partial |= child.partial
                for note in child.notes:
                    result.add_note(note)
            except Exception as exc:
                failures.append(f"{cls.__name__}: {exc}")
        result.ok = completed > 0
        result.partial |= bool(failures)
        result.error = "; ".join(failures) if not result.ok else ""
        for failure in failures:
            result.add_note(failure)
        return result
