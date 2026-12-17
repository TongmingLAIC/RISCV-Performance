import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless

from rvperf.artifacts import seal
from rvperf.common import Problem, Process, write
from rvperf.config import ISA
from rvperf.sources import ZH
from rvperf.zhiyuan import ELF_FILE, INSTR_FILE, Framework, _summary, read_tables

ADD = "rv64i/I/I-add-00.elf"
SUB = "rv64i/I/I-sub-00.elf"
GOOD = 'rv64i/I/I-add-00.log   RVCP-SUMMARY: TEST PASSED - Test File "I-add-00.elf"\n'
OTHER = 'rv64i/I/I-sub-00.log   RVCP-SUMMARY: TEST PASSED - Test File "I-sub-00.S"\n'
SHA = "b" * 64


def tables(where: Path, add="PASS", sub="NOT_RUN", summary=GOOD):
    write(where / INSTR_FILE, f"# plan\nadd\t{add}\t*\nsub\t{sub}\t*\nextra\tN/A\tunsupported\n")
    write(where / ELF_FILE, f"# cases\n1\tI\t{ADD}\tadd\t{add}\n2\tI\t{SUB}\tsub\t{sub}\n")
    if summary is not None:
        write(where / "summary.log", summary)


def native(where: Path, mode="hardware", selected=(ADD, SUB), *, signed=True):
    if mode == "hardware":
        tables(where, sub="PASS" if SUB in selected else "NOT_RUN", summary=GOOD + (OTHER if SUB in selected else ""))
    else:
        tables(where, add="NOT_RUN", summary=None)
    root = where / "selection"
    write(root / "request.txt", f"platform=k3\ngroup=rv64i-I\nmode={mode}\nselected_elf_count={len(selected)}\n")
    write(root / "runner-exit-code.txt", "0\n")
    write(root / "elf-manifest.tsv", f"build\t{SHA}\t{ADD}\nbuild\t{SHA}\t{SUB}\n")
    write(root / "selected-elfs.tsv", "SHA256\tELF\n" + "".join(f"{SHA}\t{p}\n" for p in selected))
    write(where / "raw.txt", "private, not needed for result parsing")
    if signed:
        seal(where)


def fixture(root):
    write(root / "tools/isa-test", "#!/bin/sh\nexit 1\n")
    write(root / "tools/isa-test.d/platforms.tsv", "k3\tK3\tK3\ttools/k3\tlocal/k3.env\n")
    write(root / "tools/isa-test.d/groups.tsv",
          "k3\trv64i-I\tI\ttest.yaml\t-\twork/elfs\twork/manifest.tsv\tmap.tsv\tna.tsv\tbuild\t@snapshot\n")
    return Framework(root)


class SummaryTests(TestCase):
    def test_official_messages_and_ranks(self):
        for line, state in (
            ("RVCP-SUMMARY: TEST PASSED", "PASS"),
            ('RVCP-SUMMARY: TEST PASSED - Test File "I-add-00.S"', "PASS"),
            ("RVCP-SUMMARY: TEST FAILED", "FAIL"), ("RVCP-SUMMARY: TEST SIGRUN", "FAIL"),
            ("TIMEOUT after 10s", "TIMEOUT"), ("RVCP-SUMMARY: TEST TIMEOUT", "TIMEOUT"),
            ('DUT-RUN-STATUS: {"status":"INFRA_ERROR"}', "INFRA_ERROR"),
            ("No RVCP-SUMMARY line found", "UNKNOWN"),
        ):
            with self.subTest(state=state):
                self.assertEqual(_summary("./rv64i/I/I-add-00.log  " + line), {ADD: state})

    def test_no_ambiguous_pass_or_duplicates(self):
        for entry in [
            GOOD + GOOD, GOOD.replace("add-00.elf", "sub-00.elf"),
            GOOD.replace("RVCP", "NOT RVCP"), GOOD.rstrip() + " RVCP-SUMMARY: TEST FAILED",
            GOOD.replace("PASSED", "PASSED?"), GOOD.replace("rv64i", ".."),
            GOOD.replace("rv64i", "/tmp"), GOOD.replace("rv64i", "C:"),
        ]:
            with self.subTest(entry=entry), self.assertRaises(Problem):
                _summary(entry)


class TableTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.summary = self.root / "summary.log"

    def read(self, **kwargs):
        return read_tables(self.root, mode="summary", summary=self.summary, **kwargs)

    def test_selection_and_missing_coverage(self):
        tables(self.root)
        self.assertEqual(self.read()["status"], "PARTIAL")
        self.assertEqual(self.read(selected={ADD})["status"], "PARTIAL")
        self.assertEqual(self.read()["instruction_counts"], {"PASS": 1, "NOT_RUN": 1, "N/A": 1})
        with self.assertRaises(Problem):
            self.read(selected={SUB})
        with self.assertRaises(Problem):
            read_tables(self.root, mode="offline", summary=self.summary)
        tables(self.root, sub="PASS", summary=GOOD + OTHER)
        self.assertEqual(self.read()["status"], "PASS")
        self.assertEqual(self.read(exit_code=2)["status"], "ERROR")
        self.assertEqual(self.read(exit_code=124)["status"], "TIMEOUT")

    def test_priority_across_multiple_elfs(self):
        for msg, state, status in [("TIMEOUT", "TIMEOUT", "TIMEOUT"), ("unresolved", "UNKNOWN", "ERROR"),
                                   ("INFRA_ERROR", "INFRA_ERROR", "ERROR"),
                                   ("RVCP-SUMMARY: TEST FAILED", "FAIL", "FAIL")]:
            tables(self.root, sub=state, summary=GOOD + "rv64i/I/I-sub-00.log " + msg + "\n")
            write(self.root / INSTR_FILE, f"both\t{state}\t*\n")
            write(self.root / ELF_FILE, f"1\tI\t{ADD}\tboth\tPASS\n2\tI\t{SUB}\tboth\t{state}\n")
            res = self.read()
            self.assertEqual(res["status"], status)
            self.assertEqual(res["instructions"][0]["elfs"], [ADD, SUB])

    def test_build_failure_dominates_execution(self):
        tables(self.root, add="FAIL")
        write(self.root / "build-failures.tsv", f"I\tI-add-00\tadd\t{ADD}\tSail error\n")
        self.assertEqual(self.read()["status"], "FAIL")
        write(self.root / ELF_FILE, "")
        write(self.root / INSTR_FILE, "add\tFAIL\tbuild\n")
        write(self.root / "build-failures.tsv", "I\tI-add-00\tadd\t-\tSail error\n")
        self.assertEqual(read_tables(self.root, mode="plan")["build_failed"], 1)

    def test_inconsistent_official_tables_are_not_promoted(self):
        for target, text in [
            (INSTR_FILE, "add\tPASS\t*\nadd\tPASS\t*\n"), (INSTR_FILE, "add\tPASS\n"),
            (INSTR_FILE, "add\tNOT_RUN\t*\nsub\tNOT_RUN\t*\n"),
            (ELF_FILE, f"1\tI\t{ADD}\tunknown\tPASS\n"),
            (ELF_FILE, f"1\tI\t{ADD}\tadd\tPASS\n2\tI\t{ADD}\tadd\tPASS\n"),
            (ELF_FILE, f"1\tI\t../{ADD}\tadd\tPASS\n"), (ELF_FILE, f"1\tI\t{ADD}\tadd\tOTHER\n"),
            ("summary.log", GOOD + OTHER), ("summary.log", GOOD.replace("add-00", "xor-00")),
            ("build-failures.tsv", "I\tI-unknown-00\txor\t-\tbroken\n"),
        ]:
            tables(self.root)
            write(self.root / target, text)
            with self.subTest(target=target), self.assertRaises(Problem):
                self.read()


class NativeTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fw = fixture(self.root / "fw")
        self.folder = self.root / "evidence"
        self.logs = self.root / "out"

    def read(self, **kw):
        return self.fw.evidence("k3", "rv64i-I", self.folder, self.logs, **kw)

    def test_verified_snapshot_excludes_unrelated_host_files(self):
        native(self.folder)
        row = self.read()
        self.assertEqual((row["status"], row["source"], row["verified"]), ("PASS", "evidence", True))
        self.assertTrue((self.logs / "imported/summary.log").is_file())
        self.assertFalse((self.logs / "imported/raw.txt").exists())
        self.assertEqual(self.read(live_code=0, requested="hardware")["source"], "hardware")
        with self.assertRaises(Problem):
            self.read(live_code=1)
        with self.assertRaises(Problem):
            self.read(requested="offline")

    def test_subset_and_offline_selection(self):
        native(self.folder, selected=(ADD,))
        self.assertEqual(self.read()["selected"], 1)
        self.assertEqual(self.read()["status"], "PARTIAL")
        blank = self.root / "offline"
        native(blank, mode="offline")
        result = self.fw.evidence("k3", "rv64i-I", blank, self.logs, live_code=0, requested="offline")
        self.assertEqual(result["status"], "NOT_RUN")

    def test_rebuilt_digest_is_recorded(self):
        native(self.folder)
        write(self.folder / "selection/selected-elfs.tsv",
              f"SHA256\tELF\n{'a'*64}\t{ADD}\n{SHA}\t{SUB}\n")
        seal(self.folder)
        self.assertEqual(self.read()["rebuilt_elfs"], 1)

    def test_hash_mismatch_missing_manifest_or_incomplete_receipt(self):
        for filename, content in [
            ("summary.log", GOOD), ("SHA256SUMS", f"{SHA}  other\n"),
            ("selection/runner-exit-code.txt", "invalid"), ("selection/elf-manifest.tsv", "bad"),
        ]:
            native(self.folder)
            write(self.folder / filename, content)
            with self.subTest(filename=filename), self.assertRaises(Problem):
                self.read()

    def test_unsigned_import_distinguished_from_live_run(self):
        native(self.folder, signed=False)
        self.assertFalse(self.read()["verified"])
        with self.assertRaises(Problem):
            self.read(live_code=0)
        path = self.folder / "selection/request.txt"
        write(path, path.read_text() + "group=rv64i-I\n")
        with self.assertRaises(Problem):
            self.read()

    def test_signed_metadata_still_must_be_consistent(self):
        for file, before, after in [
            ("request.txt", "k3", "k1"), ("request.txt", "hardware", "offline"),
            ("request.txt", "count=2", "count=3"), ("selected-elfs.tsv", SUB, ADD),
            ("selected-elfs.tsv", SHA, "INVALID"), ("elf-manifest.tsv", ADD, "unknown.elf")
        ]:
            native(self.folder)
            path = self.folder / "selection" / file
            write(path, path.read_text().replace(before, after))
            seal(self.folder)
            with self.subTest(file=file, before=before), self.assertRaises(Problem):
                self.read()

    def test_no_implicit_hardware_execution(self):
        with mock.patch.object(self.fw, "invoke") as invoke:
            for mode in ("hardware", "simulator"):
                with self.assertRaises(Problem):
                    self.fw.evaluate("k3", ISA(mode=mode), self.logs)
            invoke.assert_not_called()

    def test_jtag_orchestration_with_simulated_runner(self):
        for mode in ("hardware", "offline"):
            own = self.logs / mode
            native(own / "native", mode)
            isa = ISA(mode=mode, prepare=True, build=True, instructions=("add",), suites=("I",),
                      env_file=Path("local/board.env"), per_test=45, hart=0)
            with mock.patch("rvperf.zhiyuan.os", SimpleNamespace(name="posix")), mock.patch.object(
                    self.fw, "invoke", return_value=Process(0, "", "")) as invoke:
                result = self.fw.evaluate("k3", isa, own, allow_jtag=mode == "hardware")
            self.assertEqual([c.args[1] for c in invoke.call_args_list],
                             ["build", "prepare", "validate", "preflight", "run"])
            last = invoke.call_args_list[-1].args
            self.assertIn("--instruction", last)
            self.assertIn("--hart", last)
            self.assertNotIn("--all", last)
            self.assertEqual("--offline" in last, mode == "offline")
            self.assertEqual(result["source"], mode)


@skipUnless(os.environ.get("RVPERF_INTEGRATION") == "1", "Set RVPERF_INTEGRATION=1 after setup")
class UpstreamTests(TestCase):
    def test_native_zhiyuan_report_and_instruction_list(self):
        runner = Framework(Path(".upstream") / ZH)
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            self.assertIn("dp1000", runner.catalog())
            plan = runner.instruction_plan("k1", "rv64i-I", logs)
            self.assertEqual(plan["instruction_counts"], {"NOT_RUN": 51})
            # Deliberately inconsistent outcomes for testing. Never published.
            write(logs / "input.log", GOOD + "rv64i/I/I-sub-00.log RVCP-SUMMARY: TEST FAILED\n"
                  "rv64i/I/I-and-00.log TIMEOUT after 60s\nrv64i/I/I-xor-00.log INFRA_ERROR\n"
                  "rv64i/I/I-addw-00.log No RVCP-SUMMARY line found\n")
            result = runner.evidence("k3", "rv64-309", logs / "input.log", logs)
            self.assertEqual(result["recorded"], 5)
            self.assertEqual(result["status"], "FAIL")
            self.assertEqual(result["elf_counts"], {"PASS": 1, "FAIL": 1, "TIMEOUT": 1,
                                                     "INFRA_ERROR": 1, "UNKNOWN": 1, "NOT_RUN": 291})
            self.assertEqual(sum(result["instruction_counts"].values()), 309)
