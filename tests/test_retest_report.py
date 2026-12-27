import csv
import io
from copy import deepcopy
from unittest import TestCase

from rvperf.report import csv_report, html_report, markdown_report
from rvperf.results import _result
from tests.test_agent import INFO, PARAMETERS


def _report():
    def memory(samples):
        return _result("memory", [(0, f"latency={n}") for n in samples],
                       {"samples": len(samples)}, [])

    board = {
        "id": "board", "kind": "linux", "platform": "k3", "group": "rv64i-I", "seconds": 3,
        "info": INFO, "parameters": PARAMETERS, "observations": {}, "isa": {},
        "status": "PARTIAL", "counts": {"PASS": 1, "SKIP": 1}, "errors": [], "notes": [],
        "tests": [memory([4, 6]), _result("lmbench", [(77, "")], PARAMETERS, [])],
        "evidence_sha256": "a" * 64,
        "retest": {
            "source_id": "20260101T010203Z-000001", "source_evidence_sha256": "b" * 64,
            "status": "PASS", "reason": "", "samples": 3, "cv_threshold": 18,
            "triggers": {"memory": "波动过大", "lmbench": "环境变更"},
            "tests": [memory([8, 8, 8]), _result("lmbench", [(0, "Simple syscall: 2 microseconds")], {}, [])],
            "parameters": {}, "observations": {"peak_temperature": 38},
        },
    }
    return {
        "id": "20260101T020304Z-000002", "started": "2026-01-01T02:03:04Z", "profile": "standard",
        "framework": {"revision": "123", "act4": "456"}, "version": "1.0.0", "devices": [board],
    }


def _rows(doc):
    return list(csv.DictReader(io.StringIO(csv_report(doc).lstrip("\ufeff"))))


class RetestReportTests(TestCase):
    def test_each_phase_keeps_its_own_series_and_statistics(self):
        doc = _report()
        original = deepcopy(doc)
        page, md = html_report(doc), markdown_report(doc)
        for text in (page, md):
            for field in ("补测对照", "平均值", "总体标准差", "波动过大", "环境变更", "首轮批次 20260101T010203Z-000001",
                          "补测峰值温度 38 °C", "4 / 6", "8 / 8 / 8", "b" * 64):
                self.assertIn(field, text)
        self.assertEqual(page.count('class="spark"'), 2)
        self.assertIn("变异系数 ≥ 18%", page)
        self.assertIn("| lmbench · lat_syscall | 跳过 | 通过 |", md)
        rows = _rows(doc)
        first, repeat = [r for r in rows if r["metric"] == "latency"]
        self.assertEqual((first["phase"], first["mean"], first["stddev"], first["count"]),
                         ("initial", "5.0", "1.0", "2"))
        self.assertEqual((repeat["phase"], repeat["mean"], repeat["stddev"], repeat["count"]),
                         ("retest", "8.0", "0.0", "3"))
        self.assertEqual(repeat["trigger"], "波动过大")
        self.assertEqual(repeat["source_id"], "20260101T010203Z-000001")
        lmbench = {r["phase"]: r for r in rows if r["case"] == "lmbench"}
        self.assertEqual(lmbench["initial"]["status"], "SKIP")
        self.assertEqual(lmbench["initial"]["median"], "")
        self.assertEqual(lmbench["retest"]["stddev"], "")
        self.assertEqual(doc, original)

    def test_archived_metrics_are_rendered_without_modifying_input(self):
        doc = _report()
        board = doc["devices"][0]
        del board["retest"]
        metric = board["tests"][0]["metrics"][0]
        for key in ("mean", "count", "stddev"):
            del metric[key]
        self.assertNotIn("补测对照", html_report(doc))
        self.assertIn("| 2 | 5 | 5 | 1 | 4 – 6 | 20% |", markdown_report(doc))
        self.assertEqual(_rows(doc)[0]["stddev"], "1.0")
        self.assertNotIn("stddev", metric)

    def test_aborted_retest_keeps_reason_without_fabricating_a_score(self):
        doc = _report()
        follow = doc["devices"][0]["retest"]
        follow.update(tests=[], status="ERROR", reason="<script>中断</script>", triggers={"memory": "=1|2"})
        for text in (html_report(doc), markdown_report(doc)):
            self.assertIn("&lt;script&gt;中断&lt;/script&gt;", text)
            self.assertNotIn("<script>中断", text)
        self.assertIn("=1&#124;2", markdown_report(doc))
        row = next(r for r in _rows(doc) if r["phase"] == "retest")
        self.assertEqual((row["trigger"], row["status"], row["samples"]), ("'=1|2", "NOT_RUN", ""))
        follow.update(triggers={}, status="NOT_RUN", reason="未执行额外负载")
        for text in (html_report(doc), markdown_report(doc)):
            self.assertIn("未执行额外负载", text)
        self.assertEqual(len(_rows(doc)), 1)
