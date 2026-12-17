"""Optional live OpenSSH transport test using a RAM-only, loopback-only RISC-V guest.

The temporary SSH configuration prevents reading real identities or modifying known_hosts.
A temporary client key is created by ssh-keygen. The host key is generated inside the VM.
"""

import argparse
import gzip
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rvperf import linux
from rvperf.common import execute
from rvperf.config import PROFILES, Device
from rvperf.guest import Cpio
from rvperf.results import BAD, assess
from rvperf.sources import ZH
from rvperf.zhiyuan import Framework
from tools.prepare_qemu import packages

INIT = r"""#!/bin/sh
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
/bin/busybox --install -s
set -e
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /dev/shm /run /var/run
mount -t tmpfs tmpfs /dev/shm
mount -t tmpfs -o size=128m,mode=1777 tmpfs /tmp
chown -R 1000:1000 /home/tester
for m in virtio_ring virtio virtio_mmio failover net_failover virtio_net; do insmod "/$m.ko"; done
ip link set lo up
ip link set eth0 up
ip addr add 10.0.2.15/24 dev eth0
dropbearkey -t ed25519 -f /run/host_key
echo RVP_TEST_GUEST_READY
exec dropbear -F -E -s -w -j -k -r /run/host_key -p 22
"""


def make_ramfs(folder, output, key, download):
    base, *ssh_pkgs = [p for p in packages(folder, False) if p.name.startswith("linux-lts-")] + list(
        packages(folder, download, "alpine-ssh.sha256")
    )
    with output.open("wb") as stream:
        with (folder / "base.cpio.gz").open("rb") as src:
            shutil.copyfileobj(src, stream)
        stream.write(b"\0" * (-stream.tell() % 4))
        cpio = Cpio(stream)
        for p in ssh_pkgs:
            with tarfile.open(p, "r:gz") as archive:
                for m in archive:
                    if not m.name.startswith(("usr/bin/", "usr/sbin/", "usr/lib/")):
                        continue
                    if m.issym():
                        cpio.add(m.name, m.linkname.encode(), stat.S_IFLNK | 0o777)
                    elif m.isfile():
                        cpio.add(m.name, archive.extractfile(m).read(), stat.S_IFREG | m.mode)
        with tarfile.open(base, "r:gz") as kernel:
            for m in kernel:
                name = Path(m.name).name
                if name in {k + ".ko.gz" for k in (
                    "virtio_ring", "virtio", "virtio_mmio", "failover", "net_failover", "virtio_net"
                )}:
                    cpio.add(name[:-3], gzip.decompress(kernel.extractfile(m).read()))
        cpio.add("init", INIT.encode(), stat.S_IFREG | 0o755)
        for name in ("home", "home/tester", "home/tester/.ssh"):
            cpio.add(name, mode=stat.S_IFDIR | (0o755 if name == "home" else 0o700))
        cpio.add("home/tester/.ssh/authorized_keys", key, stat.S_IFREG | 0o600)
        cpio.add("etc/shells", b"/bin/sh\n")
        cpio.add("etc/passwd", b"root:!:0:0:root:/:/bin/sh\ntester:x:1000:1000:lab:/home/tester:/bin/sh\n")
        cpio.add("etc/group", b"root:x:0:\ntester:x:1000:\n")
        cpio.add("etc/hosts", b"127.0.0.1 localhost\n")
        cpio.close()


