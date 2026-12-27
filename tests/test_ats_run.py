"""Exercise the Zhiyuan ATS evidence boundary and offline CLI publication."""

import io
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase, mock

from rvperf import ats, cli
from rvperf.artifacts import seal, verify
from rvperf.ats_parse import HEADER
from rvperf.common import Problem, Process, read_json, write
from rvperf.config import Device

PLAN = {"vx": ["vadd.vi"]}
PARAMS = {"runtime": 5, "seed": 19, "timeout": 8}
PRIVATE = "private-sentinel"
INFO = {"arch": "riscv64", "detected": "k1", "isa": "rv64imafdcv"}


def evidence(folder, verdict):
    # Fixture expectations are explicit, independent of the summary parser.
    # In particular, native TOTAL excludes NOFINISH and CRASH.
    status, code, counts, detail = {
        "PASS": ("PASS", 0, "1\t0\t0\t1", "0,5,3,0"),
        "FAIL": ("FAIL", 10, "0\t1\t0\t1", "0,5,2,1"),
        "TIMEOUT": ("TIMEOUT", 20, "0\t0\t1\t1", "124,,,0"),
        "CRASH": ("FAIL", 10, "0\t0\t0\t0", "132,,,0"),
        "NOFINISH": ("FAIL", 10, "0\t0\t0\t0", "0,,,0"),
        "NO_RESULT": ("NO_RESULT", 21, "0\t0\t0\t0", None),
    }[verdict]
    error = f"[ERROR] {PRIVATE} Unexpected illegal instruction signal" if verdict == "FAIL" else ""
    row = f'vx,vadd.vi,{verdict},{detail},0.17,"{error}"\n' if detail else ""
    write(folder / "board/summary.csv", HEADER + "\n" + row)
    write(folder / "board/environment.txt", f"runtime=5\nseed=19\ntimeout=8\nos={PRIVATE}\n")
    write(folder / "manifest.txt",
          "runner=board\nsuites=vx\nboard_runtime=5\nboard_seed=19\nboard_timeout_sec=8\n")
    write(folder / "suite-results.tsv",
          "SUITE\tACTION\tRUNNER\tTOOLCHAIN\tCONFIG\tTARGET_PLATFORM\tSTATUS\tEXIT_CODE\tLOG\n"
          f"vx\tbuild\tmake\tgcc\t-\tboard\tPASS\t0\t{PRIVATE}/vx.log\n"
          f"vx\trun\tboard\tgcc\t-\t{PRIVATE}\t{status}\t{code}\t{PRIVATE}/board.log\n")
    write(folder / "summary.log",
          "SUITE\tSTATUS\tEXIT_CODE\tPASSED\tFAILED\tTIMEOUT\tTOTAL\n"
          f"vx\t{status}\t{code}\t{counts}\n\nTOTAL suites=1\n")
    seal(folder)
    return code


class AtsEvidenceTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_native_verdicts_and_missing_board_rows(self):
        for verdict, status in [
            ("PASS", "PASS"), ("FAIL", "FAIL"), ("CRASH", "FAIL"), ("NOFINISH", "FAIL"),
            ("NO_RESULT", "ERROR"), ("TIMEOUT", "ERROR"),
        ]:
            with self.subTest(verdict=verdict):
                code = evidence(self.folder, verdict)
                result = ats._results(self.folder, PLAN, PARAMS, code)
                self.assertEqual(result["cli_exit_code"], code)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["counts"], {"NOT_RUN" if code == 21 else verdict: 1})
                self.assertEqual(result["unexpected_sigill_cases"], int(verdict == "FAIL"))

    def test_wrong_exit_code_or_missing_or_changed_hash(self):
        evidence(self.folder, "PASS")
        with self.assertRaises(Problem):
            ats._results(self.folder, PLAN, PARAMS, 10)
        # The measurement is still semantically valid, only the digest is stale.
        csv = self.folder / "board/summary.csv"
        write(csv, csv.read_text(encoding="utf-8").replace("0.17", "1.25"))
        with self.assertRaises(Problem):
            ats._results(self.folder, PLAN, PARAMS, 0)
        evidence(self.folder, "PASS")
        (self.folder / "SHA256SUMS").unlink()
        with self.assertRaises(Problem):
            ats._results(self.folder, PLAN, PARAMS, 0)

    def test_inconsistent_but_sealed_results(self):
        for file, original, replacement in [
            ("suite-results.tsv", "run\tboard", "run\tqemu"),
            ("suite-results.tsv", "build\tmake", "run\tboard"),
            ("suite-results.tsv", "PASS\t0", "FAIL\t10"),
            ("summary.log", "PASSED", "WRONG"),
            ("summary.log", "1\t0\t0\t1", "0\t1\t0\t1"),
            ("manifest.txt", "runner=board", "runner=qemu"),
            ("manifest.txt", "suites=vx", "suites=zvbc"),
            ("board/environment.txt", "seed=19", "seed=11"),
            ("board/environment.txt", "runtime=5", "runtime=1"),
            ("board/environment.txt", "timeout=8", "timeout=9"),
        ]:
            with self.subTest(file=file, original=original):
                evidence(self.folder, "PASS")
                path = self.folder / file
                write(path, path.read_text(encoding="utf-8").replace(original, replacement))
                seal(self.folder)
                with self.assertRaises(Problem):
                    ats._results(self.folder, PLAN, PARAMS, 0)


