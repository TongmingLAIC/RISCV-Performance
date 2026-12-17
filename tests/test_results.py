from unittest import TestCase

from rvperf.common import Problem, Process
from rvperf.results import CASES, _result, assess, metrics

PARAMS = {"samples": 3, "memory_mib": 8, "stress_seconds": 2, "stream_revision": "abc", "coremark": True}
STREAM = """Array size = 1048576 (elements), Offset = 0 (elements)
Copy: 120 0.4 0.1 0.4
Scale: 80 0.4 0.1 0.4
Add: 90 0.4 0.1 0.4
Triad: 110 0.4 0.1 0.4
Solution Validates: avg error less than 1e-13
"""
COREMARK = """2K performance run parameters for coremark.
Total time (secs): 11.54
Iterations/Sec   : 4500.25
Correct operation validated. See README.md for run and reporting rules.
"""


def payload(overrides):
    rows = ["RVP:fs=tmpfs", "RVP:temp=51000"]
    for case in CASES:
        for code, text in overrides.get(case, [(77, "")]):
            rows.extend([f"RVP_BEGIN {case}", text, f"RVP_END {case} {code}"])
    return "\n".join(rows + ["RVP:temp=55230", "RVP:finished=1\n"])


class ParserTests(TestCase):
    def test_stream_and_coremark(self):
        text = payload({"coremark": [(0, COREMARK)],
                        "coremark_test": [(0, COREMARK.replace("performance", "validation"))],
                        "stream": [(0, STREAM)] * 3})
        tests, obs = assess(Process(0, text, ""), PARAMS, [])
        values = metrics({"tests": tests})
        self.assertEqual(values["triad"]["median"], 110)
        self.assertEqual(values["copy"]["cv_pct"], 0)
        self.assertEqual(values["coremark"]["median"], 4500.25)
        self.assertIsNone(values["coremark"]["cv_pct"])
        self.assertEqual(obs["filesystem"], "tmpfs")
        self.assertEqual(obs["peak_temperature"], 55.23)
        self.assertEqual(len(tests), len(CASES))

    def test_stream_checks_positive_complete_data(self):
        for text in [STREAM.replace("Validates:", "No!"), STREAM + "Failed Validation", STREAM + STREAM,
                     STREAM.replace("1048576", "16"), STREAM.replace("120", "nan"),
                     STREAM.replace("Triad:", "XX:"), STREAM.replace("110", "0")]:
            with self.subTest(text=text):
                row = _result("stream", [(0, text)] * 3, PARAMS, [])
                self.assertIn(row["status"], ("FAIL", "ERROR"))
                self.assertFalse(row["metrics"])

    def test_coremark_rejects_invalid_and_wrong_mode(self):
        for text in [COREMARK.replace("11.54", "9.99"), COREMARK.replace("validated.", "invalid"),
                     COREMARK.replace("performance", "validation"), COREMARK + "Errors detected"]:
            row = _result("coremark", [(0, text)], PARAMS, [])
            self.assertIn(row["status"], ("FAIL", "ERROR"))
            self.assertFalse(row["metrics"])
        tests, _ = assess(Process(0, payload({"coremark": [(0, COREMARK)]}), ""), PARAMS, [])
        self.assertNotIn("coremark", metrics({"tests": tests}))

    def test_statistics(self):
        row = _result("memory", [(0, f"latency={n}") for n in [10, 30, 20]], PARAMS, [])
        m = row["metrics"][0]
        self.assertEqual((m["median"], m["min"], m["max"], m["cv_pct"]), (20, 10, 30, 40.82))
        self.assertEqual(m["direction"], "lower")
        for value in ["-1", "NaN", "1e900", "0", "13.0\nlatency=13.0"]:
            self.assertEqual(_result("memory", [(0, "latency=" + value)] * 3, PARAMS, [])["status"], "ERROR")

    def test_missing_frames_and_truncation(self):
        for partial in ["", "RVP_BEGIN cpu", "RVP:finished=1"]:
            result, _ = assess(Process(0, partial, ""), PARAMS, [])
            self.assertEqual(result[-1]["status"], "ERROR")
        with self.assertRaises(Problem):
            assess(Process(0, "RVP_BEGIN rv64i\nRVP_END cpu 0", ""), PARAMS, [])
        result, _ = assess(Process(124, "", ""), PARAMS, [])
        self.assertEqual(result[-1]["status"], "TIMEOUT")

    def test_fail_timeout_skip_and_missing_sample(self):
        for code, expected in [(1, "FAIL"), (70, "ERROR"), (77, "SKIP"), (78, "PARTIAL"), (124, "TIMEOUT")]:
            row = _result("memory", [(code, "latency=323")], PARAMS, [])
            self.assertEqual(row["status"], expected)
            self.assertFalse(row["metrics"])
        self.assertEqual(_result("memory", [(0, "latency=1")], PARAMS, [])["status"], "ERROR")

    def test_instruction_coverage_needs_exact_set(self):
        for msg, state in [("INS add PASS", "PASS"), ("INS add FAIL", "FAIL"), ("INS sub PASS", "ERROR"),
                           ("", "ERROR"), ("INS add PASS\nINS add PASS", "ERROR")]:
            self.assertEqual(_result("rv64i", [(0, msg)], PARAMS, ["add"])["status"], state)

    def test_short_stress_fails(self):
        text = "stress_elapsed=1.2\nstress_blocks=4"
        self.assertEqual(_result("stress", [(0, text)], PARAMS, [])["status"], "ERROR")

    def test_lmbench_and_pmu(self):
        lm = _result("lmbench", [(0, "Simple syscall: 0.0083 microseconds")], PARAMS, [])
        self.assertAlmostEqual(lm["metrics"][0]["median"], 0.0083)
        self.assertIn("s.lat_syscall.c 1.11", lm["method"])
        self.assertEqual(_result("pmu", [(77, "")], PARAMS, [])["status"], "SKIP")
        self.assertIn("权限", _result("pmu", [(77, "pmu_skip=permission")], PARAMS, [])["reason"])
        self.assertEqual(_result("pmu", [(0, "ipc=1.4")], PARAMS, [])["metrics"][0]["median"], 1.4)

    def test_thermal_skip_does_not_hide_failures(self):
        for codes, state in [([78], "PARTIAL"), ([1, 78], "FAIL"), ([124, 78], "TIMEOUT")]:
            row = _result("cpu", [(rc, "") for rc in codes], PARAMS, [])
            self.assertEqual(row["status"], state)
            self.assertFalse(row["metrics"])
        msg = payload({"stress": [(78, "stress_peak_mc=86520")]})
        tests, obs = assess(Process(0, msg, ""), PARAMS, [])
        self.assertEqual(obs["peak_temperature"], 86.52)
        self.assertEqual(next(t for t in tests if t["id"] == "stress")["status"], "PARTIAL")
