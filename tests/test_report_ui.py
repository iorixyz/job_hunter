"""Tests for the report's UI structure.

Two things were changed because the report stops scaling as companies are added:

* the per-source status list printed a green row for *every* source, so 26 rows
  of "正常" pushed the job table down the page — only exceptions are rendered now;
* company/city were flat chip rows, which do not scale past a handful of
  employers — they are now Excel-style per-column filters on the table header.

These are structural assertions (the real behaviour is JavaScript), which is the
level at which a regression is worth catching here.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.models import Job  # noqa: E402
from jobseeker.report import _exceptions, _source_health, write_html  # noqa: E402
from jobseeker.store import MergeStats  # noqa: E402


def job(job_id, **kw):
    base = dict(source="acme", job_id=job_id, title="Test Engineer",
                company="Acme", city="Shenzhen", posted_date="2026-10-10")
    base.update(kw)
    return Job(**base)


class TestExceptionsOnly(unittest.TestCase):
    def test_healthy_sources_are_not_rendered(self):
        entries = [("apple", {"ok": True, "scanned": 48, "last_run": "2026-10-14T00:00:00Z"}),
                   ("nvidia", {"ok": True, "scanned": 210, "last_run": "2026-10-14T00:00:00Z"})]
        self.assertEqual(_exceptions(entries), "",
                         "全部正常时不应渲染任何来源行")

    def test_failed_source_is_rendered_with_its_error(self):
        entries = [("apple", {"ok": True, "scanned": 1}),
                   ("nvidia", {"ok": False, "scanned": 0, "error": "HTTP 503"})]
        html = _exceptions(entries)
        self.assertIn("NVIDIA", html)
        self.assertIn("抓取失败", html)
        self.assertIn("HTTP 503", html)
        self.assertNotIn("Apple", html, "正常来源不应出现")

    def test_partial_source_is_rendered_and_explains_no_deletion(self):
        entries = [("bosch", {"ok": True, "partial": True, "scanned": 12})]
        html = _exceptions(entries)
        self.assertIn("部分结果", html)
        self.assertIn("不删除", html)

    def test_timeout_without_results_is_flagged(self):
        entries = [("siemens", {"ok": False, "partial": True, "scanned": 0})]
        html = _exceptions(entries)
        self.assertIn("超时且无结果", html)

    def test_health_counts(self):
        entries = [("a", {"ok": True}), ("b", {"ok": True, "partial": True}),
                   ("c", {"ok": False})]
        self.assertEqual(_source_health(entries), (1, 3))


class TestHtmlStructure(unittest.TestCase):
    def _render(self, sources):
        import tempfile

        stats = MergeStats()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.html")
            write_html(path, [job("1")], stats, sources, lookback_days=14,
                       long_open_days=180, resume_label="resume.docx")
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()

    def test_column_filter_buttons_exist(self):
        html = self._render({"apple": {"ok": True}})
        for col in ("company", "city", "team"):
            self.assertIn(f'data-col="{col}"', html, f"{col} 应有列筛按钮")
        self.assertIn('id="fpop"', html, "应有筛选弹层容器")

    def test_flat_chip_filters_are_gone(self):
        html = self._render({"apple": {"ok": True}})
        self.assertNotIn('id="companies"', html)
        self.assertNotIn('id="cities"', html)
        self.assertNotIn("buildChips", html)

    def test_tier_filters_remain(self):
        html = self._render({"apple": {"ok": True}})
        self.assertIn('id="tierNew"', html)
        self.assertIn('id="tierLong"', html)

    def test_window_numbers_are_interpolated(self):
        html = self._render({"apple": {"ok": True}})
        self.assertIn("新岗位 ≤14 天", html)
        # The upper bound must come from the caller, not the writer's default.
        self.assertIn("长期在招 14-180 天", html)
        self.assertNotIn("14-90 天", html)
        leftover = set(re.findall(r"\{[a-z_]+\}", html[html.find("</style>"):]))
        self.assertEqual(leftover, set(), f"模板占位符未替换: {leftover}")

    def test_filter_input_rules_are_scoped(self):
        """A bare `.fpop input` rule breaks the checkbox rows.

        It gave every checkbox ``width:100%``, so inside the flex row the box
        stretched and pushed its label to the far right. The search box must be
        targeted by type and the checkbox reset explicitly.
        """
        html = self._render({"apple": {"ok": True}})
        style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
        self.assertIn(".fpop input[type=search]", style)
        self.assertIn(".fpop input[type=checkbox]", style)
        self.assertNotRegex(
            style, r"\.fpop input\s*\{",
            "不应存在未限定类型的 `.fpop input` 规则（会破坏复选框排版）",
        )

    def test_sort_indicator_does_not_destroy_header_children(self):
        """applySortIndicator must not assign th.textContent.

        Doing so deletes the column-filter button that lives inside the header
        cell — the button disappeared from the DOM entirely.
        """
        html = self._render({"apple": {"ok": True}})
        script = html[html.find("function applySortIndicator"):]
        body = script[: script.find("</script>")]

        # The primary path must write into the label span; writing th.textContent
        # unconditionally is what wiped the filter button out of the DOM.
        self.assertIn("span.textContent = text", body, "应写进 .thlabel 而不是整个 th")
        primary = body.index("span.textContent = text")
        fallback = body.find("th.textContent =")
        self.assertTrue(
            fallback == -1 or fallback > primary,
            "th.textContent 只应作为没有 .thlabel 时的兜底分支",
        )
        self.assertIn(".thlabel", body)

    def test_header_labels_are_wrapped(self):
        html = self._render({"apple": {"ok": True}})
        # 最终分 / 公司 / 职位 / 粗筛分 / 细化分 / 城市 / 发布日期 / 团队 / 工作地点
        self.assertEqual(html.count('class="thlabel"'), 11,
                         "每个可排序表头都应有 .thlabel 包裹文字")
        self.assertIn('<th data-k="match">', html, "应有统一的最终分列")
        self.assertIn('<th data-k="stage1">', html, "应有独立的粗筛分列")
        self.assertIn('<th data-k="ai">', html, "应有独立的细化分列")

    def test_sortable_headers_map_to_real_payload_fields(self):
        """每个表头的 data-k 必须能落到岗位数据里的真实字段。

        踩过的坑：表头叫 ``stage1`` / ``ai``，数据字段却是 ``stage1_score`` /
        ``ai_score``，比较器直接读 ``a[sortKey]``，取到 undefined 后所有行相等，
        点表头看起来完全没反应。这里把「表头 → 排序字段 → 数据字段」三者的
        一致性钉住。
        """
        import json

        html = self._render({"apple": {"ok": True}})
        payload = re.search(r"const JOBS = (\[.*?\]);", html, re.S)
        self.assertIsNotNone(payload, "页面应内嵌 JOBS 数据")
        keys = set(json.loads(payload.group(1))[0])

        mapping_block = re.search(r"const SORT_FIELDS = \{(.*?)\};", html, re.S)
        self.assertIsNotNone(mapping_block, "应有 data-k → 数据字段的映射表")
        mapping = dict(re.findall(r'(\w+):\s*"(\w+)"', mapping_block.group(1)))

        headers = re.findall(r'<th data-k="(\w+)"', html)
        self.assertTrue(headers, "应有可排序表头")
        for header in headers:
            field = mapping.get(header, header)
            self.assertIn(field, keys,
                          f"表头 {header} 的排序字段 {field} 不在岗位数据里，排序会静默失效")

    def test_healthy_run_shows_one_line_and_no_status_rows(self):
        html = self._render({"apple": {"ok": True}, "nvidia": {"ok": True}})
        self.assertIn("来源 2/2 家正常", html)
        block = re.search(r'<div class="srcs" id="srcs">(.*?)</div>\s*</header>', html, re.S)
        self.assertIsNotNone(block)
        self.assertEqual(block.group(1).strip(), "", "全部正常时异常区应为空")

    def test_failing_source_appears_in_the_page(self):
        html = self._render({"apple": {"ok": True},
                             "nvidia": {"ok": False, "error": "HTTP 503"}})
        self.assertIn("来源 1/2 家正常", html)
        self.assertIn("HTTP 503", html)
        self.assertIn("1 家需要关注", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestWriterWiring(unittest.TestCase):
    """The pipeline must pass the window bound through to both writers.

    The writers default ``long_open_days`` to 90. If the call site forgets the
    argument the report quietly claims a 14-90 day window while the scanner
    actually collected 180 days — the numbers on screen stop matching the data.
    A positional-argument call site made an earlier patch a silent no-op.
    """

    def test_pipeline_passes_long_open_days_to_both_writers(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "jobseeker", "pipeline.py")
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()

        for writer in ("write_html(", "write_excel("):
            start = source.index(writer)
            call = source[start:start + 420]
            self.assertIn("long_open_days=self.config.long_open_days", call,
                          f"{writer} 调用缺少 long_open_days")

    def test_both_writers_accept_and_default_the_parameter(self):
        """Both must accept the keyword, or the pipeline call raises TypeError.

        This is not hypothetical: the pipeline was updated to pass it to
        ``write_excel`` before that signature had the parameter, which would have
        crashed every report at the end of a long scan.
        """
        import inspect

        from jobseeker.report import write_excel, write_html

        defaults = {}
        for fn in (write_html, write_excel):
            params = inspect.signature(fn).parameters
            self.assertIn("long_open_days", params,
                          f"{fn.__name__} 缺少 long_open_days 参数")
            defaults[fn.__name__] = params["long_open_days"].default
        self.assertEqual(defaults["write_html"], defaults["write_excel"],
                         "两个 writer 的默认值应一致")


def _fn_body(html, name):
    """Extract a JS function body by brace matching.

    Slicing to the next "\nfunction " breaks for the last function in a block,
    and silently truncates when the following statement is not a declaration.
    """
    declaration = re.search(r"function\s+" + re.escape(name) + r"\s*\(", html)
    if declaration is None:
        raise AssertionError(f"未找到 {name} 的函数声明")
    start = declaration.start()
    open_brace = html.index("{", start)
    depth = 0
    for i in range(open_brace, len(html)):
        if html[i] == "{":
            depth += 1
        elif html[i] == "}":
            depth -= 1
            if depth == 0:
                return html[open_brace:i + 1]
    raise AssertionError(f"未找到 {name} 的函数体")


class TestMonitoredCompanyFilter(unittest.TestCase):
    def _render(self, reference=True):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            if reference:
                with open(os.path.join(tmp, "suunto_reference_jobs.html"), "w") as fh:
                    fh.write("historical jobs")
            path = os.path.join(tmp, "jobs.html")
            write_html(path, [job("1"), job("2")], MergeStats(),
                       {"acme": {"ok": True},
                        "suunto": {"ok": True, "notes": ["旧岗位，状态待核实"]}},
                       lookback_days=14)
            with open(path, encoding="utf-8") as fh:
                return fh.read()

    def _evaluate(self, html, expression):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("需要 node 才能执行筛选行为测试")
        declarations = "\n".join(
            re.search(r"const " + name + r" = (.*?);", html).group(0)
            for name in ("JOBS", "MONITORED_COMPANIES"))
        functions = "\n".join("function " + name + args + _fn_body(html, name)
                              for name, args in (("distinctValues", "(col)"),
                                                 ("selectedCompanyNotice", "()")))
        script = (declarations + '\nconst COLS={company:{values:()=>JOBS.map(j=>j.company)}};'
                  + '\nconst SEL={company:null};\n' + functions
                  + '\nprocess.stdout.write(JSON.stringify(' + expression + '));')
        result = subprocess.run([node, "-e", script], capture_output=True,
                                text=True, timeout=30, check=True)
        return json.loads(result.stdout)

    def test_zero_job_company_is_selectable_without_inflating_counts(self):
        entries = dict(self._evaluate(self._render(), 'distinctValues("company")'))
        self.assertEqual(entries, {"Acme": 2, "Suunto（中资控股）": 0})

    def test_selecting_empty_company_exposes_reference_and_source_note(self):
        notice = self._evaluate(self._render(),
                               '(SEL.company=new Set(["Suunto（中资控股）"]),selectedCompanyNotice())')
        self.assertEqual(notice["reference"], "suunto_reference_jobs.html")
        self.assertEqual(notice["notes"], ["旧岗位，状态待核实"])
        for selection in ('null', 'new Set(["Acme"])',
                          'new Set(["Acme","Suunto（中资控股）"])'):
            self.assertIsNone(self._evaluate(self._render(),
                              '(SEL.company=' + selection + ',selectedCompanyNotice())'))

    def test_missing_reference_does_not_create_broken_link(self):
        notice = self._evaluate(self._render(reference=False),
                               '(SEL.company=new Set(["Suunto（中资控股）"]),selectedCompanyNotice())')
        self.assertIsNone(notice["reference"])


class TestUiStatePersistence(unittest.TestCase):
    """The view must survive a reload.

    Reported symptom: after 30-50 seconds the page appeared to reset, throwing
    away the filters and sort order just set. The report has no timer and no
    reload call, and the file on disk was not being rewritten — so the reload
    comes from the viewer (a discarded tab restored under memory pressure, or a
    preview pane refreshing). That cannot be prevented from inside the page, so
    the state is persisted instead and restored on load.
    """

    def _render(self):
        import tempfile

        from jobseeker.store import MergeStats

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.html")
            write_html(path, [job("1")], MergeStats(), {"apple": {"ok": True}},
                       lookback_days=14, long_open_days=180, resume_label="resume.docx")
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()

    def test_state_is_saved_and_restored(self):
        html = self._render()
        self.assertIn("saveState", html)
        self.assertIn("restoreState", html)
        self.assertIn("jobseeker.ui.v1", html)
        self.assertRegex(html, r"restoreState\(\);\s*\nrender\(\);",
                         "必须先恢复状态再首次渲染")

    def test_save_is_wired_into_render(self):
        """Without this the state is never written after the first paint."""
        html = self._render()
        body = _fn_body(html, "render")
        self.assertIn("saveState()", body, "render() 结尾应保存状态")

    def test_two_channels_because_neither_is_reliable(self):
        """localStorage is blocked on file:// by Safari and in private mode."""
        html = self._render()
        self.assertIn("localStorage.setItem", html)
        self.assertIn("history.replaceState", html)
        self.assertIn("location.hash", html)

    def test_hash_writes_do_not_pollute_history(self):
        """Assigning location.hash on every render fills the back button."""
        html = self._render()
        self.assertIn("replaceState", html)
        segment = html[html.index("function saveState"):]
        segment = segment[:segment.index("\nfunction ")]
        self.assertNotRegex(segment, r"location\.hash\s*=",
                            "应使用 replaceState 而不是直接赋值 hash")

    def test_storage_access_is_guarded(self):
        """An unguarded access throws in private mode and breaks the page."""
        html = self._render()
        for fn in ("saveState", "restoreState", "clearState"):
            body = html[html.index("function " + fn):]
            body = body[:body.index("\nfunction ", 10)]
            self.assertIn("catch", body, f"{fn} 必须捕获存储异常")

    def test_stale_saved_values_are_dropped(self):
        """A saved company that no longer exists would hide every row."""
        html = self._render()
        body = _fn_body(html, "restoreState")
        self.assertIn("known", body)
        self.assertIn("filter", body)

    def test_reset_button_exists_and_clears_state(self):
        html = self._render()
        self.assertIn('id="resetAll"', html)
        body = _fn_body(html, "resetAll")
        self.assertIn("clearState", body)
        self.assertIn("render()", body)

    def test_restored_sort_is_reflected_in_the_controls(self):
        """Restoring without re-highlighting the chips looks like a reset."""
        html = self._render()
        body = _fn_body(html, "restoreState")
        for control in ("newOnly", "strongOnly", "tierNew", "tierLong"):
            self.assertIn(control, body, f"恢复后应回写 {control} 的高亮状态")
        self.assertIn("fbtn", body)

    def test_default_state_is_not_persisted(self):
        """Reset calls render(), which calls saveState().

        Without a default-state guard the reset re-persists itself, so the URL
        keeps an encoded blob that means "no filters" and clearState() is a no-op.
        """
        html = self._render()
        body = _fn_body(html, "saveState")
        self.assertIn("isDefaultState", body)
        self.assertIn("clearState", body)

    def test_default_state_matches_the_initial_view(self):
        html = self._render()
        body = _fn_body(html, "isDefaultState")
        # The declared default must be the view the page actually opens with.
        for expected in ('sortKey: "posted"', "sortDir: -1"):
            self.assertIn(expected, html)
        for field in ("q", "newOnly", "strongOnly", "tierFilter",
                      "company", "city", "team"):
            self.assertIn(field, body, f"默认状态判定应包含 {field}")


