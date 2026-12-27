import os
import tempfile
from pathlib import Path
from unittest import TestCase, mock
from zipfile import ZipFile

from rvperf.artifacts import CHECKSUMS, PUBLIC_FILES, seal, verify
from rvperf.bundle import bundle
from rvperf.common import Problem, dumps, write


class BundleTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.public = self.root / "site/runs/20261216T070000Z-1a2b3c"
        self.output = self.root / "export/board.zip"
        self.data = {"schema": "rvperf.v1", "id": self.public.name, "devices": [{"id": "DUT"}]}
        for name in PUBLIC_FILES:
            write(self.public / name, dumps(self.data) if name == "report.json" else name + " 测试\n")
        seal(self.public)

    def test_standalone_reproducible_bundle(self):
        write(self.public.parent / "raw.log", "private diagnostics")
        original = (self.public / CHECKSUMS).read_bytes()
        self.assertEqual(bundle(self.public, self.output), self.output)
        extracted = self.root / "unpacked"
        with ZipFile(self.output) as zipped:
            self.assertEqual(set(zipped.namelist()), PUBLIC_FILES | {CHECKSUMS, "README.txt"})
            self.assertIn(self.public.name, zipped.read("README.txt").decode())
            for name in PUBLIC_FILES:
                self.assertEqual(zipped.read(name), (self.public / name).read_bytes())
            zipped.extractall(extracted)
        self.assertEqual(verify(extracted), 5)
        self.assertEqual((self.public / CHECKSUMS).read_bytes(), original)
        os.utime(self.public / "index.html", (1700000000, 1700000000))
        copy = bundle(self.public, self.root / "another.zip")
        self.assertEqual(copy.read_bytes(), self.output.read_bytes())

    def test_pdf_is_explicit_and_sealed_under_a_fixed_name(self):
        pdf = self.root / "private-lab-name.pdf"
        write(pdf, b"%PDF-1.4\n%%EOF\n")
        bundle(self.public, self.output, pdf=pdf)
        extracted = self.root / "unpacked"
        with ZipFile(self.output) as zipped:
            self.assertEqual(set(zipped.namelist()), PUBLIC_FILES | {CHECKSUMS, "README.txt", "report.pdf"})
            self.assertEqual(zipped.read("report.pdf"), pdf.read_bytes())
            self.assertNotIn(pdf.name, zipped.read("README.txt").decode())
            zipped.extractall(extracted)
        self.assertEqual(verify(extracted), 6)
        write(extracted / "report.pdf", b"changed")
        with self.assertRaises(Problem):
            verify(extracted)

    def test_reject_invalid_attachment_and_wrong_batch(self):
        pdf = self.root / "wrong.pdf"
        write(pdf, b"private data")
        with self.assertRaises(Problem):
            bundle(self.public, self.output, pdf=pdf)
        write(self.public / "report.json", dumps(self.data | {"id": "other"}))
        seal(self.public)
        with self.assertRaises(Problem):
            bundle(self.public, self.output)
        self.assertFalse(self.output.exists())

    def test_reject_private_or_modified_input(self):
        write(self.public / "metrics.csv", "changed")
        with self.assertRaises(Problem):
            bundle(self.public, self.output)
        write(self.public / "raw/private.log", "private")
        seal(self.public)
        with self.assertRaises(Problem):
            bundle(self.public, self.output)
        self.assertFalse(self.output.exists())

    def test_reject_unsafe_paths_and_existing_output(self):
        for path in (self.public / "sub/extra.zip", self.root / "wrong.tar"):
            with self.assertRaises(Problem):
                bundle(self.public, path)
        self.assertFalse((self.public / "sub").exists())
        write(self.output, b"preserve")
        with self.assertRaises(Problem):
            bundle(self.public, self.output)
        self.assertEqual(self.output.read_bytes(), b"preserve")

    def test_linked_directory_is_rejected(self):
        # Windows does not always permit creating actual symlinks.
        def linked(path):
            return path == self.public.parent

        with mock.patch.object(Path, "is_symlink", linked), self.assertRaises(Problem):
            bundle(self.public, self.output)
        self.assertFalse(self.output.exists())

    def test_write_failure_leaves_no_partial_zip(self):
        fault = mock.patch("rvperf.bundle.ZipFile.open", side_effect=OSError("disk full"))
        with fault, self.assertRaises(OSError):
            bundle(self.public, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.output.parent.iterdir()), [])
