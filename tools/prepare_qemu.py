"""Build an optional RAM-only RISC-V Linux fixture from pinned Alpine binary packages."""

import argparse
import gzip
import stat
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rvperf.guest import Cpio
from tools.fetch_simulator import obtain

BASE = "https://dl-cdn.alpinelinux.org/alpine/v3.22/main/riscv64/"


def packages(folder, download, lock="alpine-rv64.sha256"):
    for line in Path(__file__).with_name(lock).read_text().splitlines():
        checksum, filename = line.split()
        yield obtain(folder / filename, BASE + filename, checksum, download)


def build(folder, sources, clang=False, *, overlay=None):
    filename = overlay or ("clang.cpio.gz" if clang else "base.cpio.gz")
    with gzip.open(folder / filename, "wb", compresslevel=2) as out:
        archive = Cpio(out)
        seen = set()

        def directory(name):
            if name not in seen:
                seen.add(name)
                archive.add(name, mode=stat.S_IFDIR | 0o755)

        for name in ("bin", "sbin", "lib", "dev", "etc", "proc", "sys", "tmp", "usr", "usr/bin", "usr/sbin"):
            directory(name)
        if clang:
            archive.add("usr/bin/clang", b"clang-18", stat.S_IFLNK | 0o777)
        elif not overlay:
            archive.add("bin/sh", b"busybox", stat.S_IFLNK | 0o777)
            archive.add("etc/os-release", b'NAME="Alpine Linux"\nID=alpine\nVERSION_ID=3.22\n')
        for path in sources:
            with tarfile.open(path, "r:gz") as tar:
                if path.name.startswith("linux-lts-"):
                    kernel = tar.extractfile("boot/vmlinuz-lts").read()
                    (folder / "Image").write_bytes(gzip.decompress(kernel))
                    continue
                for entry in tar:
                    name = entry.name
                    if not name.startswith(("lib/", "bin/", "usr/", "etc/clang18")) or name.startswith("usr/share"):
                        continue
                    if name.endswith(("/lto1", "/lto-dump")) or name in seen:
                        continue
                    if entry.isdir():
                        directory(name)
                    elif entry.issym() or entry.islnk():
                        target = ("/" if entry.islnk() else "") + entry.linkname
                        archive.add(name, target.encode(), stat.S_IFLNK | 0o777)
                    elif entry.isfile():
                        archive.add(name, tar.extractfile(entry).read(), stat.S_IFREG | (entry.mode & 0o777))
                    seen.add(name)
        archive.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path(".work/rvemu"))
    parser.add_argument("--download", action="store_true", help="Fetch missing packages from Alpine")
    parser.add_argument("--clang", action="store_true", help="Add a Clang 18 overlay for mixed ABI tests")
    args = parser.parse_args()
    args.dir.mkdir(exist_ok=True, parents=True)
    if not args.clang or not (args.dir / "base.cpio.gz").exists():
        build(args.dir, list(packages(args.dir, args.download)))
    if args.clang:
        build(args.dir, list(packages(args.dir, args.download, "alpine-clang.sha256")), clang=True)
    print("Prepared", args.dir)
