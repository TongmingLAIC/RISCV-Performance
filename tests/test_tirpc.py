import io
import tarfile
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from rvperf import config, linux, sources
from rvperf.common import Problem, digest


class HeaderTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / sources.TIRPC_APK
        self.info = {"compiler": "gcc", "timeout": True, "mktemp": True, "rpc_headers": False}
        self.profile = config.PROFILES["standard"]

    def test_hash_matches_offline_manifest(self):
        manifest = Path("tools/alpine-rv64.sha256").read_text(encoding="ascii").splitlines()
        self.assertIn(f"{sources.TIRPC_SHA256}  {sources.TIRPC_APK}", manifest)

    def test_invalid_package_never_reaches_board(self):
        self.path.write_bytes(b"wrong package")
        with mock.patch.object(linux, "benchmark_files", return_value={"src/lat_syscall.c": ""}), \
                mock.patch.object(linux, "call") as call, self.assertRaisesRegex(Problem, "校验失败"):
            linux.measure(config.Device("BOARD"), self.info, self.profile, self.root, self.root,
                          cases=("lmbench",))
        call.assert_not_called()

    def test_verified_package_only_sends_header_files(self):
        with tarfile.open(self.path, "w:gz") as archive:
            for name in ("rpc/rpc.h", "netconfig.h", "rpc/bad.sh", "rpc/../evil.h", "../secret.h"):
                item = tarfile.TarInfo("usr/include/tirpc/" + name)
                item.size = 3
                archive.addfile(item, io.BytesIO(b"abc"))
        sha = digest(self.path.read_bytes())
        with mock.patch.object(sources, "TIRPC_SHA256", sha), mock.patch.object(linux, "TIRPC_SHA256", sha), \
                mock.patch.object(linux, "benchmark_files", return_value={"src/lat_syscall.c": ""}):
            script, params = linux.assemble(self.info, self.profile, self.root, cases=["lmbench"])
        self.assertEqual(params["tirpc_headers_sha256"], sha)
        self.assertFalse(params["rpc_headers"])
        self.assertIn("mkdir rpc", script)
        self.assertIn("cat >rpc/rpc.h", script)
        self.assertIn("cat >netconfig.h", script)
        self.assertIn("-I.", script)
        for excluded in ("bad.sh", "evil.h", "secret.h"):
            self.assertNotIn(excluded, script)

    def test_board_headers_take_priority_and_unrelated_cases_ignore_package(self):
        self.path.write_bytes(b"not used")
        with mock.patch.object(linux, "benchmark_files", return_value={"src/lat_syscall.c": ""}), \
                mock.patch.object(linux, "tirpc_headers") as headers:
            script, params = linux.assemble(self.info | {"rpc_headers": True}, self.profile, self.root,
                                            cases=["lmbench"])
            self.assertNotIn("tirpc_headers_sha256", params)
            self.assertIn("-I/usr/include/tirpc", script)
            linux.assemble(self.info, self.profile, self.root, cases=["cpu"])
            headers.assert_not_called()
