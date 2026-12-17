"""Optional pinned QEMU and Sail prerequisites. Never run a system installer."""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

XPACK = "https://github.com/xpack-dev-tools/qemu-riscv-xpack/releases/download/v9.2.4-1/"
SAIL = "https://github.com/riscv/sail-riscv/releases/download/0.13/"
DEBIAN = ("https://deb.debian.org/debian/dists/stable/main/installer-amd64/current/"
          "images/netboot/debian-installer/amd64/")
WINDOWS = "https://qemu.weilnetz.de/w64/qemu-w64-setup-20261213.exe"
RV64 = "xpack-qemu-riscv-9.2.4-1"
SAIL_FILE = "sail-riscv-Linux-x86_64/bin/sail_riscv_sim"


def checksum(path: Path, expected: str):
    h = hashlib.sha512() if len(expected) == 128 else hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
    return h.hexdigest() == expected


def obtain(path: Path, url: str, expected: str, download: bool) -> Path:
    """Download to a private temporary directory. Never keep an interrupted transfer."""
    if not path.exists() and download:
        print("Fetching", path.name, flush=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as work:
            candidate = Path(work) / "download"
            with urllib.request.urlopen(url, timeout=180) as src, candidate.open("xb") as dest:
                shutil.copyfileobj(src, dest)
            if not checksum(candidate, expected):
                raise ValueError(f"Unexpected upstream digest for {path.name}. No file installed.")
            if not path.exists():
                candidate.rename(path)
    if not path.is_file() or path.is_symlink() or not checksum(path, expected):
        raise ValueError(f"Missing file or digest mismatch: {path} (use --download to fetch missing files)")
    return path


def windows_rv64(folder, download):
    path = obtain(folder / "qemu.zip", XPACK + RV64 + "-win32-x64.zip",
                  "05df8a50c2109605c7ab382667aa4680d41cb262383053e5bb07d29de616eb1f", download)
    installed = folder / "bin" / RV64
    if not installed.is_dir():
        installed.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=installed.parent) as tmp, zipfile.ZipFile(path) as z:
            if any(not n.startswith(RV64 + "/") or ".." in n or "\\" in n for n in z.namelist()):
                raise ValueError("Unexpected QEMU archive layout")
            z.extractall(tmp)
            (Path(tmp) / RV64).rename(installed)
    if not checksum(installed / "bin/qemu-system-riscv64.exe",
                    "353bb4d7dc2fc1debd55791186c3bc810c130519d1e4405bab1287626db35351"):
        raise ValueError("Unexpected RV64 emulator")


def windows_sail_vm(folder, download):
    archive = obtain(folder / "qemu-w64.exe", WINDOWS,
                     "ab1bfb3038718415ca20fe1243ed5af6cd5aabd9a20884af003a2398361ce57a"
                     "238e05377b80a1b0e077886bb26d8dbd162f40b9bd582b0c3b0f2b8cbca73bee", download)
    dest = folder / "qemu-bin"
    if not dest.exists():
        zip_tool = shutil.which("7z") or str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) /
                                             "7-Zip/7z.exe")
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            output = Path(tmp) / "files"
            subprocess.run([
                zip_tool, "x", "-y", "-o" + str(output), archive,
                "*.dll", "qemu-system-x86_64.exe", "qemu-system-riscv64.exe",
                r"share\bios*.bin", r"share\kvmvapic.bin", r"share\linuxboot*.bin",
                r"share\multiboot*.bin", r"share\pvh.bin", r"share\opensbi-riscv64-generic-fw_dynamic.bin",
            ], check=True)
            output.rename(dest)
    for name, expected in (
        ("x86_64", "eb707cb52de285593b7c40f86276564520e238b492844e5ddd93b8b569f4240c"),
        ("riscv64", "fe29dd32a1bec9507769cb3f64848971bd145a571aa94bc6c79147d2fb46a7b6"),
    ):
        if not checksum(dest / f"qemu-system-{name}.exe", expected):
            raise ValueError("Unexpected emulator in qemu-bin")


def sail(folder, download):
    path = obtain(folder / "sail.tar.gz", SAIL + "sail-riscv-Linux-x86_64.tar.gz",
                  "704550502dbba59088aa58cac6f20a9fa6e42603a95d1196c46127046ad547b5", download)
    binary = folder / SAIL_FILE
    if not binary.exists():
        binary.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(path, "r:gz") as archive:
            member = archive.getmember(SAIL_FILE)
            if not member.isfile():
                raise ValueError("Unexpected Sail archive layout")
            with archive.extractfile(member) as src, binary.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        binary.chmod(0o755)
    if not checksum(binary, "eb3add3370e4ab840396eb70894cc23893af77baa70723d204c1ecefffb6e307"):
        raise ValueError("Unexpected Sail executable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--guest", type=Path, default=Path(".work/rvemu"))
    parser.add_argument("--reference", type=Path, default=Path(".work/act4"))
    parser.add_argument("--act4", action="store_true", help="Also prepare optional ACT4 fixture tools")
    parser.add_argument("--sail-guest", action="store_true", help="Use a Debian RAM disk for Sail on Linux")
    parser.add_argument("--download", action="store_true", help="Fetch only missing packages")
    args = parser.parse_args()
    if os.name == "nt":
        windows_rv64(args.guest, args.download)
    elif not shutil.which("qemu-system-riscv64"):
        sys.exit("Please install qemu-system-riscv64 on your host")
    if args.act4:
        sail(args.reference, args.download)
        if os.name == "nt":
            windows_sail_vm(args.reference, args.download)
        guest = os.name == "nt" or args.sail_guest
        if guest:
            if os.name != "nt" and not shutil.which("qemu-system-x86_64"):
                sys.exit("Please install qemu-system-x86_64 on your host")
            obtain(args.reference / "linux", DEBIAN + "linux",
                   "14159c607ad9762133db41e479dafecde1d6a5fe715a8d65d292a3262e4b6bed", args.download)
            obtain(args.reference / "initrd.gz", DEBIAN + "initrd.gz",
                   "8931fe75c6fefc90009f833afd6bb52d10e6f30d9723664eeee5f4258a7eabc3", args.download)
        elif platform.machine().lower() not in ("x86_64", "amd64"):
            sys.exit("Use --sail-guest for the reference phase on non-x86 hosts")
    print("Verified simulation prerequisites. Run tools/prepare_qemu.py next.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
