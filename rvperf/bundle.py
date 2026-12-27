"""Create a standalone delivery ZIP from a sealed public report."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .artifacts import CHECKSUMS, PUBLIC_FILES, seal, verify
from .common import Problem, read_json, write
from .publish import _validate


def _check_links(path: Path):
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise Problem("打包路径不能经过符号链接或目录联接")


def _stage(directory: Path, stage: Path, pdf: Path | None):
    stage.mkdir()
    # Snapshot only the public allowlist. Verify the copy against the original
    # manifest before adding anything or generating a new delivery manifest.
    shutil.copyfile(directory / CHECKSUMS, stage / CHECKSUMS)
    for name in PUBLIC_FILES:
        shutil.copyfile(directory / name, stage / name)
    verify(stage, public=True)
    data = read_json(stage / "report.json")
    if not isinstance(data, dict):
        raise Problem("报告格式无效")
    _validate(data, directory.name)

    guide = (f"RISCV-Performance · {directory.name}\n\n"
             "解压后用浏览器打开 index.html 查看本批次报告。历史索引仅在原站点可用。\n"
             "report.md 为文字报告，report.json 为结构化结果，metrics.csv 可用表格软件打开。\n")
    if pdf is not None:
        if pdf.suffix.lower() != ".pdf" or not pdf.is_file():
            raise Problem("附件必须为 PDF 文件")
        with pdf.open("rb") as source:
            if source.read(5) != b"%PDF-":
                raise Problem("PDF 附件缺少有效文件头")
            source.seek(0)
            with (stage / "report.pdf").open("wb") as target:
                shutil.copyfileobj(source, target)
        guide += "report.pdf 为导出时附加的 PDF。\n"
    write(stage / "README.txt", guide + "可用 SHA256SUMS 核对以上文件和本说明的完整性。\n")
    seal(stage)


def check_output(output: Path) -> Path:
    """Catch an invalid delivery path before starting a potentially long board run."""
    _check_links(output)
    if output.suffix.lower() != ".zip" or output.exists():
        raise Problem("请指定尚不存在的 .zip 文件")
    destination = output.resolve()
    if any((p / CHECKSUMS).is_file() and (p / "report.json").is_file() for p in destination.parents):
        raise Problem("压缩包须保存在报告和证据批次目录之外")
    return destination


def bundle(directory: Path, output: Path, *, pdf: Path | None = None) -> Path:
    """Package one published batch and optionally one caller-supplied, trusted PDF."""
    _check_links(directory)
    if pdf is not None:
        _check_links(pdf)
    directory = directory.resolve()
    destination = check_output(output)
    verify(directory, public=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "files"
        _stage(directory, stage, pdf)
        names = PUBLIC_FILES | {CHECKSUMS, "README.txt"}
        if pdf is not None:
            names.add("report.pdf")
        archive = Path(tmp) / "report.zip"
        with ZipFile(archive, "w") as z:
            for name in sorted(names):
                # No local timestamps, paths or permissions from the host.
                entry = ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                entry.compress_type = ZIP_DEFLATED
                with (stage / name).open("rb") as source, z.open(entry, "w") as target:
                    shutil.copyfileobj(source, target)
        # Publish the complete file without replacing a concurrent writer's ZIP.
        if os.name == "nt":
            archive.rename(destination)
        else:
            os.link(archive, destination)
    return output