class TestPositionIsRestored(unittest.TestCase):
    """A reload must not throw the reader out of the posting they were reading.

    Reported as "it suddenly cuts away while I'm reading a JD". Root cause was
    found in the host application, not this page: its document preview has an
    auto-refresh toggle, and while it is on, any change to the file on disk
    reloads the preview. Nothing here can prevent that, so the reader's place is
    restored instead — the open posting, or failing that the scroll offset.
    """

    def _render(self):
        import tempfile

        from jobseeker.store import MergeStats

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.html")
            write_html(path, [job("1")], MergeStats(), {"apple": {"ok": True}},
                       lookback_days=14, long_open_days=180, resume_label="resume.docx")
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()

    def test_open_posting_is_tracked_and_restored(self):
        html = self._render()
        self.assertIn("openKey", html)
        body = _fn_body(html, "restoreState")
        self.assertIn("openKey", body)
        # Each row carries its identity so the open one can be found again.
        render = _fn_body(html, "render")
        self.assertIn("dataset.k", render)
        self.assertIn("scrollIntoView", render)

    def test_open_posting_counts_as_non_default_state(self):
        """Otherwise a reload of an open posting would not be persisted at all."""
        body = _fn_body(self._render(), "isDefaultState")
        self.assertIn("openKey", body)

    def test_scroll_offset_is_kept_out_of_the_url(self):
        """Writing the offset into the hash would rewrite the address on scroll."""
        html = self._render()
        self.assertIn("SCROLL_KEY", html)
        body = _fn_body(html, "saveScroll")
        self.assertIn("localStorage", body)
        self.assertNotIn("location.hash", body)
        self.assertNotIn("replaceState", body)

    def test_scroll_writes_are_throttled(self):
        html = self._render()
        body = _fn_body(html, "saveScroll")
        self.assertIn("setTimeout", body, "滚动时不应每个事件都写存储")

    def test_position_is_restored_only_once(self):
        """Restoring on every render would fight the user while they scroll."""
        html = self._render()
        render = _fn_body(html, "render")
        self.assertIn("restorePosition", render)
        self.assertIn("restorePosition = false", render)

    def test_reset_also_clears_position(self):
        body = _fn_body(self._render(), "resetAll")
        self.assertIn("openKey = null", body)
        self.assertIn("SCROLL_KEY", body)