class AtsCliTests(TestCase):
    def exercise(self, verdict, info, exit_code, *, platform=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, site, runs = root / "sources", root / "site", root / "runs"
            for path in (ats.RUNNER, ats.CLI):
                write(src / path, b"fake tool, never executed")

            def run_cli(device, isa, expected, folder, hashes, logs, params, toolchain):
                self.assertEqual(expected, PLAN)
                self.assertEqual({k: params[k] for k in PARAMS}, PARAMS)
                return evidence(logs / "evidence", verdict)

            args = ["ats", "--ssh", PRIVATE, "--id", "TEST-01", "--suite", "vx",
                    "--runtime", "5", "--seed", "19", "--timeout", "8",
                    "--site", str(site), "--runs", str(runs), "--sources", str(src),
                    "--cache", str(root / "cache"), "--toolchain", str(root / "compiler")]
            if platform:
                args += ["--platform", platform]
            built = (root / "build", {"compiler": "gcc", "recipe": PRIVATE}, {"vx/vadd.vi.elf": "a" * 64})
            inventory = (src, {**PLAN, "zvbc": ["vclmul.vv"]})
            with (
                mock.patch.object(ats.ats_sources, "inventory", return_value=inventory),
                mock.patch.object(ats.linux, "discover", return_value=info),
                mock.patch.object(ats.ats_build, "build", return_value=built) as build,
                mock.patch.object(ats, "_run_cli", side_effect=run_cli) as run,
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(cli.main(args), exit_code)
            if verdict:
                build.assert_called_once()
                run.assert_called_once()
            else:
                build.assert_not_called()
                run.assert_not_called()

            [batch] = read_json(site / "catalog.json")
            archive = runs / batch["id"]
            published = site / "runs" / batch["id"]
            self.assertGreater(verify(archive), 0)
            self.assertEqual(verify(published, public=True), 4)
            report = read_json(published / "report.json")
            self.assertEqual(report, read_json(archive / "report.json"))
            for path in site.rglob("*"):
                if path.is_file():
                    self.assertNotIn(PRIVATE.encode(), path.read_bytes(), path.name)
            return report["devices"][0]

    def test_k3_uses_zhiyuan_linux_runner_and_preserves_platform(self):
        board = self.exercise("PASS", INFO | {"detected": "k3"}, 0, platform="k3")
        self.assertEqual(board["platform"], "k3")
        self.assertEqual(board["status"], "PASS")
        self.assertEqual(board["ats"]["runner"], ats.RUNNER)
        self.assertIn("K3", " ".join(board["notes"]))
        self.assertIn("JTAG", " ".join(board["notes"]))

    def test_platform_mismatch_prevents_workload(self):
        for declared, detected in [("k1", "k3"), ("k3", "k1"), ("k3", "generic")]:
            board = self.exercise(None, INFO | {"detected": detected}, 2, platform=declared)
            self.assertEqual(board["status"], "ERROR")
            self.assertEqual(board["ats"]["counts"], {"NOT_RUN": 1})

    def test_k3_workspace_rechecks_identity_before_deployment(self):
        device = Device("K3-01", platform="k3", host=PRIVATE)
        with mock.patch.object(ats.linux, "call", return_value=Process(40, "", "")) as call:
            with self.assertRaisesRegex(Problem, "K3"):
                ats._workspace(device, {}, 2000)
            script = call.call_args.args[1]
            self.assertIn("^spacemit,k3", script)
            self.assertNotIn("spacemit,k1", script)
            self.assertLess(script.index("^spacemit,k3"), script.index("mktemp"))
            with self.assertRaises(Problem):
                ats._workspace(Device("OTHER", platform="auto"), {}, 0)
            call.assert_called_once()

    def test_publish_success_failure_and_incomplete_results(self):
        for verdict, status, code in [("PASS", "PASS", 0), ("FAIL", "FAIL", 1), ("NO_RESULT", "ERROR", 2)]:
            with self.subTest(verdict=verdict):
                board = self.exercise(verdict, INFO, code)
                self.assertEqual(board["status"], status)
                self.assertEqual(board["ats"]["counts"], {"NOT_RUN" if code == 2 else verdict: 1})
                self.assertEqual(board["errors"], [])

    def test_preflight_failure_skips_build_and_publishes_no_pass(self):
        for info in [{**INFO, "detected": "qemu"}, {**INFO, "isa": "rv64imafdc"}]:
            with self.subTest(info=info):
                board = self.exercise(None, info, 2)
                self.assertEqual(board["status"], "ERROR")
                self.assertTrue(board["errors"])
                self.assertEqual(board["ats"]["counts"], {"NOT_RUN": 1})
