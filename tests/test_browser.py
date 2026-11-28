"""Tests for the headless-render fallback.

No network and no browser launches here: what matters is that the renderer
degrades to a clear "unavailable" instead of pretending to work, and that the
rendered-page parser extracts a title/date/body from TE-shaped HTML.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.browser import BrowserRenderer, find_chrome, html_to_text  # noqa: E402
from jobseeker.models import Job  # noqa: E402
from jobseeker.scrapers import TeConnectivityScraper  # noqa: E402

# A trimmed copy of a real TE posting page after JS rendering: no <h1>, no
# datePosted meta, the body only exists as text between markers.
TE_PAGE = """<html><head><title>PRODUCT MANAGER IV Job Details | TE Connectivity</title></head>
<body><div>Job Alerts Link Apply now</div>
<div>Job Description</div>
<div>Job Title: PRODUCT MANAGER IV Posting Start Date: 10/29/26</div>
<div>Job Overview: TE Connectivity's Product Management Teams manage all aspects
of a product, from new product development to manufacturing to marketing.</div>
<div>What your background should look like: 7-10 years of experience.</div>
<div>ABOUT TE CONNECTIVITY TE Connectivity plc (NYSE: TEL) is a global industrial
technology leader.</div></body></html>"""


class TestRendererAvailability(unittest.TestCase):
    def test_off_means_off(self):
        renderer = BrowserRenderer(chrome="off")
        self.assertFalse(renderer.available)
        self.assertIn("off", renderer.unavailable_reason())

    def test_missing_explicit_path_is_not_available(self):
        renderer = BrowserRenderer(chrome="/definitely/not/chrome")
        self.assertFalse(renderer.available)
        self.assertIn("Chrome", renderer.unavailable_reason())

    def test_find_chrome_returns_empty_for_bogus_path(self):
        self.assertEqual(find_chrome("/nope/chrome"), "")

    def test_render_without_browser_returns_none(self):
        """Never raise: a missing browser must look like "no data", not a crash."""
        self.assertIsNone(BrowserRenderer(chrome="off").render("https://example.com"))


class TestHtmlToText(unittest.TestCase):
    def test_strips_scripts_styles_and_entities(self):
        text = html_to_text("<style>a{}</style><p>FATP &amp; GR&amp;R</p><script>x()</script>")
        self.assertIn("FATP & GR&R", text)
        self.assertNotIn("x()", text)

    def test_collapses_whitespace(self):
        self.assertEqual(html_to_text("<div>a\n\n   b</div>"), "a b")


class TestRenderedPageParsing(unittest.TestCase):
    def _parse(self, html):
        job = Job(source="te", job_id="1", title="SHANGHAI-STUB-SH-200000", url="https://x/1")
        parser = TeConnectivityScraper.__new__(TeConnectivityScraper)
        parser._parse_rendered(html, job)
        return job

    def test_title_comes_from_page_title(self):
        job = self._parse(TE_PAGE)
        self.assertEqual(job.title, "PRODUCT MANAGER IV")

    def test_body_and_date_come_from_visible_text(self):
        """TE has no datePosted meta; the date lives in the body copy."""
        job = self._parse(TE_PAGE)
        self.assertEqual(job.posted_date, "2026-10-29")
        self.assertEqual(job.date_source, "posted")
        self.assertIn("Product Management Teams", job.description)
        self.assertNotIn("ABOUT TE CONNECTIVITY", job.description)

    def test_unparseable_page_leaves_the_job_thin(self):
        """A shell page must not invent a description."""
        job = self._parse("<html><title>Search Jobs at TE Connectivity</title><body>cookie notice</body></html>")
        self.assertFalse((job.description or "").strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