class TestUnhelpfulHttpErrors(unittest.TestCase):
    """A bare JSON decode error hid a vendor outage.

    All six Workday tenants failed at once with
    ``Expecting value: line 1 column 1 (char 0)``. Workday was serving a 303 to
    its maintenance page; urllib followed it, so the body was HTML rather than
    JSON. Nothing in that message told the reader it was an outage, that the
    cause was outside the project, or that no jobs had been lost.
    """

    def _resp(self, body, status=200, url="https://nvidia.wd5.myworkdayjobs.com/wday/cxs/x"):
        from jobseeker.http import Response

        return Response(status, {"Content-Type": "text/html"}, body, url)

    def test_maintenance_page_is_named(self):
        body = b"<html><body>Workday maintenance page. Scheduled downtime.</body></html>"
        with self.assertRaises(ValueError) as ctx:
            self._resp(body).json()
        message = str(ctx.exception)
        self.assertIn("维护", message)
        self.assertIn("存量岗位已保留", message)

    def test_maintenance_url_alone_is_enough(self):
        with self.assertRaises(ValueError) as ctx:
            self._resp(b"<html></html>", url="https://community.workday.com/maintenance-page").json()
        self.assertIn("维护", str(ctx.exception))

    def test_plain_html_is_described_as_html(self):
        with self.assertRaises(ValueError) as ctx:
            self._resp(b"<html><body>Not found</body></html>").json()
        message = str(ctx.exception)
        self.assertIn("HTML", message)
        self.assertIn("HTTP 200", message)

    def test_empty_body_is_reported_as_empty(self):
        with self.assertRaises(ValueError) as ctx:
            self._resp(b"").json()
        self.assertIn("empty body", str(ctx.exception))

    def test_valid_json_still_parses(self):
        self.assertEqual(self._resp(b'{"total": 3}').json(), {"total": 3})

    def test_error_never_leaks_the_raw_decode_message(self):
        """The old message must not survive anywhere in the new path."""
        with self.assertRaises(ValueError) as ctx:
            self._resp(b"<html>maintenance</html>").json()
        self.assertNotIn("Expecting value", str(ctx.exception))


