"""Build pinned Damo Linux ELFs outside the source tree, using the suite Makefile flags."""
from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import tempfile
from pathlib import Path

from .ats_sources import ATS_REV
from .ats_toolchain import verify
from .common import Problem, digest, dumps, execute, file_digest, write


def _command(args, cwd, timeout=180):
    proc = execute(args, cwd=cwd, timeout=timeout)
    if proc.code:
        raise Problem(f"ATS 编译失败 ({proc.code}) {proc.err[-1500:]}")
    return proc.out


def _compiler(toolchain: Path | None):
    if toolchain is None:
        exe = shutil.which("riscv64-linux-gnu-g++") or shutil.which("riscv64-unknown-linux-gnu-g++")
        if not exe:
            raise Problem("未找到 RV64 Linux G++。Windows 可先运行 tools/prepare_ats.py 准备 Clang。")
        return Path(exe), None, "GCC " + _command([exe, "-dumpfullversion", "-dumpversion"], None).strip()
    if os.name == "nt":
        verify(toolchain)
    root = toolchain.resolve()
    exe = root / "ziglang" / ("zig.exe" if os.name == "nt" else "zig")
    version = _command([exe, "clang", "--version"], None).splitlines()
    if not version or not re.match(r"clang version [0-9.]+ ", version[0]):
        raise Problem("无法识别 ATS Clang 工具链")
    return exe, root, "Clang " + version[0].split()[2]


def _build(src, elf, compiler):
    exe, root, _ = compiler
    # Use the exact -march for each suite, including zvknhb for zvknh.
    make = (src.parent / "Makefile").read_text(encoding="utf-8")
    flags = re.search(r"^CXXFLAGS := (.*)$", make, re.MULTILINE)[1].replace("${abi}", "lp64d").split()
    with tempfile.TemporaryDirectory(dir=elf.parent) as tmp:
        obj, out = Path(tmp) / "case.o", Path(tmp) / "case.elf"
        if root is None:
            _command([exe, *flags, "-Wl,--gc-sections", "-s", "-o", out, src.name], src.parent)
        else:
            usr = root / "sysroot/usr"
            inc = usr / "riscv64-linux-gnu/include"
            lib = usr / "riscv64-linux-gnu/lib"
            gcc = usr / "lib/gcc-cross/riscv64-linux-gnu/14"
            _command([exe, "clang", "--target=riscv64-linux-gnu", "-nostdinc",
                      "-isystem", inc / "c++/14", "-isystem", inc / "c++/14/riscv64-linux-gnu",
                      "-isystem", root / "ziglang/lib/include", "-isystem", inc, "-D_GNU_SOURCE",
                      "-Wno-c++20-designator", *flags, "-c", src.name, "-o", obj], src.parent)
            _command([exe, "ld.lld", "-m", "elf64lriscv", "--gc-sections", "-s", "-static", "-o", out,
                      lib / "crt1.o", lib / "crti.o", gcc / "crtbeginT.o", obj,
                      "-L" + str(gcc), "-L" + str(lib), "--start-group", "-lstdc++", "-lm", "-lgcc",
                      "-lgcc_eh", "-lc", "-latomic", "--end-group", gcc / "crtend.o", lib / "crtn.o"], src.parent)
        with out.open("rb") as f:
            header = f.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:] != b"\xf3\0":
            raise Problem("编译产物不是 RV64 ELF")
        out.replace(elf)


def build(isa, expected, toolchain, cache, jobs):
    if not 1 <= jobs <= 12:
        raise Problem("ATS 并行编译数须为 1–12")
    compiler = _compiler(toolchain)
    fingerprint = {"damo": ATS_REV, "compiler": compiler[2], "compiler_hash": file_digest(compiler[0]),
                   "recipe": file_digest(Path(__file__))}
    folder = cache.resolve() / digest(dumps(fingerprint).encode())[:20]
    src = isa.resolve() / "XUANTIE-RV/damo-rv-ats"
    tasks = [(s, name) for s, names in expected.items() for name in names]
    for suite in expected:
        (folder / suite).mkdir(parents=True, exist_ok=True)

    def one(pair):
        suite, name = pair
        relative = f"{suite}/{name}.elf"
        elf = folder / relative
        check = elf.with_suffix(".sha256")
        if elf.is_symlink() or check.is_symlink():
            raise Problem("编译缓存不能是链接")
        if not (elf.is_file() and check.is_file() and
                check.read_text(encoding="ascii").strip() == file_digest(elf)):
            _build(src / suite / (name + ".cpp"), elf, compiler)
            write(check, file_digest(elf) + "\n")
        return relative, file_digest(elf)

    print(f"ATS · {compiler[2]} · {len(tasks)} 个 ELF", flush=True)
    hashes = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = [pool.submit(one, pair) for pair in tasks]
        try:
            for f in concurrent.futures.as_completed(pending):
                key, sha = f.result()
                hashes[key] = sha
                if len(hashes) % 20 == 0 or len(hashes) == len(tasks):
                    print(f"  构建及校验 {len(hashes)}/{len(tasks)}", flush=True)
        except BaseException:
            for f in pending:
                f.cancel()
            raise
    return folder, fingerprint, dict(sorted(hashes.items()))
