import csv
import io
import tempfile
from pathlib import Path
from unittest import TestCase

from rvperf.artifacts import seal, verify
from rvperf.ats_parse import HEADER, parse_summary
from rvperf.common import dumps, read_json, write
from rvperf.publish import publish
from rvperf.report import csv_report, html_report, markdown_report


def report():
    summary = HEADER + "\n" + (
        'vx,vadd.vv,PASS,0,1000,320,0,1.08,""\n'
        'zvbb,vandn.vv,FAIL,0,1000,890,25,1.53,"private detail"\n'
        'zvbb,vandn.vx,CRASH,132,,,0,0.03,""\n'
        'zvbb,vbrev.v,NOFINISH,0,,,0,0.24,""\n'
        'zvbb,vclz.v,TIMEOUT,124,,,0,300,""\n'
    )
    result = parse_summary(summary, {"vx": ["vadd.vv"],
                                     "zvbb": ["vandn.vv", "vandn.vx", "vbrev.v", "vclz.v", "vctz.v"]})
    result.update(runtime=1000, seed=1, timeout=300, revision="b" * 40, runner_sha256="d" * 64)
    return {
        "schema": "rvperf.v1", "version": "1.0.0", "id": "20261215T120000Z-ab34ff", "profile": "ats",
        "started": "2026-12-15T12:00:00Z", "finished": "2026-12-15T12:05:07Z",
        "framework": {"revision": "a" * 40, "cli_sha256": "e" * 64, "act4": ""},
        "devices": [{
            "id": "K1-01", "kind": "linux", "platform": "k1", "status": result["status"], "seconds": 307,
            "info": {"arch": "riscv64", "isa": "rv64imafdcv", "cores": 8, "kernel": "6.6.63"},
            "parameters": {}, "observations": {}, "tests": [], "counts": {}, "isa": {}, "notes": [],
            "errors": [], "ats": result, "evidence_sha256": "c" * 64,
        }],
    }


class AtsReportTests(TestCase):
    def test_case_counts_include_missing_and_abnormal_results(self):
        data = report()
        html, markdown = html_report(data), markdown_report(data)
        for text in (html, markdown):
            self.assertIn("16.67%", text)
            self.assertIn("Damo RV ATS", text)
            self.assertNotIn("private detail", text)
            self.assertNotIn("ACT4 指令通过", text)
            for case in data["devices"][0]["ats"]["cases"]:
                self.assertIn(case["name"], text)
                self.assertIn(case["status"], text)
            for char in "cde":
                self.assertIn(char * 64, text)
        self.assertIn("| zvbb | 向量位操作 | ERROR | 0 / 5 | 1 | 3 | 1 |", markdown)
        self.assertIn('class="ats-cases"', html)
        self.assertIn('<option value="NOFINISH">', html)
        self.assertIn('<option value="CRASH">', html)
        rows = list(csv.DictReader(io.StringIO(csv_report(data).lstrip("\ufeff"))))
        self.assertEqual([r["status"] for r in rows], ["PASS", "FAIL", "CRASH", "NOFINISH", "TIMEOUT", "NOT_RUN"])
        self.assertEqual((rows[0]["expected_illegal"], rows[0]["errors"]), ("320", "0"))
        self.assertEqual(rows[-1]["rc"], "")

    def test_preflight_error_does_not_require_case_data(self):
        data = report()
        board = data["devices"][0]
        del board["ats"]
        board["info"] = {}
        board["errors"] = [{"stage": "probe", "reason": "不可用 <sample>"}]
        for text in (html_report(data), markdown_report(data)):
            self.assertIn("不可用 &lt;sample&gt;", text)
            self.assertNotIn("0.00%", text)
            self.assertNotIn("vadd.vv", text)
        self.assertEqual(len(csv_report(data).splitlines()), 1)

    def test_published_history_and_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = report()
            archive = Path(tmp) / "private" / data["id"]
            site = Path(tmp) / "public"
            write(archive / "report.json", dumps(data))
            write(archive / "raw" / "summary.csv", "private detail")
            seal(archive)
            page = publish(archive, site)
            self.assertEqual(verify(page.parent, public=True), 4)
            self.assertEqual(read_json(page.parent / "report.json"), data)
            history = (site / "index.html").read_text(encoding="utf-8")
            self.assertIn("智远 ATS 向量测试", history)
            self.assertIn(f'runs/{data["id"]}/index.html', history)
            self.assertNotIn("private detail", page.read_text(encoding="utf-8"))
