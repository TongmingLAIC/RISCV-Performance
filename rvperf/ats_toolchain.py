"""Verify or explicitly bootstrap the Windows x64 Clang + LLD toolchain for ATS."""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PureWindowsPath

POOL = "https://deb.debian.org/debian/pool/main/"
DEBS = {
    "c/cross-toolchain-base/libc6-dev-riscv64-cross_2.41-11cross1_all.deb":
        "b76e06ca31dba05b94f0b648c4896c0e74bf6c50dc35a2fe4328fd7971dc802f",
    "c/cross-toolchain-base/linux-libc-dev-riscv64-cross_6.12.38-1cross1_all.deb":
        "e8683a94aad15e044efdd862e6da7e417e80747a6636bd8d19011dc220b9e825",
    "g/gcc-14-cross/libstdc++-14-dev-riscv64-cross_14.2.0-19cross1_all.deb":
        "20f2ef235ba797f0b8cb26efb4cd68ca542f07d99e48aa4c83728122e750a92e",
    "g/gcc-14-cross/libgcc-14-dev-riscv64-cross_14.2.0-19cross1_all.deb":
        "f7e759ee96231bc83e98c0f5a7a70460cabf08399a1eac23ab17f08288ff4b17",
}
BINARIES = {
    "ziglang/zig.exe": "1ddf230367e07738c4a769eae66c1db7469e37bd520e81c86356453d0db2b9fd",
    "gnumake-bin/bin/make.exe": "71f223ea9247c49a5d96cdb0ddbcd20d1ae6b22822d8132ffc3c9887822d6b9e",
}
TREES = {
    "ziglang/lib/include": "39c05cd86f225be34311f9395b573a33cebf12d27544f91c2c8e96559cff1ec1",
    "sysroot": "3e90b1bc655dc80fbe5961eab50d59cc3e13abce1e796a121b876a08eb836e18",
}


def _directory(path: Path) -> bool:
    st = path.lstat()
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"工具链含重解析点 {path}")
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        raise ValueError(f"工具链含链接或特殊文件 {path}")
    return stat.S_ISDIR(st.st_mode)


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def _tree_sha(root: Path) -> str:
    files = {}
    pending = [root]
    while pending:
        for item in pending.pop().iterdir():
            if _directory(item):
                pending.append(item)
            else:
                files[item.relative_to(root).as_posix()] = _sha(item)
    manifest = "".join(f"{files[p]}  {p}\n" for p in sorted(files))
    return hashlib.sha256(manifest.encode()).hexdigest()


def verify(root: Path) -> None:
    for relative, expected in {**BINARIES, **TREES}.items():
        path = root / relative
        for parent in Path(relative).parents:
            if not _directory(root / parent):
                raise ValueError(f"缺少工具目录 {root / parent}")
        if _directory(path) != (relative in TREES):
            raise ValueError(f"文件类型错误 {path}")
        actual = _tree_sha(path) if relative in TREES else _sha(path)
        if expected != actual:
            raise ValueError(f"工具链 SHA-256 不匹配 {path}")


def _data_tar(deb: Path) -> bytes:
    """Read a short-name System V ar member, including the even-byte padding."""
    with deb.open("rb") as stream:
        if stream.read(8) != b"!<arch>\n":
            raise ValueError(f"无效的 Debian 包 {deb.name}")
        while header := stream.read(60):
            if len(header) != 60 or header[-2:] != b"`\n":
                raise ValueError(f"损坏的 ar 包头 {deb.name}")
            size = int(header[48:58])
            if size < 0 or stream.tell() + size > deb.stat().st_size:
                raise ValueError(f"无效的 ar 成员大小 {deb.name}")
            if header[:16].rstrip(b" /").startswith(b"data.tar."):
                return stream.read(size)
            stream.seek(size + size % 2, 1)
    raise ValueError(f"缺少 data.tar {deb.name}")


def _extract(deb: Path, root: Path) -> None:
    # Eight Linux netfilter headers differ only in case. Reproduce the Windows
    # checkout on any volume: keep the first spelling and last member's bytes.
    names = {}
    with tarfile.open(fileobj=io.BytesIO(_data_tar(deb)), mode="r:*") as archive:
        for entry in archive:
            if not entry.isfile() or not entry.name.startswith(
                ("./usr/riscv64-linux-gnu/", "./usr/lib/gcc-cross/riscv64-linux-gnu/")
            ):
                continue
            parts = entry.name[2:].split("/")
            if any(not re.fullmatch(r"[a-zA-Z0-9_.+-]+", s) or s.endswith(".")
                   or PureWindowsPath(s).is_reserved() for s in parts):
                raise ValueError(f"不安全的包路径 {entry.name}")
            path = names.setdefault(entry.name.casefold(), root.joinpath(*parts))
            if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
                raise ValueError(f"越界的包路径 {entry.name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(entry) as src, path.open("wb") as dest:
                shutil.copyfileobj(src, dest)


def _install(stage: Path) -> None:
    if os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise ValueError("此工具链仅支持 Windows x64，Linux 可直接使用 riscv64-linux-gnu-g++")
    for package, dest in (("ziglang==0.14.1", stage), ("gnumake==4.4.1", stage / "gnumake-bin")):
        subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--disable-pip-version-check",
                        "--only-binary=:all:", "--target", str(dest), package], check=True, timeout=600)
    for relative, expected in DEBS.items():
        deb = stage / Path(relative).name
        print(f"获取 {deb.name}", flush=True)
        with urllib.request.urlopen(POOL + relative, timeout=120) as src, deb.open("xb") as dest:
            shutil.copyfileobj(src, dest)
        if _sha(deb) != expected:
            raise ValueError(f"Debian 包 SHA-256 不匹配 {deb.name}")
        _extract(deb, stage / "sysroot")


def prepare(root: Path, download: bool = False) -> None:
    if root.exists() or root.is_symlink():
        verify(root)
        return
    if not download:
        raise ValueError(f"工具目录 {root} 不存在，首次准备请加 --download")
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "toolchain"
        stage.mkdir()
        _install(stage)
        verify(stage)
        stage.rename(root)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path(".work/ats-compiler"))
    parser.add_argument("--download", action="store_true", help="仅当目录不存在时下载并安装到指定目录")
    args = parser.parse_args()
    try:
        prepare(args.dir, args.download)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"ATS 工具链准备失败 · {exc}\n已有目录保留。可用 --dir 指定新目录并加 --download。\n")
    print(f"ATS SHA-256 校验通过 · Clang/LLD、GNU Make、RV64 头文件及静态库 · {args.dir}")


if __name__ == "__main__":
    main()
