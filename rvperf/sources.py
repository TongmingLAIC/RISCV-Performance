"""Pinned source checkouts. Setup is explicit, with no downloads during a test."""

from __future__ import annotations

import io
import re
import tarfile
import tempfile
from pathlib import Path

from .common import Problem, digest, execute, git_id

ZH = "zhiyuan-testing-framework"
ACT = "Zhiyuan_RV_ISA_Testing/riscv-arch-test"
REPOS = {
    ZH: ("https://gitee.com/dongshan-community/zhiyuan-testing-framework.git",
         "e69d0cb4428763e4e2b017ee8e99fde563961f83"),
    "coremark": ("https://github.com/eembc/coremark.git", "96a71e474305e2ba177bcc5427a46f5429582bc8"),
    "stream": ("https://github.com/jeffhammond/STREAM.git", "6703f7504a38a8da96b353cadafa64d3c2d7a2d3"),
    "lmbench": ("https://github.com/intel/lmbench.git", "106eafd753226d10bfe5b542392bce44c06f3adb"),
}
ACT_REV = "e12261e166d8701f1c195ffded6fb201909bf12c"
# Same RV64 development package as tools/alpine-rv64.sha256. Used only when
# explicitly placed alongside the benchmark sources. No libraries are installed.
TIRPC_APK = "libtirpc-dev-1.3.5-r0.apk"
TIRPC_SHA256 = "bcd237e6bab375956c73720f15df97acf22a1951ef581ad21c1cca9c92172587"
FILES = {
    "coremark": (
        ["core_list_join.c", "core_main.c", "core_matrix.c", "core_state.c", "core_util.c", "coremark.h",
         "posix/core_portme.c", "posix/core_portme.h", "posix/core_portme_posix_overrides.h"],
        "c01d16e59551902e7c6368d5c7d924ec209082f4f22791fac2211e8ec26685e5",
    ),
    "stream": (["stream.c"], "c388924eb140fda95f534cdb808ae7f1f8ebb18da41d8aec1b512a3c8d303c9b"),
    "lmbench": (
        ["src/" + f for f in (
            "lat_syscall.c", "lib_timing.c", "lib_sched.c", "lib_stats.c", "lib_debug.c",
            "bench.h", "stats.h", "timing.h", "lib_debug.h", "lib_tcp.h", "lib_udp.h",
            "lib_unix.h", "lib_mem.h", "getopt.c",
        )],
        "c3d5f25304c13dc44f5d9c65701d85725a9f07775f99651b37b77b8585a8cb4d",
    ),
}


def tirpc_headers(root: Path):
    """Read only the pinned headers needed to compile lmbench's lat_syscall."""
    path = root / TIRPC_APK
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise Problem("无效的 libtirpc 头文件包")
    blob = path.read_bytes()
    if digest(blob) != TIRPC_SHA256:
        raise Problem("libtirpc 头文件包校验失败，未发送到设备")
    headers = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for item in archive:
            match = re.fullmatch(r"usr/include/tirpc/(netconfig\.h|rpc/[a-z0-9_]+\.h)", item.name)
            if match and item.isfile():
                headers[match[1]] = archive.extractfile(item).read().decode("utf-8")
    if not {"netconfig.h", "rpc/rpc.h"} <= headers.keys():
        raise Problem("libtirpc 开发头文件不完整")
    return headers


def _git(folder, *args):
    result = execute(["git", "-C", folder, "-c", "core.autocrlf=false", *args], timeout=600)
    if result.code:
        raise Problem(f"Git 操作失败 ({result.code}) {result.err[-500:]}")


def setup(root: Path, act4=False, benchmarks=True):
    root.mkdir(parents=True, exist_ok=True)
    for name, (url, revision) in REPOS.items():
        if not benchmarks and name != ZH:
            continue
        folder = root / name
        if not folder.exists():
            print(f"获取 {name} @ {revision[:10]}", flush=True)
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                fresh = Path(tmp) / name
                fresh.mkdir()
                _git(fresh, "init", "--quiet")
                _git(fresh, "config", "core.autocrlf", "false")
                _git(fresh, "remote", "add", "origin", url)
                _git(fresh, "fetch", "--depth=1", "origin", revision)
                _git(fresh, "checkout", "--detach", revision)
                fresh.rename(folder)
        if git_id(folder) != revision:
            raise Problem(f"{name} 与锁定版本不同，保留已有目录。请另选 --sources。")
        if name == ZH and act4:
            if not (folder / ACT / ".git").exists():
                _git(folder, "submodule", "update", "--init", "--depth=1", "--", ACT)
            if git_id(folder / ACT) != ACT_REV:
                raise Problem("ACT4 子模块与锁定版本不同")
        if name in FILES and not benchmark_files(root, name):
            raise Problem(f"{name} 缺少源文件")
        print(f"{name}  {revision}")


def benchmark_files(root: Path, name: str) -> dict[str, str]:
    """Only ship the reviewed bytes to a target. No external build scripts are executed."""
    files, expected = FILES[name]
    folder = root / name
    if not folder.is_dir():
        return {}
    try:
        content = {f: (folder / f).read_bytes().replace(b"\r\n", b"\n") for f in files}
    except OSError as exc:
        raise Problem(f"缺少 {name} 必需文件") from exc
    if digest(b"".join(content.values())) != expected:
        raise Problem(f"{name} 源码校验失败，未发送到设备")
    return {f: blob.decode("utf-8") for f, blob in content.items()}
