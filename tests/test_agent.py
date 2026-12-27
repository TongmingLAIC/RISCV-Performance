import csv
import io
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest import TestCase, mock

from rvperf import agent, cli
from rvperf.artifacts import PUBLIC_FILES, controller_lock, seal, verify
from rvperf.common import Problem, Process, dumps, file_digest, read_json, write
from rvperf.config import ISA, Device
from rvperf.publish import publish, separate
from rvperf.report import html_report, markdown_report
from rvperf.results import metrics
from tests.test_results import PARAMS, payload
from tests.test_zhiyuan import fixture, native

INFO = {
    "arch": "riscv64", "detected": "k3", "cores": 4, "memory_kib": 1048576, "free_kib": 512000,
    "compiler": "gcc", "compiler_version": "13.2.0", "kernel": "6.6.12",
}
PARAMETERS = PARAMS | {"workers": 4, "file_mib": 16, "payload_sha256": "1" * 64}
CONFIG = Device("SAMPLE-1", host="secret-user@private-board")
CATALOG = {
    "source": "catalog", "status": "NOT_RUN", "verified": False, "selected": 0, "recorded": 0,
    "instructions": [{"name": "add", "status": "NOT_RUN", "elfs": []}],
    "instruction_counts": {"NOT_RUN": 1}, "elf_counts": {}, "elfs": {}, "build_failed": 0,
}


def sample(integer=20, latency=10, result=0):
    text = payload({
        "rv64i": [(0, "INS add PASS")], "cpu": [(0, f"integer={integer}\nparallel=8\nfp64=18")] * 3,
        "memory": [(0, f"latency={latency}")] * 3, "abi": [(result, "")],
    })
    return Process(0, text, "private diagnostics"), deepcopy(PARAMETERS)


class BatchTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.site = self.path / "public"
        self.runs = self.path / "private"
        self.fw = fixture(self.path / "fw")
        self.fw.instruction_plan = mock.Mock(return_value=CATALOG)
        self.fw.evaluate = mock.Mock(return_value=CATALOG)
        self.out = redirect_stdout(io.StringIO())
        self.out.__enter__()
        self.addCleanup(self.out.__exit__, None, None, None)

    def batch(self, devices=None, **kwargs):
        return agent.run(framework=self.fw, devices=devices or [CONFIG], profile="standard",
                         runs=self.runs, sources=self.path, **kwargs)

    def measured(self, run_sample=None, **kwargs):
        def probe(device, logs):
            write(logs / "raw.txt", device.host + " 192.0.2.112 PRIVATE LOG")
            return deepcopy(INFO)

        with mock.patch("rvperf.linux.discover", side_effect=probe), mock.patch(
                "rvperf.linux.measure", return_value=run_sample or sample()):
            return self.batch(**kwargs)

    def test_independent_boards_despite_exception(self):
        first = Device("FIRST", host="private")
        second = Device("NEXT", transport="none", platform="k3")
        with mock.patch("rvperf.linux.discover", side_effect=RuntimeError("secret device path")):
            private, data = self.batch([first, second])
        self.assertEqual([d["status"] for d in data["devices"]], ["ERROR", "NOT_RUN"])
        self.assertEqual(agent.exit_code(data), 2)
        self.assertNotIn("secret device", dumps(data))
        self.assertIn("secret device", (private / "raw/FIRST/discovery-exception.txt").read_text())
        self.assertTrue(publish(private, self.site).is_file())

    def test_mode_gate_before_any_connection(self):
        blocked = Device("JTAG", "k3", host="private", isa=ISA("hardware"))
        with mock.patch("rvperf.linux.discover") as probe, self.assertRaises(Problem):
            self.batch([CONFIG, blocked])
        probe.assert_not_called()
        self.assertFalse(self.runs.exists())

    def test_stress_override_and_bounds(self):
        for seconds in (True, 0, -3, 86401):
            with self.assertRaises(Problem):
                self.batch(stress_seconds=seconds)
        with mock.patch("rvperf.linux.discover", return_value=INFO), mock.patch(
                "rvperf.linux.measure", return_value=sample()) as measure:
            self.batch(stress_seconds=900)
            self.assertEqual(measure.call_args.args[2].stress_seconds, 900)

    def test_cpu_affinity_and_architecture_groups_are_reported_and_checked(self):
        _, data = self.measured()
        board = data["devices"][0]
        board["info"].update(cpu_allowed="0-7", cpu_online="0-15", cpu_groups=[
            {"marchid": "0x101", "online": "0-7", "allowed": "0-7"},
            {"marchid": "0x102", "online": "8-15", "allowed": ""},
        ])
        for text in (html_report(data), markdown_report(data)):
            self.assertIn("会话允许 CPU", text)
            self.assertIn("marchid 0x102 · 本会话不可用", text)
        for attr, value in [("cpu_allowed", "8-15"), ("cpu_groups", []), ("cpu_online", "0-7")]:
            previous = board | {"info": board["info"] | {attr: value}}
            self.assertFalse(agent._comparable(board, previous, "standard", "standard"))

    def test_platform_mismatch_stops_load_and_jtag(self):
        d = Device("JTAG", "k3", host="private", isa=ISA("hardware"))
        for model in ("qemu", "k1", "dp1000"):
            with mock.patch("rvperf.linux.discover", return_value=INFO | {"detected": model}), mock.patch(
                    "rvperf.linux.measure") as measure:
                _, data = self.batch([d], allow_jtag=True)
                self.assertEqual(data["devices"][0]["status"], "ERROR")
                measure.assert_not_called()
        self.fw.evaluate.assert_not_called()
        with self.assertRaises(Problem):
            agent._platform(Device("B", "shared", transport="none", isa=ISA("hardware")), {}, self.fw)

    def test_broken_session_prevents_debug(self):
        board = Device("JTAG", "k3", host="private", isa=ISA("hardware"))
        for code in (0, 124, 255):
            partial = (Process(code, "RVP_BEGIN gc\n", ""), PARAMETERS)
            _, data = self.measured(partial, devices=[board], allow_jtag=True)
            self.assertEqual(agent.exit_code(data), 2)
        self.fw.evaluate.assert_not_called()

    def test_qemu_detected_even_through_ssh(self):
        with mock.patch("rvperf.linux.discover", return_value=INFO | {"detected": "qemu"}), mock.patch(
                "rvperf.linux.measure", return_value=sample()):
            _, data = self.batch()
        row = data["devices"][0]
        self.assertEqual((row["kind"], row["platform"]), ("qemu", "shared"))
        self.assertIn("模拟环境", html_report(data))
        self.assertIn("QEMU 模拟数据", markdown_report(data))

    def test_device_without_registered_model_only_gets_shared_group(self):
        self.assertEqual(agent._platform(CONFIG, {"detected": "generic"}, self.fw), "shared")
        for group in ("riscv-arch-all", "rv64-309"):
            with self.assertRaises(Problem):
                agent._platform(Device("A", isa=ISA(group=group)), {"detected": "generic"}, self.fw)

    def test_report_boundaries_consistent_and_private(self):
        private, doc = self.measured()
        self.assertFalse((private / "progress.json").exists())
        board = doc["devices"][0]
        self.assertEqual(board["status"], "PARTIAL")
        self.assertEqual(board["evidence_sha256"], file_digest(private / "raw/SAMPLE-1/SHA256SUMS"))
        self.assertEqual(agent.exit_code(doc), 0)
        self.assertEqual(agent.exit_code(doc, strict=True), 3)
        self.assertEqual(verify(private), 3)
        page = publish(private, self.site)
        self.assertEqual(verify(page.parent, public=True), 4)
        self.assertEqual({p.name for p in page.parent.iterdir()}, PUBLIC_FILES | {"SHA256SUMS"})
        self.assertEqual(read_json(page.parent / "report.json"), doc)
        csv_data = (page.parent / "metrics.csv").read_text(encoding="utf-8-sig")
        self.assertEqual(len(list(csv.DictReader(io.StringIO(csv_data)))), 4)
        self.assertEqual(publish(private, self.site), page)
        self.assertEqual(len(read_json(self.site / "catalog.json")), 1)
        for item in self.site.rglob("*"):
            if item.is_file():
                for forbidden in (b"secret-user", b"private-board", b"192.0.2.112", b"PRIVATE LOG", b"file:///"):
                    self.assertNotIn(forbidden, item.read_bytes())

    def test_failed_checks_return_one(self):
        _, data = self.measured(sample(result=1))
        self.assertEqual(data["devices"][0]["status"], "FAIL")
        self.assertEqual(agent.exit_code(data, strict=True), 1)

    def test_escape_untrusted_markup(self):
        _, doc = self.measured()
        doc["devices"][0]["errors"] = [{"stage": "ssh", "reason": "<script>alert('x')</script>"}]
        for text in [html_report(doc), markdown_report(doc)]:
            self.assertIn("&lt;script&gt;", text)
            self.assertNotIn("<script>alert(", text)

    def test_cross_device_comparison_omits_simulated_path(self):
        _, data = self.measured(devices=[CONFIG, Device("SAMPLE-2", host="private")])
        html = html_report(data)
        self.assertIn("批次概览", html)
        self.assertIn("同批次 Linux 设备指标", html)
        data["devices"][1]["kind"] = "qemu"
        self.assertNotIn("同批次 Linux 设备指标", html_report(data))

    def test_baseline_requires_compatible_conditions_and_inverts_costs(self):
        old, previous = self.measured()
        base = publish(old, self.site).parent
        new, report = self.measured(sample(25, 8), baseline=base)
        values = metrics(report["devices"][0])
        self.assertEqual((values["integer"]["change_pct"], values["integer"]["gain_pct"]), (25, 25))
        self.assertEqual((values["latency"]["change_pct"], values["latency"]["gain_pct"]), (-20, 20))
        self.assertIn("基线", publish(new, self.site).read_text(encoding="utf-8"))
        before = previous["devices"][0]
        for props in ({"kind": "qemu"}, {"platform": "k1"}, {"status": "ERROR"},
                      {"parameters": PARAMETERS | {"workers": 2}}, {"observations": {"filesystem": "btrfs"}},
                      {"info": INFO | {"compiler_version": "14"}}):
            self.assertFalse(agent._comparable(before, before | props, "standard", "standard"))
        self.assertFalse(agent._comparable(before, before, "standard", "quick"))
        write(base / "metrics.csv", "modified")
        with self.assertRaises(Problem):
            self.measured(baseline=base)

    def test_private_and_public_tamper_are_rejected(self):
        private, data = self.measured()
        public = publish(private, self.site).parent
        changed = deepcopy(data)
        changed["devices"][0]["status"] = "PASS"
        write(private / "report.json", dumps(changed))
        with self.assertRaises(Problem):
            publish(private, self.site)
        seal(private)
        with self.assertRaises(Problem):
            publish(private, self.site)
        write(public / "new.txt", "not an allowed public export")
        seal(public)
        with self.assertRaises(Problem):
            verify(public, public=True)
        self.assertEqual(read_json(public / "report.json"), data)

    def test_publish_guards_paths_and_lock(self):
        for root, folder in [(self.site, self.site), (self.site, self.site / "raw"), (self.site / "web", self.site)]:
            with self.assertRaises(Problem):
                separate(root, folder)
        write(self.site / "index.html", "not managed")
        with self.assertRaises(Problem):
            separate(self.site, self.runs)
        with controller_lock(self.runs), self.assertRaises(Problem), controller_lock(self.runs):
            self.fail("lock bypass")

    def test_native_evidence_end_to_end_cli(self):
        native(self.path / "evidence")
        config = self.path / "inventory.json"
        write(config, dumps({"devices": [{"id": "TEST", "transport": "none", "platform": "k3",
                                          "isa": {"mode": "evidence", "evidence": "evidence"}}]}))
        command = ["run", "-c", str(config), "--framework", str(self.path / "fw"), "--runs", str(self.runs),
                   "--site", str(self.site), "--strict"]
        self.assertEqual(cli.main(command), 0)
        folder = self.site / "runs" / read_json(self.site / "catalog.json")[0]["id"]
        self.assertEqual(cli.main(["verify", str(folder)]), 0)
        self.assertEqual(cli.main(["publish", str(self.runs / folder.name), "--site", str(self.site)]), 0)
        result = read_json(folder / "report.json")["devices"][0]
        self.assertEqual((result["kind"], result["isa"]["source"]), ("import", "evidence"))
        write(folder / "metrics.csv", "changed")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["verify", str(folder)]), 2)
            self.assertEqual(cli.main(command + ["--id", "conflict"]), 2)
