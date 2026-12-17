"""ACT4's own runner + an isolated, temporary Zhiyuan registry for QEMU only."""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

from .common import Problem, digest, execute, file_digest, record, write
from .guest import emulator
from .sources import ACT_REV
from .zhiyuan import _rows, _text, read_tables

RUNNER_SHA = "ed5a869a1d76d8a854978081fcf2de6b4f8ab95e1046ddb7ed7267b6903bc712"


def _posix(path):
    value = path.resolve().as_posix()
    if os.name == "nt" and re.match(r"^[A-Za-z]:/", value):
        return "/" + value[0].lower() + value[2:]
    return value


def _input_set(framework, source: Path, logs: Path):
    """Check the exact trusted corpus before enabling the upstream QEMU semihosting exit."""
    lock = Path(__file__).parent / "assets/qemu-rv64i.tsv"
    rows = list(_rows(_text(lock), 4))
    if framework.act4 != ACT_REV or len(rows) != 51 or len({row[0] for row in rows}) != 51:
        raise Problem("模拟套件需要锁定版本的 ACT4 和 51 项自检清单")
    act = framework.root / "riscv-arch-test"
    if file_digest(act / "run_tests.py") != RUNNER_SHA:
        raise Problem("ACT4 运行器内容与验证版本不符")
    prepared = logs / "elfs"
    manifest = []
    for name, source_sha, sig_sha, binary_sha in rows:
        if not re.fullmatch(r"I-[a-z0-9]+-00", name):
            raise Problem("模拟清单包含意外名称")
        path = f"rv64i/I/{name}.elf"
        code = source / (name + ".elf")
        reference = source / (name + ".sig")
        original = act / "tests/rv64i/I" / (name + ".S")
        if not code.is_file() or not reference.is_file():
            raise Problem("缺少 ACT4 自检 ELF 或 Sail 签名，请先运行 tools/build_qemu_act4.py")
        body = code.read_bytes()
        if (digest(body) != binary_sha or file_digest(reference) != sig_sha
                or file_digest(original) != source_sha):
            raise Problem("模拟器输入与锁定的源程序、签名或自检 ELF 不一致")
        write(prepared / path, body)
        manifest.append(f"build\t{binary_sha}\t{path}\n")
    write(logs / "references.tsv", lock.read_bytes())
    write(logs / "elf-manifest.tsv", "".join(manifest))
    return prepared


def simulate(framework, device, logs):
    if device.transport != "qemu" or device.isa.mode != "simulator":
        raise Problem("模拟结果不能关联到实体平台")
    exe = emulator(device.guest_dir)
    if not exe:
        raise Problem("未找到 QEMU RISC-V 模拟器")
    out = (logs / "simulator").resolve()
    elfs = _input_set(framework, device.isa.simulator_dir, out)
    # All overlay paths and manifests stay with this run. No modifications to K1/K3/DP1000.
    write(out / "platforms.tsv", "qemu\tQEMU RVI20U64\tQEMU\ttools\t-\n")
    fields = ("qemu", "rv64i-I", "QEMU RV64I self-check", "-", "-", _posix(elfs),
              _posix(out / "elf-manifest.tsv"), "test-groups/rv64i-I/instruction-map.tsv",
              "test-groups/rv64i-I/not-applicable.tsv", "-", "-")
    write(out / "groups.tsv", "\t".join(fields) + "\n")
    pair = ["--platform", "qemu", "--group", "rv64i-I"]
    framework.invoke(out, "validate", *pair, registry=out, timeout=180)
    command = shlex.join([
        exe.as_posix(), "-display", "none", "-monitor", "none", "-serial", "stdio", "-nic", "none",
        "-semihosting", "-icount", "shift=1", "-machine", "virt",
        "-cpu", "rv64,zicsr=true,zifencei=true,zicntr=true,pmu-mask=0xfffffff8", "-bios",
    ])
    runner = framework.root / "riscv-arch-test/run_tests.py"
    proc = execute([sys.executable, "-I", "-X", "utf8", runner,
                    "--jobs", "1", "--timeout", device.isa.per_test,
                    "DUT_RUN_EXPECTED_ELFS=51 " + command, elfs],
                   timeout=device.isa.deadline, cwd=out)
    record(out, "act4", proc)
    summary = out / "summary.log"
    if not summary.is_file():
        raise Problem(f"ACT4 模拟器未产生结果，退出码 {proc.code}")
    # ACT4 serializes Windows path separators on Windows. Zhiyuan expects POSIX paths.
    normalized = out / "summary-posix.log"
    lines = []
    for line in _text(summary).splitlines():
        path, _, msg = line.partition(" ")
        lines.append(path.replace("\\", "/") + " " + msg)
    write(normalized, "\n".join(lines) + "\n")
    framework.invoke(out, "report", *pair, "--summary", normalized, "--output", out, registry=out, timeout=300)
    result = read_tables(out, mode="simulator", summary=normalized, exit_code=proc.code, verified=True)
    result["reference"] = "Sail 0.13 · qemu-RVI20U64"
    result["corpus_sha256"] = file_digest(out / "references.tsv")
    version = execute([exe, "--version"])
    match = re.search(r"version ([0-9.]+)", version.out)
    if match:
        result["qemu_version"] = match[1]
    return result
