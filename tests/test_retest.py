import io
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase, mock
from zipfile import ZipFile

from rvperf import agent, cli, linux, retest
from rvperf.artifacts import verify
from rvperf.common import Problem, Process, file_digest, read_json, write
from rvperf.config import ISA, Device
from rvperf.results import assess, metrics, sample_stats
from tests.test_agent import CATALOG, CONFIG, INFO
from tests.test_results import PARAMS, payload
from tests.test_zhiyuan import fixture


def initial(**cases):
    cases.setdefault("rv64i", [(0, "INS add PASS")])
    return Process(0, payload(cases), "private diagnostics")


def subset(**cases):
    lines = ["RVP:fs=tmpfs"]
    for key, items in cases.items():
        for rc, body in items:
            lines.extend([f"RVP_BEGIN {key}", body, f"RVP_END {key} {rc}"])
    return Process(0, "\n".join(lines + ["RVP:finished=1"]), "private retest output")


class RetestTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runs = self.root / "private"
        self.site = self.root / "site"
        self.fw = fixture(self.root / "fw")
        self.fw.instruction_plan = mock.Mock(return_value=CATALOG)
        self.fw.evaluate = mock.Mock(return_value=CATALOG)
        self.info = INFO | {"timeout": True, "mktemp": True, "isa": "rv64imafdcv"}
        for context in (redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
        self.probe = self.start_patch("rvperf.linux.discover", return_value=self.info)
        self.call = self.start_patch("rvperf.linux.call")

    def start_patch(self, attr, **kwargs):
        patcher = mock.patch(attr, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def batch(self, *measurements, devices=None, **kwargs):
        self.call.side_effect = measurements
        return agent.run(framework=self.fw, devices=devices or [CONFIG], profile="standard",
                         runs=self.runs, sources=self.root, **kwargs)

    def test_statistics_and_scope(self):
        self.assertEqual(sample_stats([1, 3]), {"mean": 2, "median": 2, "min": 1, "max": 3, "stddev": 1,
                                               "cv_pct": 50, "count": 2})
        self.assertIsNone(sample_stats([1])["stddev"])
        for values in ([], [0], [True], [-1], [float("nan")], [float("inf")]):
            with self.assertRaises(Problem):
                sample_stats(values)
        with self.assertRaises(Problem):
            assess(subset(gc=[(0, "")]), PARAMS, [], cases=["abi"])
        tests, _ = assess(subset(), PARAMS, [], cases=["abi"])
        self.assertEqual([t["status"] for t in tests], ["NOT_RUN", "ERROR"])

    def test_auto_select_keeps_original_and_independent_logs(self):
        first = initial(memory=[(0, "latency=10"), (0, "latency=30")], abi=[(1, "")])
        extra = subset(memory=[(0, "latency=15")] * 4, abi=[(0, "")])
        archive, data = self.batch(first, extra, samples=2, policy=retest.Policy(4, 50))
        board = data["devices"][0]
        retry = board["retest"]
        self.assertEqual(set(retry["triggers"]), {"memory", "abi"})
        self.assertEqual(metrics(board)["latency"]["samples"], [10, 30])
        self.assertEqual(metrics(retry)["latency"]["samples"], [15] * 4)
        self.assertEqual((retry["status"], board["status"], agent.exit_code(data)), ("PASS", "FAIL", 1))
        self.assertEqual(self.call.call_count, 2)
        self.assertIn("rounds=4", self.call.call_args.args[1])
        self.assertNotIn("run stress ", self.call.call_args.args[1])
        raw = archive / "raw" / CONFIG.id
        self.assertEqual((raw / "measure.out").read_text(encoding="utf-8"), first.out)
        self.assertEqual((raw / "retest/measure.out").read_text(encoding="utf-8"), extra.out)
        verify(archive)
        verify(raw)

    def test_retest_timeout_escalates_and_high_cv_never_loops(self):
        first = initial(memory=[(0, f"latency={v}") for v in (10, 20, 30)])
        _, data = self.batch(first, subset(memory=[(124, "")]), policy=retest.Policy())
        self.assertEqual(agent.exit_code(data), 2)
        _, data = self.batch(first, subset(memory=[(0, "latency=10"), (0, "latency=40")]),
                             policy=retest.Policy(2))
        self.assertIn("波动", data["devices"][0]["retest"]["reason"])
        self.assertEqual(self.call.call_count, 4)

    def test_advice_follows_configured_threshold(self):
        first = initial(memory=[(0, f"latency={v}") for v in (10, 20, 30)])
        _, data = self.batch(first, policy=retest.Policy(cv_threshold=50))
        board = data["devices"][0]
        self.assertEqual(board["retest"]["status"], "NOT_RUN")
        self.assertFalse(any("变异系数" in note for note in board["notes"]))
        self.call.assert_called_once()

    def test_no_retry_after_heat_or_connection_loss_or_no_trigger(self):
        for first, word in [
            (initial(abi=[(1, "")], cpu=[(78, "")]), "温度"),
            (Process(255, "", "private"), "会话"),
            (initial(memory=[(0, "latency=5")] * 3), "没有"),
        ]:
            with self.subTest(word=word):
                self.call.reset_mock()
                _, data = self.batch(first, policy=retest.Policy())
                retry = data["devices"][0]["retest"]
                self.assertEqual(retry["status"], "NOT_RUN")
                self.assertIn(word, retry["reason"])
                self.assertEqual(self.call.call_count, 1)

    def test_coremark_pair_and_incomplete_follow_up(self):
        first = initial(coremark_test=[(70, "")], coremark=[(70, "")])
        _, data = self.batch(first, subset(coremark=[(77, "")]), policy=retest.Policy())
        retry = data["devices"][0]["retest"]
        self.assertEqual(set(retry["triggers"]), {"coremark", "coremark_test"})
        self.assertEqual(retry["status"], "ERROR")

    def test_bad_options_before_connections(self):
        for value in (0, True, -1, 31, 2.75):
            with self.assertRaises(Problem):
                self.batch(samples=value)
            with self.assertRaises(Problem):
                retest.Policy(samples=value)
        for value in (0, False, 101, float("nan"), float("inf")):
            with self.assertRaises(Problem):
                retest.Policy(cv_threshold=value)
        for dev in (Device("P", transport="none"), Device("H", isa=ISA("hardware"))):
            with self.assertRaises(Problem):
                self.batch(devices=[dev], allow_jtag=True, policy=retest.Policy())
        self.probe.assert_not_called()

    def test_previous_archive_only_runs_selected_cases_and_rechecks_skips(self):
        old, _ = self.batch(initial(abi=[(124, "")]))
        original_sha = file_digest(old / "SHA256SUMS")
        self.info["rpc_headers"] = True
        original_measure = linux.measure

        def measure(*args, cases):
            self.assertIn("abi", cases)
            self.assertIn("lmbench", cases)
            self.assertNotIn("rv64i", cases)
            self.call.side_effect = [subset(**{k: [(77, "")] for k in cases} |
                                            {"abi": [(0, "")],
                                             "lmbench": [(0, "Simple syscall: 1.2 microseconds")]})]
            return original_measure(*args, cases=cases)

        with mock.patch("rvperf.linux.measure", side_effect=measure) as measured:
            new, data = self.batch(retest_from=old)
        measured.assert_called_once()
        board = data["devices"][0]
        self.assertEqual(board["retest"]["source_id"], old.name)
        self.assertEqual(metrics(board["retest"])["lmbench"]["median"], 1.2)
        self.assertNotIn("lmbench", metrics(board))
        self.assertNotEqual(new, old)
        self.assertEqual(file_digest(old / "SHA256SUMS"), original_sha)
        verify(old)
        verify(new)
        self.assertFalse(agent._comparable(board, board, "standard", "standard"))

    def test_history_rejects_different_device_and_tampering(self):
        old, _ = self.batch(initial(abi=[(1, "")]))
        self.probe.reset_mock()
        self.call.reset_mock()
        with self.assertRaises(Problem):
            self.batch(devices=[Device("OTHER")], retest_from=old)
        self.probe.assert_not_called()
        self.info["kernel"] = "9.0"
        _, data = self.batch(retest_from=old)
        self.assertEqual(agent.exit_code(data), 2)
        self.call.assert_not_called()
        write(old / "raw" / CONFIG.id / "measure.out", "changed")
        with self.assertRaises(Problem):
            self.batch(retest_from=old)
        self.call.assert_not_called()

    def test_retest_rejects_affinity_change_before_workload(self):
        self.info.update(cpu_online="0-7", cpu_allowed="0-3")
        old, _ = self.batch(initial(abi=[(1, "")]))
        self.call.reset_mock()
        self.info["cpu_allowed"] = "4-7"
        _, data = self.batch(retest_from=old)
        self.assertEqual(agent.exit_code(data), 2)
        self.assertIn("CPU", data["devices"][0]["errors"][0]["reason"])
        self.call.assert_not_called()

    def test_historical_retest_can_recover_from_thermal_and_low_memory_skips(self):
        self.info["free_kib"] = 2048
        old, _ = self.batch(initial(abi=[(78, "")]))
        self.info["free_kib"] = 512000
        original_measure = linux.measure

        def measure(*args, cases):
            self.assertTrue({"memory", "file", "abi"} <= set(cases))
            self.assertEqual((args[2].memory_mib, args[2].file_mib), (32, 16))
            self.call.side_effect = [subset(**{k: [(77, "")] for k in cases} |
                                            {"memory": [(0, "latency=12")] * 5, "abi": [(0, "")]})]
            return original_measure(*args, cases=cases)

        with mock.patch("rvperf.linux.measure", side_effect=measure):
            _, data = self.batch(retest_from=old)
        board = data["devices"][0]
        self.assertEqual(board["parameters"]["memory_mib"], 0)
        self.assertEqual(board["retest"]["parameters"]["memory_mib"], 32)
        self.assertEqual(metrics(board["retest"])["latency"]["count"], 5)

    def test_not_overwriting_bundle_or_running_workload_on_conflict(self):
        output = self.root / "existing.zip"
        write(output, b"previous")
        self.assertEqual(cli.main(["run", "--ssh", CONFIG.host, "--bundle", str(output)]), 2)
        self.assertEqual(output.read_bytes(), b"previous")
        self.probe.assert_not_called()

    def test_run_and_bundle_cli(self):
        output = self.root / "report.zip"
        args = ["run", "--ssh", CONFIG.host, "--runs", str(self.runs), "--site", str(self.site),
                "--sources", str(self.root), "--bundle", str(output)]
        self.call.side_effect = [initial(memory=[(0, "latency=10"), (0, "latency=20")]),
                                 subset(memory=[(0, "latency=12")] * 3)]
        with mock.patch("rvperf.cli.Framework", return_value=self.fw):
            self.assertEqual(cli.main(args + ["--retest-samples", "2"]), 2)
            self.assertEqual(cli.main(args + ["--auto-retest", "--samples", "2", "--retest-samples", "3"]), 0)
        directory = self.site / "runs" / read_json(self.site / "catalog.json")[0]["id"]
        self.assertEqual(verify(directory, public=True), 4)
        other = self.root / "again.zip"
        self.assertEqual(cli.main(["bundle", str(directory), "-o", str(other)]), 0)
        self.assertEqual(file_digest(output), file_digest(other))
        with ZipFile(output) as z:
            self.assertIn(b'"retest"', z.read("report.json"))
            for name in z.namelist():
                self.assertNotIn(CONFIG.host.encode(), z.read(name))
                self.assertNotIn(b"private retest output", z.read(name))
