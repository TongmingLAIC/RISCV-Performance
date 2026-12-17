import tempfile
from pathlib import Path
from unittest import TestCase, mock

from rvperf import config, linux
from rvperf.common import Problem, Process
from rvperf.sources import benchmark_files


class InventoryTests(TestCase):
    def test_examples(self):
        for path in Path("examples").glob("*.json"):
            with self.subTest(path=path):
                profile, devices = config.load(path)
                self.assertIn(profile, config.PROFILES)
                self.assertTrue(devices)

    def test_rejects_unsafe_input(self):
        valid = {"id": "lab1", "host": "user@k1"}
        for change in [
            {"id": "../etc"}, {"id": "NUL.txt"}, {"id": "a."}, {"id": "192.0.2.44"}, {"host": "-oProxyCommand=x"},
            {"host": "-V"}, {"host": "k;pwd"}, {"host": "foo bar"}, {"host": "x@y@z"},
            {"host": "acct@-p"}, {"host": "x\n"}, {"host": "127.0.0.1:22"},
            {"port": 65536}, {"port": True}, {"password": "unsupported"}, {"command": "uptime"},
            {"transport": "local"}, {"isa": {"group": "../../escape"}}, {"isa": {"mode": "hardware"}},
            {"isa": {"mode": "offline", "build": "false"}}, {"isa": {"instructions": ["--all"]}},
            {"isa": {"mode": "simulator", "simulator_dir": "."}},
        ]:
            with self.subTest(change=change), self.assertRaises(Problem):
                config.inventory({"devices": [valid | change]})

    def test_duplicates_and_modes(self):
        first = {"id": "board", "host": "k1"}
        for bad in [
            {"devices": [first, first | {"id": "BOARD"}]}, {"devices": []}, {"devices": [1]},
            {"devices": [first], "profile": "hot"}, {"devices": [first], "secrets": []},
            {"devices": [{"id": "X", "transport": "none"}]},
            {"devices": [{"id": "X", "transport": "qemu", "platform": "k1",
                          "isa": {"mode": "hardware"}}]},
        ]:
            with self.subTest(bad=bad), self.assertRaises(Problem):
                config.inventory(bad)

    def test_ipv6_and_runtime(self):
        item = {"id": "K3", "host": "user@2001:db8::3", "platform": "k3",
                "isa": {"mode": "offline", "instructions": ["add", "add", "sub"], "hart": 0}}
        device = config.inventory({"devices": [item]})[1][0]
        self.assertEqual(device.isa.instructions, ("add", "sub"))
        self.assertEqual(device.isa.hart, 0)

    def test_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "devices.json"
            path.write_text('{"devices": [], "devices": []}')
            with self.assertRaises(Problem):
                config.load(path)


class LinuxTests(TestCase):
    transcript = """Login banner
RVP:system=Linux
RVP:arch=riscv64
RVP:kernel=6.6.1-private-zhang
RVP:os=debian
RVP:model=SpacemiT K1-X private-username 192.0.2.33
RVP:compatible=spacemit,k1-x
RVP:hostname=should-stay-local
RVP:isa=rv64imafdcv_zicsr
RVP:address=10.0.0.1
RVP:cores=8
RVP:free_kib=131072
RVP:available_cores=2
RVP:gcc=yes
RVP:compiler=gcc
RVP:timeout=yes
RVP:mktemp=yes
RVP:done=1
"""

    def test_only_allowlisted_inventory(self):
        info = linux.parse_probe(Process(0, self.transcript, ""))
        self.assertEqual(info["detected"], "k1")
        self.assertEqual(info["kernel"], "6.6.1")
        self.assertNotIn("private", str(info))
        self.assertNotIn("10.0", str(info))
        self.assertNotIn("should-stay", str(info))
        params = linux.parameters(info, config.PROFILES["extended"])
        self.assertEqual(params["workers"], 2)
        self.assertEqual(params["memory_mib"], 16)
        self.assertTrue(params["vector"])

    def test_wrong_arch_incomplete_and_duplicates(self):
        for text in ("", self.transcript.replace("riscv64", "x86_64"),
                     self.transcript.replace("RVP:done=1", ""), self.transcript + "RVP:arch=riscv64\n"):
            with self.subTest(text=text), self.assertRaises(Problem):
                linux.parse_probe(Process(0, text, ""))
        for code in (40, 124, 127, 255):
            with self.assertRaises(Problem) as caught:
                linux.parse_probe(Process(code, self.transcript, "private-hostname"))
            self.assertNotIn("private-hostname", str(caught.exception))

    def test_unknown_and_qemu(self):
        self.assertEqual(linux._public_platform({"model": "UR-DP1000"}), "dp1000")
        self.assertEqual(linux._public_platform({"compatible": "spacemit,k3"}), "k3")
        self.assertEqual(linux._public_platform({"model": "riscv-virtio,qemu"}), "qemu")
        self.assertEqual(linux._public_platform({"model": "board123k1"}), "generic")
        self.assertFalse(linux.parameters({"isa": "rv64ima_zve32x"}, config.PROFILES["quick"])["vector"])

    def test_payload_is_fixed_and_source_pinned(self):
        info = linux.parse_probe(Process(0, self.transcript, ""))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script, params = linux.assemble(info, config.PROFILES["quick"], root)
            self.assertNotIn("@SOURCES@", script)
            self.assertNotIn("@CC@", script)
            self.assertIn("rounds=1", script)
            self.assertNotIn("sudo ", script)
            self.assertNotIn("private-username", script)
            self.assertIsNone(params["stream_revision"])
            (root / "stream").mkdir()
            (root / "stream/stream.c").write_text("untrusted content")
            with self.assertRaises(Problem):
                benchmark_files(root, "stream")
            with self.assertRaises(Problem):
                linux.assemble(info | {"compiler": "cc; false"}, config.PROFILES["standard"], root)

    def test_ssh_arguments(self):
        d = config.Device("A", host="user@lab", port=2200)
        with mock.patch("rvperf.linux.execute", return_value=Process(0, "", "")) as execute:
            linux.call(d, "uname -m", 15)
        args = execute.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes", args)
        self.assertIn("BatchMode=yes", args)
        self.assertIn("ForwardAgent=no", args)
        self.assertEqual(args[-6:], ["-p", "2200", "--", "user@lab", "sh", "-s"])
        self.assertEqual(execute.call_args.kwargs["data"], "uname -m")
        self.assertEqual(execute.call_args.kwargs["timeout"], 15)

    def test_retry_only_discovery(self):
        d = config.Device("A", host="lab")
        with tempfile.TemporaryDirectory() as tmp, mock.patch("rvperf.linux.time.sleep"), mock.patch(
            "rvperf.linux.call", side_effect=[Process(255, "", ""), Process(0, self.transcript, ""),
                                              Process(255, "", "disconnected")]
        ) as call:
            info = linux.discover(d, Path(tmp))
            self.assertEqual(call.call_count, 2)
            result, _ = linux.measure(d, info, config.PROFILES["quick"], Path(tmp), Path(tmp))
            self.assertEqual(result.code, 255)
            self.assertEqual(call.call_count, 3)
