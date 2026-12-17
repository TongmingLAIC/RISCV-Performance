"""Integrity checks for the private execution archive and the public release bundle."""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from pathlib import Path

from .common import Problem, file_digest, write

PUBLIC_FILES = {"index.html", "report.md", "report.json", "metrics.csv"}
CHECKSUMS = "SHA256SUMS"


@contextmanager
def controller_lock(directory: Path):
    """Keep two controllers using the same output area from interleaving device workloads."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ".rvperf.lock"
    with path.open("a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt
                if f.tell() == 0:
                    f.write(b"1")
                    f.flush()
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Problem("另一批任务正使用此目录") from exc
        yield


def _files(root: Path):
    found = set()
    for item in root.rglob("*"):
        if item.is_symlink():
            raise Problem("证据目录含符号链接")
        if item.is_file() and item != root / CHECKSUMS:
            relative = item.relative_to(root).as_posix()
            if any(ch in relative for ch in "\r\n\\"):
                raise Problem("证据文件名不能写入校验清单")
            found.add(relative)
    return found


def seal(root: Path):
    files = _files(root)
    body = "".join(f"{file_digest(root / f)}  {f}\n" for f in sorted(files))
    write(root / CHECKSUMS, body)
    return file_digest(root / CHECKSUMS)


def verify(root: Path, *, public=False):
    checksum = root / CHECKSUMS
    if not checksum.is_file() or checksum.is_symlink():
        raise Problem(f"{root} 缺少校验清单")
    found = _files(root)
    if public and found != PUBLIC_FILES:
        raise Problem("公开报告包含未知文件或缺少必要文件")
    expected = {}
    for line in checksum.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  (.+)", line)
        if not match or match[2] in expected:
            raise Problem("校验清单格式错误或路径重复")
        expected[match[2]] = match[1]
    if not expected or expected.keys() != found:
        raise Problem("文件清单不一致，存在新增或丢失的文件")
    for name, sha in expected.items():
        if file_digest(root / name) != sha:
            raise Problem(f"文件校验失败 {name}")
    return len(expected)
