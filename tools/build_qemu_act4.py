"""Reproduce the optional RV64I simulation corpus without a host RISC-V compiler.

Only the 51 checked-in unprivileged tests are used. This small QEMU fixture derives the
needed header constants directly from qemu-RVI20U64.yaml. It does not replace ACT4/UDB
builds for physical targets. The final exact source, signature and ELF hashes must match.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import re
import shutil
import stat
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rvperf.common import Problem, execute, file_digest, git_id, write
from rvperf.guest import Cpio, guest
from rvperf.sources import ACT, ACT_REV, ZH
from rvperf.zhiyuan import _rows, _text

LOCK = Path(__file__).resolve().parents[1] / "rvperf/assets/qemu-rv64i.tsv"
MODIFY_SHA = "1051fc5c9044acbce52ecd1bb889f3658e0c2a3069fe2196fd868b64b01da6d5"
SAIL_SHA = "eb3add3370e4ab840396eb70894cc23893af77baa70723d204c1ecefffb6e307"
DUT = Path("config/qemu/qemu-RVI20U64")


def check(path, sha):
    if not path.is_file() or file_digest(path) != sha:
        raise Problem(f"Missing file or unexpected SHA-256: {path}")


def pack(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
    return base64.encodebytes(buf.getvalue()).decode("ascii")


def unpack(log, target, files):
    _, found, text = log.partition("RVPFILE\n")
    body, done, _ = text.partition("RVPDONE\n")
    if not found or not done:
        raise Problem("Guest failed, see the build log")
    data = base64.b64decode("".join(body.split()), validate=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for name in files:
            # Never extract an archive member to a path supplied by the guest.
            data = tar.extractfile("./" + name).read()
            write(target / name, data)


def config_header(path):
    """Subset needed by tests/env for the pinned, non-privileged I suite only."""
    text = path.read_text(encoding="utf-8")
    flags = [f"#define {x.upper()}_SUPPORTED 1" for x in re.findall(r"- { name: (\w+),", text)]
    flags += [f"#define UDB_{k} {v}" for k, v in re.findall(r"^  (\w+): (\d+)$", text, re.MULTILINE)]
    flags += ["#define UDB_MXLEN_64 1", "#define UDB_MTVEC_MODES_0 1", "#define UDB_MTVEC_MODES_1 1"]
    return ("\n".join(flags) + "\n").encode()


def compile_tests(act, sources, target, vm, final):
    files = {p.name: p.read_bytes() for p in (act / "tests/env").glob("*.h")}
    files["link.ld"] = (act / "config/qemu/qemu-rv64-max/link.ld").read_bytes()
    files["rvmodel_macros.h"] = (act / DUT / "rvmodel_macros.h").read_bytes()
    files["rvtest_config.h"] = config_header(act / DUT / "qemu-RVI20U64.yaml")
    commands = []
    names = []
    for src in sources:
        files[src.name] = src.read_bytes()
        march = re.search(r"^# MARCH: ([a-z0-9_]+)$", src.read_text(encoding="utf-8"), re.MULTILINE)
        if not march:
            raise Problem("Unexpected ACT4 MARCH")
        options = "-DSIGNATURE"
        if final:
            ref = src.stem + ".results"
            files[ref] = (target / ref).read_bytes()
            options = f"""-DRVTEST_SELFCHECK -DXLEN=64 '-DSIGNATURE_FILE="{ref}"'"""
        name = src.stem + (".elf" if final else ".sig.elf")
        names.append(name)
        # GCC otherwise embeds a different ccXXXXXX.o in the ELF string table on every run.
        flags = f"-static -no-pie -fno-pic -O0 -mcmodel=medany -nostdlib -I. -march={march[1]} -mabi=lp64"
        commands.append(f"gcc {flags} -DTEST_FLEN=0 {options} -c {src.name} -o rvtest00.o")
        commands.append(f"gcc {flags} -Tlink.ld -Wl,--no-warn-rwx-segments -Wl,--build-id=none "
                        f"rvtest00.o -o {name}")
    script = "set -eu\ncd /tmp\nbase64 -d <<'FILES' | tar xzf -\n" + pack(files) + "\nFILES\n"
    script += "\n".join(commands) + "\necho RVPFILE; tar czf - ./*.elf | base64; echo RVPDONE\n"
    proc = guest(vm, script, timeout=1200, addons=False)
    write(target / ("final.log" if final else "signature-elf.log"),
          proc.out.partition("RVPFILE")[0] + "\n" + proc.err)
    if proc.code:
        raise Problem(f"Guest compiler exit {proc.code}")
    unpack(proc.out, target, names)


def sail_guest(act, target, sources, resources, simulator):
    boot = resources / "initrd.gz"
    kernel = resources / "linux"
    check(boot, "8931fe75c6fefc90009f833afd6bb52d10e6f30d9723664eeee5f4258a7eabc3")
    check(kernel, "14159c607ad9762133db41e479dafecde1d6a5fe715a8d65d292a3262e4b6bed")
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        image = Path(tmp) / "sail-initrd"
        with image.open("wb") as out, boot.open("rb") as src:
            shutil.copyfileobj(src, out)
            out.write(b"\0" * (-out.tell() % 4))
            layer = Cpio(out)
            layer.add("actinit", b"""#!/bin/sh
