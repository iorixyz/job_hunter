"""Read the public role data actually used by Suunto China's Next.js board.

The initial HTML says zero until hydration. Parse only literal JSON-like role
data from the same-origin page assets, without executing downloaded JavaScript.
Retain published dates; old template listings must never become new postings.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlsplit

from ..models import Job, parse_date_loose, strip_html
from .base import BaseScraper
from .china import target_cities


def extract_roles(script):
    for match in re.finditer(r'\[\{\s*(?:id|"id")\s*:', script):
        start = match.start()
        depth, quoted, escaped = 0, False, False
        for index in range(start, len(script)):
            char = script[index]
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
                continue
            if char == '"':
                quoted = True
            elif char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    literal = script[start:index + 1]
                    converted = re.sub(
                        r'"(?:\\.|[^"\\])*"|([,{])\s*([A-Za-z_$][\w$]*)\s*:',
                        lambda m: m.group(0) if m.group(1) is None else
                        m.group(1) + '"' + m.group(2) + '":', literal)
                    try:
                        rows = json.loads(converted)
                    except ValueError:
                        break
                    required = {"id", "name", "city", "recruitType", "publishedAt", "description", "jobRequirements"}
                    if rows and all(isinstance(row, dict) and required <= row.keys() for row in rows):
                        return rows
                    break
    return None


class SuuntoScraper(BaseScraper):
    source = "suunto"
    label = "Suunto（中资控股）"
    page = "https://talent.suunto.cn/job-social"
    categories = {1: "软件", 2: "硬件", 3: "质量", 4: "工程", 5: "营销", 6: "项目管理"}

    def read_listings(self, result):
        html = self.http.get(self.page).text
        result.pages += 1
        paths = re.findall(r'<script\b[^>]*\bsrc=["\']([^"\']+)', html, re.I)
        # Framework/vendor bundles precede the role-data chunk on this board.
        for path in dict.fromkeys(paths):
            url = urljoin(self.page, path)
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "talent.suunto.cn" or not parsed.path.endswith(".js"):
                continue
            script = self.http.get(url).text
            result.pages += 1
            if "recruitType" not in script or "publishedAt" not in script:
                continue
            rows = extract_roles(script)
            if rows is not None:
                return self.build_jobs(rows)
        raise ValueError("未找到 Suunto 官网实际使用的职位数据；不能将初始 HTML 的零岗位当成完整结果")

    def build_jobs(self, rows):
        jobs = []
        for row in rows:
            if row.get("recruitType") != "social":
                continue
            cities = target_cities(str(row.get("city") or ""), self.config.cities)
            if not cities:
                continue
            posted = parse_date_loose(row.get("publishedAt"))
            if posted is None:
                raise ValueError("Suunto 官网发布日期缺失或无法解析，需核实数据结构")
            job_id = str(row["id"])
            jobs.append(Job(
                source=self.source, job_id=job_id, title=str(row["name"]),
                city=" / ".join(cities), location=str(row["city"]),
                url=f"https://talent.suunto.cn/job-detail/{job_id}",
                description=strip_html("\n".join(row.get("description") or [])),
                qualifications=strip_html("\n".join(filter(None, [
                    str(row.get("educationalRequirements") or ""),
                    str(row.get("yearsOfWork") or ""), *(row.get("jobRequirements") or [])]))),
                team=self.categories.get(row.get("jobType"), ""),
                posted_date=posted.isoformat(), date_source="posted",
                extra={"detail_fetched": True, "detail_version": "1",
                       "ownership": "芬兰品牌，中资猎声集团控股",
                       "experience_required": row.get("yearsOfWork", ""),
                       "education_required": row.get("educationalRequirements", ""),
                       "application_url": row.get("boosLink", ""),
                       "listing_status": "官网列出，实际在招状态需核实"}))
        return jobs

    def scrape(self):
        result = self.new_result()
        listed = self.read_listings(result)
        result.scanned = len(listed)
        cutoff = self.cutoff_date()
        result.jobs = [job for job in listed if parse_date_loose(job.posted_date) >= cutoff]
        excluded = len(listed) - len(result.jobs)
        if excluded:
            result.add_note(f"官网列出 {len(listed)} 条目标城市职位，其中 {excluded} 条发布日期超过当前窗口，未计为近期岗位；实际在招状态待核实")
        result.ok = True
        return result
