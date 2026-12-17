import io
import tarfile
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from rvperf import ats_toolchain as ats


def package(folder, entries):
    """A small in-memory Debian archive with odd-length control metadata."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:xz") as tar:
        for name, content in entries:
            member = tarfile.TarInfo(name)
            if content is None:
                member.type = tarfile.SYMTYPE
                member.linkname = "../outside"
            else:
                member.size = len(content)
            tar.addfile(member, io.BytesIO(content or b""))
    deb = folder / "test.deb"
    with deb.open("wb") as out:
        out.write(b"!<arch>\n")
        for name, content in [("control.tar.xz", b"x"), ("data.tar.xz", data.getvalue())]:
            out.write(f"{name:<16}{'':32}{len(content):<10}`\n".encode())
            out.write(content + b"\n" * (len(content) % 2))
    return deb


class PrepareAtsTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.dest = self.folder / "toolchain"

    def test_deb_selects_only_regular_files_in_the_sysroot(self):
        prefix = "./usr/riscv64-linux-gnu/include/"
        deb = package(self.folder, [
            (prefix + "xt_MARK.h", b"first"), (prefix + "xt_mark.h", b"last"),
            (prefix + "alias.h", None), ("./usr/bin/other", b"ignore"),
            ("./usr/lib/gcc-cross/riscv64-linux-gnu/14/libgcc.a", b"library"),
        ])
        ats._extract(deb, self.dest)
        files = {f.relative_to(self.dest).as_posix(): f.read_bytes()
                 for f in self.dest.rglob("*") if f.is_file()}
        self.assertEqual(files, {
            prefix[2:] + "xt_MARK.h": b"last", "usr/lib/gcc-cross/riscv64-linux-gnu/14/libgcc.a": b"library"
        })

    def test_reject_malformed_and_escaping_entries(self):
        for name in ["../../../outside", "C:/unsafe", r"..\outside", "nul.h"]:
            deb = package(self.folder, [("./usr/riscv64-linux-gnu/" + name, b"invalid")])
            with self.subTest(name=name), self.assertRaises(ValueError):
                ats._extract(deb, self.dest)
        deb.write_bytes(b"!<arch>\nshort")
        with self.assertRaises(ValueError):
            ats._extract(deb, self.dest)
        self.assertFalse(self.dest.exists())

    def test_default_is_offline_and_existing_directory_is_never_replaced(self):
        with patch.object(ats, "_install") as install:
            with self.assertRaisesRegex(ValueError, "--download"):
                ats.prepare(self.dest)
            self.assertFalse(self.dest.exists())
            self.dest.mkdir()
            marker = self.dest / "keep"
            marker.write_bytes(b"existing")
            with self.assertRaises(OSError):
                ats.prepare(self.dest, download=True)
            self.assertEqual(marker.read_bytes(), b"existing")
            install.assert_not_called()

    def test_verification_checks_headers_and_executables(self):
        headers = self.dest / "include"
        headers.mkdir(parents=True)
        header = headers / "stdio.h"
        exe = self.dest / "tool.exe"
        header.write_bytes(b"original")
        exe.write_bytes(b"test")
        with patch.object(ats, "BINARIES", {"tool.exe": ats._sha(exe)}), \
                patch.object(ats, "TREES", {"include": ats._tree_sha(headers)}):
            ats.prepare(self.dest)
            for p in (exe, header):
                original = p.read_bytes()
                p.write_bytes(b"changed")
                with self.subTest(path=p), self.assertRaisesRegex(ValueError, "SHA-256"):
                    ats.prepare(self.dest)
                p.write_bytes(original)
