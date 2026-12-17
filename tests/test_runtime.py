import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from rvperf import cli, guest, simulator, sources
from rvperf.common import Problem, Process, digest, execute, file_digest, write
from rvperf.config import ISA, Device
from rvperf.zhiyuan import Framework
from tests.test_zhiyuan import GOOD, OTHER, fixture, tables


class ProcessTests(TestCase):
    def test_subprocess_text_error_and_timeout(self):
        probe = execute([sys.executable, "-c", "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                        data="智远\n")
        self.assertEqual((probe.code, probe.out), (0, "智远\n"))
        self.assertEqual(execute(["non-existent-rvperf-program"]).code, 127)
        self.assertTrue(execute([sys.executable, "-c", "import time;time.sleep(15)"], timeout=0.5).timed_out)

    def test_clean_setup_and_existing_revision_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("rvperf.sources._git") as git, mock.patch(
                "rvperf.sources.git_id", side_effect=[sources.REPOS[sources.ZH][1],
                                                    sources.ACT_REV, "another"]), redirect_stdout(io.StringIO()):
            root = Path(tmp)
            sources.setup(root, act4=True, benchmarks=False)
            self.assertTrue((root / sources.ZH).is_dir())
            self.assertFalse((root / "coremark").exists())
            commands = [call.args[1] for call in git.call_args_list]
            self.assertEqual(commands, ["init", "config", "remote", "fetch", "checkout", "submodule"])
            with self.assertRaises(Problem):
                sources.setup(root)

    def test_bytes_pinned_and_line_endings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with mock.patch.dict(sources.FILES, {"tiny": (["x.c"], digest(b"x\n"))}):
                self.assertEqual(sources.benchmark_files(path, "tiny"), {})
                (path / "tiny").mkdir()
                with self.assertRaises(Problem):
                    sources.benchmark_files(path, "tiny")
                write(path / "tiny/x.c", b"x\r\n")
                self.assertEqual(sources.benchmark_files(path, "tiny"), {"x.c": "x\n"})

    def test_cli_inspect_with_mixed_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as stream:
            config = Path(tmp) / "input.json"
            write(config, '{"devices":[{"id":"D1","host":"lab"},{"id":"D2","host":"lab2"}]}')
            with mock.patch("rvperf.cli.linux.discover", side_effect=[{"arch": "riscv64"}, Problem("offline")]):
                self.assertEqual(cli.main(["inspect", "-c", str(config)]), 2)
                self.assertIn("riscv64", stream.getvalue())
                self.assertNotIn("lab2", stream.getvalue())
        parsed = cli.selected(cli.parser().parse_args(["run", "--ssh", "lab", "--port", "2200"]))[1][0]
        self.assertEqual((parsed.host, parsed.port), ("lab", 2200))

    def test_registry_environment_and_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw = fixture(root)
            with mock.patch.dict(os.environ, {"BASH_ENV": "ignore", "ISA_TEST_PLATFORM_REGISTRY": "elsewhere"}), \
                 mock.patch("rvperf.zhiyuan.execute", return_value=Process(22, "", "private")) as proc:
                with self.assertRaises(Problem):
                    fw.invoke(root, "groups")
                self.assertNotIn("BASH_ENV", proc.call_args.kwargs["env"])
                self.assertNotIn("ISA_TEST_PLATFORM_REGISTRY", proc.call_args.kwargs["env"])
                fw.invoke(None, "groups", check=False, registry=root)
                self.assertEqual(proc.call_args.kwargs["env"]["ISA_TEST_VERIFY_SHA256"], "1")
                self.assertTrue((root / "isa-groups.err").is_file())
        with self.assertRaises(Problem):
            Framework(Path("does-not-exist"))

    def test_plan_fallback_and_duplicate_mnemonics(self):
        with tempfile.TemporaryDirectory() as tmp:
            fw = fixture(Path(tmp))
            text = "Instruction\tStatus\tPath\nadd\tMAPPED\tabc\nmul\tN/A\tunsupported\n"
            with mock.patch.object(fw, "invoke", return_value=Process(0, text, "")):
                result = fw.plan("k3", "rv64i-I", Path(tmp))
                self.assertEqual(result["instruction_counts"], {"NOT_RUN": 1, "N/A": 1})
            for output in ("", text + "add\tMAPPED\tdef\n", text.replace("MAPPED", "PASS")):
                with mock.patch.object(fw, "invoke", return_value=Process(0, output, "")), self.assertRaises(Problem):
                    fw.instruction_plan("k3", "rv64i-I", None)


class VirtualMachineTests(TestCase):
    def test_cpio_alignment(self):
        buf = io.BytesIO()
        arch = guest.Cpio(buf)
        arch.add("sample", b"text")
        arch.close()
        stream = buf.getvalue()
        self.assertTrue(stream.startswith(b"070701"))
        self.assertIn(b"sample\0", stream)
        self.assertIn(b"TRAILER!!!\0", stream)
        self.assertEqual(stream.index(b"text") % 4, 0)
        self.assertEqual(len(stream) % 4, 0)

    def test_guest_frame_integrity_and_no_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = Path(tmp)
            self.assertEqual(guest.guest(vm, "", 1).code, 127)
            for name in ("Image", "base.cpio.gz", "clang.cpio.gz"):
                write(vm / name, b"vm test")
            with mock.patch("rvperf.guest.emulator", return_value=Path("emulator")), mock.patch(
                    "rvperf.guest.execute", side_effect=[
                        Process(0, "boot\r\nRVP_GUEST_START\r\nabc\r\nRVP_GUEST_EXIT=42\r\n", ""),
                        Process(0, "logging only\n", ""),
                    ]) as execute_guest:
                result = guest.guest(vm, "test", 3)
                self.assertEqual((result.code, result.out), (42, "abc\n"))
                cmd = execute_guest.call_args.args[0]
                self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
                self.assertNotIn("-drive", cmd)
                self.assertEqual(guest.guest(vm, "test", 3).code, 125)

    def test_untrusted_hardware_or_act4_cannot_execute(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("rvperf.simulator.execute") as runner:
            root = Path(tmp)
            with self.assertRaises(Problem):
                simulator.simulate(None, Device("dut", host="untrusted"), root)
            fw = SimpleNamespace(act4="not pinned")
            with self.assertRaises(Problem):
                simulator._input_set(fw, root, root)
            runner.assert_not_called()

    def test_lock_checks_each_reference_and_each_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw = SimpleNamespace(act4=sources.ACT_REV, root=root)
            act = root / "riscv-arch-test"
            runner = act / "run_tests.py"
            write(runner, "placeholder, never executed")
            sha = digest(b"fixture")
            rows = []
            for i in range(51):
                stem = f"I-ex{i}-00"
                rows.append(f"{stem}\t{sha}\t{sha}\t{sha}\n")
                write(act / "tests/rv64i/I" / (stem + ".S"), b"fixture")
                write(root / (stem + ".sig"), b"fixture")
                write(root / (stem + ".elf"), b"fixture")
            with mock.patch("rvperf.simulator._text", return_value="".join(rows)), mock.patch.object(
                    simulator, "RUNNER_SHA", file_digest(runner)):
                dest = simulator._input_set(fw, root, root / "private")
                self.assertEqual(len(list(dest.rglob("*.elf"))), 51)
                for target in (root / "I-ex0-00.sig", root / "I-ex0-00.elf",
                               act / "tests/rv64i/I/I-ex0-00.S", runner):
                    original = target.read_bytes()
                    write(target, b"changed")
                    with self.assertRaises(Problem):
                        simulator._input_set(fw, root, root / "private")
                    write(target, original)

    def test_qemu_path_translation_and_registry_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw = fixture(root / "fw")
            device = Device("VM", transport="qemu", isa=ISA("simulator", simulator_dir=root))

            def fake_run(cmd, **kw):
                if "--version" in cmd:
                    return Process(0, "version 9.2.4\n", "")
                write(kw["cwd"] / "summary.log", (GOOD + OTHER).replace("rv64i/I/", "rv64i\\I\\"))
                return Process(0, "", "")

            def fake_input(framework, source, out):
                write(out / "references.tsv", "fixture")
                return out / "elfs"

            def fake_isa(out, action, *args, **kwargs):
                self.assertIn("qemu", args)
                self.assertEqual(kwargs["registry"], out)
                if action == "report":
                    tables(out, sub="PASS", summary=None)
                return Process(0, "", "")

            with mock.patch.object(fw, "invoke", side_effect=fake_isa), mock.patch.object(
                    simulator, "_input_set", side_effect=fake_input), mock.patch.object(
                    simulator, "emulator", return_value=Path("qemu")), mock.patch.object(
                    simulator, "execute", side_effect=fake_run):
                result = simulator.simulate(fw, device, root / "logs")
                self.assertEqual((result["source"], result["qemu_version"]), ("simulator", "9.2.4"))
                self.assertEqual(fw.platforms, {"k3": "K3"})
