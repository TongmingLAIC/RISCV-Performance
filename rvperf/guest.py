"""Optional, diskless Linux RISC-V guest for reproducible integration tests."""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from .common import Process, execute


class Cpio:
    """Write Linux newc entries directly, including symlinks on a Windows host."""

    def __init__(self, output):
        self.output = output
        self.ino = 0

    def add(self, name: str, data: bytes = b"", mode: int = stat.S_IFREG | 0o644):
        self.ino += 1
        name_bytes = name.encode() + b"\0"
        fields = [self.ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name_bytes), 0]
        header = b"070701" + "".join(f"{value:08x}" for value in fields).encode()
        for part in (header + name_bytes, data):
            self.output.write(part)
            self.output.write(b"\0" * (-len(part) % 4))

    def close(self):
        self.add("TRAILER!!!", mode=0)


_INIT = r"""#!/bin/sh
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
/bin/busybox --install -s
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /dev/shm
mount -t tmpfs tmpfs /dev/shm
mount -t tmpfs -o size=128m tmpfs /tmp
echo RVP_GUEST_START
/bin/sh /payload.sh </dev/null
printf '\nRVP_GUEST_EXIT=%d\n' "$?"
sync
poweroff -f
"""


def emulator(directory: Path):
    exe = directory / "bin/xpack-qemu-riscv-9.2.4-1/bin/qemu-system-riscv64.exe"
    if os.name != "nt" or not exe.is_file():
        exe = shutil.which("qemu-system-riscv64")
    return Path(exe).resolve() if exe else None


def guest(directory: Path, script: str, timeout: int, *, addons=True, overlays=()) -> Process:
    exe = emulator(directory)
    if not exe or not all((directory / f).is_file() for f in ("Image", "base.cpio.gz")):
        return Process(127, "", "Need qemu-system-riscv64, Image and base.cpio.gz")
    with tempfile.TemporaryDirectory(prefix="rvperf-qemu-") as tmp:
        ramfs = Path(tmp) / "run.cpio"
        with ramfs.open("wb") as dest:
            layers = [directory / "base.cpio.gz"]
            if addons and (directory / "clang.cpio.gz").is_file():
                layers.append(directory / "clang.cpio.gz")
            layers.extend(overlays)
            for path in layers:
                with path.open("rb") as src:
                    shutil.copyfileobj(src, dest)
                dest.write(b"\0" * (-dest.tell() % 4))
            layer = Cpio(dest)
            layer.add("init", _INIT.encode(), stat.S_IFREG | 0o755)
            layer.add("payload.sh", script.encode())
            layer.close()
        proc = execute([
            exe, "-machine", "virt", "-cpu", "rv64,v=true", "-smp", "2", "-m", "768M",
            "-display", "none", "-monitor", "none", "-serial", "stdio", "-nic", "none",
            "-no-reboot", "-kernel", directory / "Image", "-initrd", ramfs,
            "-append", "console=ttyS0 quiet loglevel=2 panic=1 rdinit=/init",
        ], timeout=timeout)
    text = proc.out.replace("\r", "")
    pre, _, log = text.partition("RVP_GUEST_START\n")
    match = re.search(r"(?m)^RVP_GUEST_EXIT=([0-9]+)$", log)
    if proc.code or not match:
        return Process(proc.code or 125, log, proc.err + pre)
    return Process(int(match[1]), log[:match.start()], proc.err + pre)
