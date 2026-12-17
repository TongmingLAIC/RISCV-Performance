import json
from unittest import TestCase

from rvperf.ats_parse import parse_summary
from rvperf.common import Problem

HEADER = "suite,test,verdict,rc,iterations,expect_illegal,error_lines,elapsed_s,first_error\n"
PASS = 'vx,vadd.vi,PASS,0,1000,364,0,1.83,""\n'
INVENTORY = {"vx": ["vadd.vi"]}


class AtsSummaryTests(TestCase):
    def test_diagnostic_categories_do_not_expose_register_values(self):
        for error, category in (
            ("framework.h:377 Unexpected illegal instruction signal", "意外非法指令"),
            ("framework.h:932 vd preinst value 100fabc1234", "寄存器自检不符"),
            ("private other", "其他错误"),
        ):
            row = f'vx,vadd.vi,FAIL,0,1000,0,5,1.23,"[ERROR] {error}"\n'
            result = parse_summary(HEADER + row, INVENTORY)
            self.assertEqual(result["cases"][0]["diagnostic"], category)
            self.assertNotIn(error, str(result))

    def test_pass_keeps_expected_illegal_count_separate(self):
        data = parse_summary((HEADER + PASS).replace("\n", "\r\n"), INVENTORY, runtime=1000)
        self.assertEqual(data["status"], "PASS")
        self.assertEqual(data["counts"], {"PASS": 1})
        self.assertEqual(data["cases"], [{
            "suite": "vx", "name": "vadd.vi", "status": "PASS", "rc": 0, "iterations": 1000,
            "expected_illegal": 364, "errors": 0, "elapsed_s": 1.83,
        }])

    def test_all_failure_classes_counted_without_private_log_text(self):
        text = HEADER + (
            'zvbb,vandn.vv,FAIL,0,1000,990,30,2.50,"[ERROR] "private", message"\n'
            'vx,vadd.vv,CRASH,132,,,1,0.00,"private"\n'
            'vx,vadd.vx,NOFINISH,0,,,0,0.01,""\n'
        ) + PASS
        plan = {"vx": ["vadd.vi", "vadd.vv", "vadd.vx"], "zvbb": ["vandn.vv"]}
        data = parse_summary(text, plan)
        self.assertNotIn("private", json.dumps(data))
        self.assertEqual(data["status"], "FAIL")
        self.assertEqual(data["expected"], 4)
        self.assertEqual(data["counts"], {"PASS": 1, "CRASH": 1, "NOFINISH": 1, "FAIL": 1})
        self.assertEqual(data["suites"][0], {
            "id": "vx", "expected": 3, "counts": {"PASS": 1, "CRASH": 1, "NOFINISH": 1}, "status": "FAIL",
        })
        self.assertEqual([row["name"] for row in data["cases"]], plan["vx"] + plan["zvbb"])
        self.assertIsNone(data["cases"][1]["iterations"])

    def test_timeout_is_not_a_pass(self):
        row = 'vx,vadd.vi,TIMEOUT,124,,,0,300.00,""\n'
        data = parse_summary(HEADER + row, INVENTORY)
        self.assertEqual(data["status"], "ERROR")
        self.assertEqual(data["suites"][0]["counts"], {"TIMEOUT": 1})

    def test_coverage_uses_suite_and_case_name(self):
        for rows, counts in [("", {"NOT_RUN": 2}), (PASS, {"PASS": 1, "NOT_RUN": 1})]:
            with self.subTest(rows=rows):
                data = parse_summary(HEADER + rows, {"vx": ["vadd.vi"], "other": ["vadd.vi"]})
                self.assertEqual(data["counts"], counts)
                self.assertEqual(data["status"], "ERROR")
                self.assertEqual(data["suites"][1]["status"], "ERROR")
                self.assertEqual(data["cases"][1]["status"], "NOT_RUN")
                self.assertIsNone(data["cases"][1]["rc"])

    def test_untrusted_or_duplicate_observations(self):
        for text in ["", PASS, HEADER + PASS + PASS, HEADER + "vx,vadd.vi,PASS",
                     HEADER + PASS.replace("vx,", "private,"),
                     HEADER + PASS.replace("vadd.vi", "private"), HEADER + PASS.replace("PASS", "private")]:
            with self.subTest(text=text), self.assertRaises(Problem) as caught:
                parse_summary(text, INVENTORY)
            self.assertNotIn("private", str(caught.exception))

    def test_invalid_inventory(self):
        for plan in [{}, {"vx": []}, {"vx": ["vadd.vi", "vadd.vi"]}, {"vx": ["=formula"]}]:
            with self.subTest(plan=plan), self.assertRaises(Problem):
                parse_summary(HEADER, plan)

    def test_invalid_numbers_or_contradictory_status(self):
        for fields in ["PASS,1,1000,1,0,1.0", "PASS,0,1000,1,3,1.0", "FAIL,0,1000,1,0,1",
                       "PASS,0,,1,0,1", "PASS,0,0,0,0,1", "PASS,0,1000,,0,1",
                       "PASS,0,1000,1001,0,1", "TIMEOUT,0,,,0,5", "CRASH,124,,,0,5",
                       "NOFINISH,0,,,1,5", "CRASH,256,,,0,1", "FAIL,0,,,-1,1",
                       "PASS,0,1,0,0,-1", "PASS,0,1,0,0,inf", "PASS,0,1,0,0,NaN",
                       "PASS,0," + "9" * 5000 + ",0,0,1"]:
            with self.subTest(fields=fields[:60]), self.assertRaises(Problem):
                parse_summary(HEADER + f'vx,vadd.vi,{fields},""\n', INVENTORY)
        with self.assertRaises(Problem):
            parse_summary(HEADER + PASS, INVENTORY, runtime=1001)
