import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest import TestCase, mock, skipUnless

from rvperf import linux
from rvperf.common import Problem, Process, digest, execute
from rvperf.config import PROFILES, Device
from rvperf.results import CASES

INFO = {"compiler": "gcc", "timeout": True, "mktemp": True, "isa": "rv64imafdcv",
        "free_kib": 1048576, "available_cores": 8, "rpc_headers": True}


class SelectCasesTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.profile = PROFILES["standard"]

    def test_bad_selection_rejected_before_transport(self):
        with mock.patch.object(linux, "call") as call:
            for cases in ([], (), "cpu", ["cpu", "cpu"], ["cpu;echo bad"], [123], [[]],
                          ["coremark"], ["coremark_test"], ["transport"]):
                with self.subTest(cases=cases), self.assertRaises(Problem):
                    linux.measure(Device("A"), INFO, self.profile, self.root, self.root, cases=cases)
            call.assert_not_called()

    def test_explicit_full_selection_matches_default(self):
        original = linux.assemble(INFO, self.profile, self.root)
        selected = linux.assemble(INFO, self.profile, self.root, cases=list(reversed(CASES)))
        self.assertEqual(original, selected)
        self.assertNotIn("# @cases", selected[0])
        self.assertNotRegex(selected[0], r"@[A-Z_]+@")

    def test_measure_sends_only_requested_tasks_and_records_exact_script(self):
        profile = replace(self.profile, samples=11)
        with mock.patch.object(linux, "benchmark_files") as files, mock.patch.object(
                linux, "call", return_value=Process(0, "ok", "")) as call:
            _, params = linux.measure(Device("B"), INFO, profile, self.root, self.root, cases=("system",))
            files.assert_not_called()
        script = call.call_args.args[1]
        self.assertEqual((self.root / "payload.sh").read_bytes(), script.encode())
        self.assertEqual(params["payload_sha256"], digest(script.encode()))
        self.assertEqual(params["samples"], 11)
        self.assertIn("for task in system;", script)
        self.assertIn("rounds=11", script)
        self.assertIn("85000", script)
        self.assertIn("timeout -k 3", script)
        self.assertNotIn("run stress", script)
        self.assertEqual(re.findall(r"^cat >(\S+)", script, re.MULTILINE), ["native.c"])

    def test_only_load_the_requested_benchmark(self):
        with mock.patch.object(linux, "benchmark_files", return_value={"src/lat_syscall.c": "/* test */"}) as files:
            script, params = linux.assemble(INFO, self.profile, self.root, cases=["lmbench"])
            files.assert_called_once_with(self.root, "lmbench")
        self.assertIsNotNone(params["lmbench_revision"])
        self.assertIsNone(params["coremark_revision"])
        self.assertEqual(re.findall(r"^cat >(\S+)", script, re.MULTILINE), ["lat_syscall.c"])
        self.assertNotIn("native.c", script)

    @skipUnless(shutil.which("sh"), "POSIX shell required to exercise stage dispatch")
    def test_shell_dispatch_and_error_frames(self):
        # Run the generated stage logic in isolation. No host probing, compilation or workloads.
        for cases, temp, rc in [
            (["system", "acpi", "clang_gcc"], 0, 0),
            (["stress"], 0, 0),
            (["cpu", "fdt", "gcc_clang"], 0, 1),
            (["memory", "system", "stress"], 86000, 0),
            (["clang_gcc", "lmbench", "stream", "coremark", "coremark_test"], 0, 77),
        ]:
            with self.subTest(cases=cases, temp=temp, rc=rc):
                script, _ = linux.assemble(INFO, PROFILES["quick"], self.root, cases=cases)
                settings = script[script.index("cc=gcc"):script.index("mkdir posix")]
                stages = script[script.index("start() { printf"):]
                fake = f"temperature() {{ echo {temp}; }}\ntimeout() {{ return {rc}; }}\n"
                fake += "PATH=/nonexistent\n" if rc == 77 else "gcc() { :; }\nclang() { :; }\n"
                result = execute(["sh", "-s"], data="set -u\n" + settings + fake + stages, cwd=self.root)
                self.assertEqual(result.code, 0, result.err)
                expected = "78" if temp else {0: "0", 1: "70", 77: "77"}[rc]
                self.assertCountEqual(re.findall(r"^RVP_END (\w+) (\d+)$", result.out, re.MULTILINE),
                                      [(case, expected) for case in cases])
                self.assertTrue(result.out.endswith("RVP:finished=1\n"))