export PATH=/usr/bin:/usr/sbin:/bin:/sbin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
cd /
/bin/sh /job.sh </dev/null
printf '\\nSAIL_END=%d\\n' "$?"
poweroff -f
""", stat.S_IFREG | 0o755)
            layer.add("sail", simulator.read_bytes(), stat.S_IFREG | 0o755)
            layer.add("sail.json", (act / DUT / "sail.json").read_bytes())
            script = "set -e\n/sail --version\n"
            for src in sources:
                binary = src.stem + ".sig.elf"
                layer.add(binary, (target / binary).read_bytes())
                script += (f"/sail --config /sail.json --test-signature=/{src.stem}.sig "
                           f"--signature-granularity 8 /{binary}\n")
            script += "echo RVPFILE; tar cf - ./*.sig | base64; echo RVPDONE\n"
            layer.add("job.sh", script.encode())
            layer.close()
        cmd = resources / "qemu-bin/qemu-system-x86_64.exe"
        if not cmd.is_file():
            cmd = shutil.which("qemu-system-x86_64")
        if not cmd:
            raise Problem("Missing qemu-system-x86_64")
        proc = execute([cmd, "-machine", "pc,accel=tcg", "-cpu", "max", "-smp", "2", "-m", "768M",
                        "-display", "none", "-vga", "none", "-monitor", "none", "-serial", "stdio",
                        "-nic", "none", "-no-reboot", "-kernel", kernel, "-initrd", image,
                        "-append", "console=ttyS0 quiet loglevel=3 panic=1 rdinit=/actinit nokaslr"],
                       timeout=1200)
    text = proc.out.replace("\r", "")
    before = text.partition("RVPFILE")[0]
    write(target / "reference.log", before + proc.err)
    if proc.code or "SAIL_END=0" not in text or before.count("TEST SIGRUN") != len(sources):
        raise Problem("Sail guest failed, see reference.log")
    unpack(text, target, [src.stem + ".sig" for src in sources])


def build(args):
    act = args.sources / ZH / ACT
    target = args.output.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if git_id(act) != ACT_REV:
        raise Problem("Run rvperf setup --act4 first")
    rows = list(_rows(_text(LOCK), 4))
    tests = [act / "tests/rv64i/I" / (name + ".S") for name, *_ in rows]
    for p, (_, sha, _, _) in zip(tests, rows):
        check(p, sha)
    modifier = act / "framework/src/act/sig_modify.py"
    check(modifier, MODIFY_SHA)
    simulator = args.reference / "sail-riscv-Linux-x86_64/bin/sail_riscv_sim"
    check(simulator, SAIL_SHA)

    print("1/3  Compiling RV64I signature producers", flush=True)
    compile_tests(act, tests, target, args.guest, False)
    print("2/3  Running Sail 0.13", flush=True)
    if sys.platform == "linux" and not args.sail_guest:
        for src in tests:
            result = execute([simulator, "--config", act / DUT / "sail.json",
                              f"--test-signature={target / (src.stem + '.sig')}", "--signature-granularity",
                              "8", target / (src.stem + ".sig.elf")], timeout=60)
            write(target / (src.stem + ".sail.log"), result.out + result.err)
            if result.code or "TEST SIGRUN" not in result.out:
                raise Problem(f"Sail failed for {src.name}")
    else:
        sail_guest(act, target, tests, args.reference, simulator)
    spec = importlib.util.spec_from_file_location("act4_sig_modify", modifier)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, _, sha, _ in rows:
        path = target / (name + ".sig")
        check(path, sha)
        module.process_signature_file(path, 64)
    print("3/3  Compiling self-checking ELFs", flush=True)
    compile_tests(act, tests, target, args.guest, True)
    for name, _, _, sha in rows:
        check(target / (name + ".elf"), sha)
    print(f"Verified {len(rows)} source/signature/ELF triples in {target}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sources", type=Path, default=Path(".upstream"))
    p.add_argument("--guest", type=Path, default=Path(".work/rvemu"))
    p.add_argument("--reference", type=Path, default=Path(".work/act4"))
    p.add_argument("--output", type=Path, default=Path(".work/act4"))
    p.add_argument("--sail-guest", action="store_true", help="Also isolate Sail on Linux")
    try:
        build(p.parse_args())
    except (Problem, OSError, ValueError) as exc:
        sys.exit(str(exc))