class TestScoreColumnSorting(unittest.TestCase):
    """点「简历分」「AI 分」表头必须真的按这两个分数排序。

    表头的 data-k 是 ``stage1`` / ``ai``，数据字段是 ``stage1_score`` /
    ``ai_score``。比较器早期直接读 ``a[sortKey]``，两列都取到 undefined，
    所有行相等 → 排序静默失效（页面看起来完全没反应）。这个测试跑真实
    JS：从生成的页面里取出排序函数，用 node 在样例数据上排序。
    """

    JOBS = [
        dict(title="no ai low", stage1_score=30, ai_score="", match=30, grade="D"),
        dict(title="ai 90", stage1_score=52, ai_score=90, match=79, grade="A"),
        dict(title="ai 20", stage1_score=62, ai_score=20, match=33, grade="C"),
        dict(title="no ai high", stage1_score=56, ai_score="", match=56, grade="B"),
    ]

    def _render(self):
        import tempfile

        from jobseeker.store import MergeStats

        jobs = []
        for i, spec in enumerate(self.JOBS, start=1):
            j = job(str(i), title=spec["title"])
            j.match_score = spec["match"]
            j.match_grade = spec["grade"]
            j.match_label = spec["grade"]
            j.match_stage1_score = spec["stage1_score"]
            j.match_ai_score = spec["ai_score"]
            jobs.append(j)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.html")
            write_html(path, jobs, MergeStats(), {"apple": {"ok": True}},
                       lookback_days=14, long_open_days=180, resume_label="resume.docx")
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()

    def _sorted_titles(self, html, key, direction):
        import json
        import shutil
        import subprocess
        import tempfile

        node = shutil.which("node")
        if not node:
            self.skipTest("需要 node 才能执行 JS 排序")

        start = html.index("const SORT_FIELDS")
        end = html.index("function render()")
        helpers = html[start:end]
        payload = json.loads(re.search(r"const JOBS = (\[.*?\]);", html, re.S).group(1))

        driver = (
            f"let sortKey={json.dumps(key)}, sortDir={direction};\n"
            + helpers
            + "\nconst JOBS = " + json.dumps(payload, ensure_ascii=False) + ";\n"
            + "process.stdout.write(JSON.stringify(JOBS.slice().sort(compareJobs)"
              ".map(j => j.title)));"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sort.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(driver)
            out = subprocess.run([node, path], capture_output=True, text=True,
                                 timeout=30, check=True)
        return json.loads(out.stdout)

    def test_stage1_score_sorts_descending(self):
        html = self._render()
        self.assertEqual(self._sorted_titles(html, "stage1", -1),
                         ["ai 20", "no ai high", "ai 90", "no ai low"])

    def test_stage1_score_sorts_ascending(self):
        html = self._render()
        self.assertEqual(self._sorted_titles(html, "stage1", 1),
                         ["no ai low", "ai 90", "no ai high", "ai 20"])

    def test_ai_score_sorts_and_keeps_unscored_last(self):
        html = self._render()
        self.assertEqual(self._sorted_titles(html, "ai", -1),
                         ["ai 90", "ai 20", "no ai high", "no ai low"])
        self.assertEqual(self._sorted_titles(html, "ai", 1),
                         ["ai 20", "ai 90", "no ai high", "no ai low"])

    def test_final_score_sort_still_works(self):
        html = self._render()
        self.assertEqual(self._sorted_titles(html, "match", -1),
                         ["ai 90", "no ai high", "ai 20", "no ai low"])
