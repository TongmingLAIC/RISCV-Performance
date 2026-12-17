import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from rvperf import ats_sources as src
from rvperf.common import Problem, digest


def fixture(checkout):
    isa = checkout / "Zhiyuan_RV_ISA_Testing"
    ats = isa / "XUANTIE-RV/damo-rv-ats"
    files = {isa / tool: b"#!/bin/sh\n" for tool in src._TOOLS}
    for name in ("Makefile", "common/framework.h", "thirdparty/json.hpp", "vx/Makefile",
                 "vx/vadd.vv.cpp", "vx/vadd.vi.cpp", "zvbb/Makefile", "zvbb/vandn.vv.cpp"):
        files[ats / name] = b"fixture\n"
    hashes = {}
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        hashes[path.relative_to(isa).as_posix()] = digest(content)
    for folder in ("vx", "zvbb", "common", "thirdparty"):
        hashes[f"XUANTIE-RV/damo-rv-ats/{folder}"] = "dir"
    (ats / ".git").write_bytes(b"gitdir: test")
    checksum = digest("".join(f"{hashes[p]}  {p}\n" for p in sorted(hashes)).encode())
    return isa, ats, checksum


class AtsSourceTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "zhiyuan-ats"
        self.isa, self.ats, checksum = fixture(self.target)
        for name, value in (("_SHA256", checksum),
                            ("git_id", lambda p: src.ATS_REV if p.name == "damo-rv-ats" else src.ZH_REV)):
            patcher = patch.object(src, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_verified_order_and_reuse(self):
        with patch.object(src, "_git") as git, redirect_stdout(StringIO()):
            src.setup(self.root)
            git.assert_not_called()
        self.assertEqual(src.inventory(self.root), (
            self.isa, {"vx": ["vadd.vi", "vadd.vv"], "zvbb": ["vandn.vv"]},
        ))

    def test_changed_bytes_extra_or_missing_sources(self):
        for path in [*(self.isa / f for f in src._TOOLS), self.ats / "vx/Makefile",
                     self.ats / "thirdparty/json.hpp", self.ats / "common/framework.h",
                     self.ats / "vx/vadd.vv.cpp"]:
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original.replace(b"\n", b"\r\n"))
                with self.assertRaises(Problem):
                    src.inventory(self.root)
                path.write_bytes(original)
        for name in ("vx/stale.elf", "vx/extra.cpp", "vx/GNUmakefile"):
            extra = self.ats / name
            extra.touch()
            with self.assertRaises(Problem):
                src.inventory(self.root)
            extra.unlink()
        (self.isa / "tools/damo-rv-ats").unlink()
        with self.assertRaises(Problem):
            src.inventory(self.root)

    def test_tainted_checkout_is_preserved(self):
        for versions in [("wrong",), (src.ZH_REV, "wrong")]:
            with patch.object(src, "git_id", side_effect=versions), patch.object(src, "_git") as git:
                with self.assertRaises(Problem):
                    src.setup(self.root)
                git.assert_not_called()
                self.assertEqual((self.ats / "vx/vadd.vi.cpp").read_bytes(), b"fixture\n")

    def test_bootstrap_uses_only_pinned_ats_and_stages_before_publish(self):
        other = self.root / "fresh"
        target = other / "zhiyuan-ats"

        def fake_git(checkout, *args):
            self.assertFalse(target.exists())
            if args[0] == "submodule":
                fixture(checkout)

        with patch.object(src, "_git", side_effect=fake_git) as git, redirect_stdout(StringIO()):
            src.setup(other)
        calls = [call.args[1:] for call in git.call_args_list]
        self.assertIn(("fetch", "--depth=1", "--no-tags", "origin", src.ZH_REV), calls)
        self.assertIn(("checkout", "--detach", src.ZH_REV), calls)
        self.assertEqual([args for args in calls if args[0] == "submodule"], [
            ("submodule", "update", "--init", "--depth=1", "--", "Zhiyuan_RV_ISA_Testing/XUANTIE-RV/damo-rv-ats")
        ])
        self.assertEqual(src.inventory(other)[1], src.inventory(self.root)[1])

    def test_failed_validation_leaves_no_partial_install(self):
        other = self.root / "incomplete"
        with patch.object(src, "_git"), self.assertRaises(Problem):
            src.setup(other)
        self.assertEqual(list(other.iterdir()), [])