def exercise(tmp, serial, vm, port, pub, probe_only):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        log = serial.read_text(encoding="utf-8", errors="replace")
        if "RVP_TEST_GUEST_READY" in log:
            break
        if vm.poll() is not None:
            raise RuntimeError("guest stopped")
        time.sleep(0.25)
    else:
        raise RuntimeError("guest timeout")
    host_key = re.search(r"(?m)^ssh-ed25519 [A-Za-z0-9+/=]+", log)
    if not host_key:
        raise RuntimeError("no matching public key on guest console")
    hosts = tmp / "known_hosts"
    config = tmp / "ssh_config"
    config.write_text(
        f'Host lab\n  HostName 127.0.0.1\n  User tester\n  IdentityFile "{tmp.as_posix()}/client"\n'
        f'  IdentitiesOnly yes\n  IdentityAgent none\n  UserKnownHostsFile "{hosts.as_posix()}"\n'
        '  GlobalKnownHostsFile none\n  UpdateHostKeys no\n', encoding="utf-8"
    )
    device = Device("VM-SSH", host="lab", port=port)

    def isolated(args, **kwargs):
        assert args[0] == "ssh"
        return execute(["ssh", "-F", str(config), *args[1:]], **kwargs)

    with patch.object(linux, "execute", new=isolated):
        prefix = f"[127.0.0.1]:{port} "
        hosts.write_text(prefix + " ".join(pub.decode().split()[:2]) + "\n", encoding="ascii")
        rejection = linux.call(device, "echo forbidden", 20)
        if (rejection.code != 255 or rejection.out or
                "host key verification failed" not in rejection.err.lower()):
            raise RuntimeError("unexpected wrong-key result " + rejection.err[-800:])
        print("Mismatched server identity rejected", flush=True)
        hosts.write_text(prefix + host_key.group() + "\n", encoding="ascii")
        info = linux.discover(device, tmp / "logs")
        assert info["arch"] == "riscv64" and info["detected"] == "qemu"
        print("Verified loopback SSH and Linux detection", info["arch"], info["compiler"], flush=True)
        if not probe_only:
            root = Path(".upstream")
            isa = Framework(root / ZH).instruction_plan("k1", "rv64i-I", tmp / "logs")
            names = [row["name"] for row in isa["instructions"]]
            result, params = linux.measure(device, info, PROFILES["quick"], root, tmp / "logs")
            tests, obs = assess(result, params, names)
            print("Linux", " ".join(t["id"] + "=" + t["status"] for t in tests), flush=True)
            if (not obs["finished"] or any(t["status"] in BAD | {"NOT_RUN"} for t in tests)
                    or tests[0]["status"] != "PASS"):
                raise RuntimeError(result.err[-400:] + result.out[-1800:])
        check = linux.call(device, 'id -u; find /tmp -name "rvperf.*" -print', 20)
        assert check.code == 0 and check.out.strip() == "1000", (check.out, check.err)
        print("Non-root execution and workspace cleanup verified", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--guest", type=Path, default=Path(".work/rvemu"))
    p.add_argument("--download", action="store_true", help="fetch missing Alpine SSH packages")
    p.add_argument("--probe-only", action="store_true")
    p.add_argument("--qemu", default=".work/act4/qemu-bin/qemu-system-riscv64.exe"
                   if os.name == "nt" else "qemu-system-riscv64")
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="rvperf-ssh-") as name:
        tmp = Path(name).resolve()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp / "client"),
                        "-C", "temporary-test"], check=True)
        pub = (tmp / "client.pub").read_bytes()
        image = tmp / "boot.cpio"
        serial = tmp / "console.txt"
        make_ramfs(args.guest, image, pub, args.download)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        command = [
            args.qemu, "-machine", "virt", "-cpu", "rv64,v=true", "-smp", "2", "-m", "768M",
            "-display", "none", "-no-reboot", "-monitor", "none", "-serial", "stdio",
            "-netdev", f"user,id=n,restrict=on,hostfwd=tcp:127.0.0.1:{port}-:22",
            "-device", "virtio-net-device,netdev=n", "-kernel", args.guest / "Image", "-initrd", image,
            "-append", "console=ttyS0 quiet loglevel=3 panic=1 rdinit=/init",
        ]
        with serial.open("wb") as console:
            vm = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=console, stderr=console)
            try:
                exercise(tmp, serial, vm, port, pub, args.probe_only)
            except Exception:
                print(serial.read_text(encoding="utf-8", errors="replace")[-1100:], file=sys.stderr)
                raise
            finally:
                vm.terminate()
                vm.wait(timeout=20)


if __name__ == "__main__":
    main()
