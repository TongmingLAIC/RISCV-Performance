import shutil
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless

from rvperf.common import Process, execute
from rvperf.linux import PAYLOAD, parse_probe


def probe(online="", allowed="", pairs=""):
    lines = ["RVP:system=Linux", "RVP:arch=riscv64", "RVP:done=1"]
    for name, value in (("online", online), ("allowed", allowed), ("marchids", pairs)):
        if value:
            lines.append(f"RVP:cpu_{name}={value}")
    return parse_probe(Process(0, "\n".join(lines), ""))


class AffinityTests(TestCase):
    @skipUnless(shutil.which("sh"), "POSIX shell required to exercise Linux CPU inventory")
    def test_probe_only_reads_public_cpu_fields(self):
        fragment = (PAYLOAD / "probe.sh").read_text(encoding="utf-8")
        fragment = fragment[fragment.index("# Keep kernel CPU"):fragment.index("item memory_kib")]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path, data in [
                ("/sys/devices/system/cpu/online", "0-1\n"),
                ("/proc/self/status", "Name:\tprivate\nCpus_allowed_list:\t1\n"),
                ("/proc/cpuinfo", ("processor\t: 0\nmarchid\t: 0xab\nSerial: private\n\n"
                                   "processor: 1\nmarchid: 0xcd\n")),
            ]:
                (root / Path(path).name).write_bytes(data.encode())
                fragment = fragment.replace(path, Path(path).name)
            result = execute(["sh", "-s"], data=fragment, cwd=root)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.out.strip().splitlines(), [
            "RVP:cpu_online=0-1", "RVP:cpu_allowed=1", "RVP:cpu_marchids=0:0xab 1:0xcd",
        ])

    def test_distinct_groups_with_restricted_affinity(self):
        ids = ["0x8000000058000002"] * 8 + ["0x8000000041000002"] * 8
        info = probe("0-15", "0-7", " ".join(f"{i}:{value}" for i, value in enumerate(ids)))
        self.assertEqual(info["cpu_online"], "0-15")
        self.assertEqual(info["cpu_allowed"], "0-7")
        self.assertEqual(info["cpu_groups"], [
            {"marchid": ids[0], "online": "0-7", "allowed": "0-7"},
            {"marchid": ids[-1], "online": "8-15", "allowed": ""},
        ])

    def test_sparse_and_interleaved_processors(self):
        info = probe("1,3-5,7", "3,5,7", "5:0xB 3:0xA 4:0xA 7:0xB 1:0xA")
        self.assertEqual(info["cpu_groups"], [
            {"marchid": "0xa", "online": "1,3-4", "allowed": "3"},
            {"marchid": "0xb", "online": "5,7", "allowed": "5,7"},
        ])

    def test_homogeneous_emulator_and_missing_fields(self):
        self.assertEqual(probe("0,1", "0-1", "0:0x0 1:0x0")["cpu_groups"],
                         [{"marchid": "0x0", "online": "0-1", "allowed": "0-1"}])
        self.assertNotIn("cpu_groups", probe("0-3", "0-1"))
        self.assertEqual(probe("0-3")["cpu_online"], "0-3")
        self.assertNotIn("cpu_allowed", probe("0-3"))
        self.assertNotIn("cpu_online", probe())

    def test_rejects_invalid_cpu_lists_and_partial_groups(self):
        for bad in ["0-4", "1-0", "0,0", "0-2,2", "1,0", "0-99999999999", "0-4096", "0,private", "-1"]:
            with self.subTest(value=bad):
                self.assertNotIn("cpu_allowed", probe("0-3", bad))
        for pairs in ["1:0x1", "0:0x1 0:0x2", "0:0x1 2:0x2", "0:0x1 1:private",
                      "0:0x1 1:0x1234567890abcdef0", "0:0x1 1:0x2 extra"]:
            with self.subTest(pairs=pairs):
                info = probe("0-1", "0", pairs)
                self.assertNotIn("cpu_groups", info)
                self.assertNotIn("private", str(info))
