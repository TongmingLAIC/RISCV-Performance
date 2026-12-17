"""Publish only rendered artifacts. Raw stdout, source payloads and lab credentials stay private."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from .artifacts import controller_lock, seal, verify
from .common import Problem, dumps, read_json, write
from .report import csv_report, history, html_report, markdown_report

TOKEN = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}")
MARKER = ".rvperf-site"


def separate(site: Path, runs: Path):
    s, r = site.resolve(), runs.resolve()
    if s.is_relative_to(r) or r.is_relative_to(s):
        raise Problem("发布目录与原始证据目录必须相互独立")
    if s.exists() and not (s / MARKER).is_file() and any(s.iterdir()):
        raise Problem("发布目录非空且不属于 rvperf，请选择独立目录")
    if (s / "runs").is_symlink():
        raise Problem("站点 runs 不能为符号链接")


def _validate(data, token):
    if (not TOKEN.fullmatch(token) or data.get("schema") != "rvperf.v1" or data.get("id") != token
            or not data.get("devices")):
        raise Problem("批次 ID 或报告格式无效")


def _index(site: Path):
    items = []
    for directory in (site / "runs").iterdir():
        if not TOKEN.fullmatch(directory.name) or not directory.is_dir() or directory.is_symlink():
            continue
        verify(directory, public=True)
        data = read_json(directory / "report.json")
        _validate(data, directory.name)
        items.append({k: data[k] for k in ("id", "started", "finished", "profile")} | {
            "devices": [{k: board[k] for k in ("id", "kind", "status")} for board in data["devices"]]
        })
    items.sort(key=lambda item: item["id"], reverse=True)
    write(site / "catalog.json", dumps(items))
    write(site / "index.html", history(items))
    for file in ("catalog.json", "index.html"):
        (site / file).chmod(0o644)


def publish(archive: Path, site: Path) -> Path:
    verify(archive)
    data = read_json(archive / "report.json")
    _validate(data, archive.name)
    separate(site, archive.parent)
    site.mkdir(parents=True, exist_ok=True)
    if not (site / MARKER).exists():
        write(site / MARKER, "rvperf.v1\n")
    folder = site / "runs"
    folder.mkdir(exist_ok=True)
    destination = folder / archive.name
    with controller_lock(site):
        if destination.exists():
            if destination.is_symlink():
                raise Problem("不允许将报告写入符号链接")
            verify(destination, public=True)
            if read_json(destination / "report.json") != data:
                raise Problem("已有同名的不同批次，原报告已保留")
        else:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                release = Path(tmp) / "bundle"
                write(release / "report.json", dumps(data))
                write(release / "index.html", html_report(data))
                write(release / "report.md", markdown_report(data))
                write(release / "metrics.csv", csv_report(data))
                seal(release)
                verify(release, public=True)
                for path in release.iterdir():
                    path.chmod(0o644)
                release.rename(destination)
        _index(site)
    return destination / "index.html"
