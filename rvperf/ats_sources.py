"""Keep the Zhiyuan ATS checkout separate from the master/ACT4 toolchain."""

from __future__ import annotations

import stat
import tempfile
from pathlib import Path

from .common import Problem, digest, file_digest, git_id
from .sources import REPOS, ZH, _git

ZH_REV = "6f213f3388f53a550c29eeaa6d51c20e7b592db1"
ATS_REV = "71772632b209242489d89809423774a3ca32607a"
_CHECKOUT = "zhiyuan-ats"
_ISA = "Zhiyuan_RV_ISA_Testing"
_ATS = "XUANTIE-RV/damo-rv-ats"
_TOOLS = ("tools/damo-rv-ats", "tools/damo-rv-ats-report.py", "XUANTIE-RV/platforms/k1/run-ats.sh")
# Exact LF files from the above commits. Include Damo directories and *all* Damo
# files, since make, the suite discovery code and the runner use wildcards.
_SHA256 = "bd4aa4897d3ca669022df5bdfb18176ced5b7c6f09f226cb2c7988e6c14fbbcb"


def _is_dir(path: Path) -> bool:
    st = path.lstat()
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise Problem("ATS 源码目录不允许包含重解析点")
    if stat.S_ISDIR(st.st_mode):
        return True
    if not stat.S_ISREG(st.st_mode):
        raise Problem("ATS 源码目录不允许包含链接或特殊文件")
    return False


def _check(isa: Path) -> dict[str, list[str]]:
    source = isa / _ATS
    items = {}
    # Check the parent components too, without traversing unrelated submodules.
    for folder in (isa.parent, isa, isa / "tools", isa / "XUANTIE-RV",
                   isa / "XUANTIE-RV/platforms", isa / "XUANTIE-RV/platforms/k1", source):
        if not _is_dir(folder):
            raise Problem("ATS 源码目录结构不正确")
    for name in _TOOLS:
        path = isa / name
        if _is_dir(path):
            raise Problem("ATS 运行脚本类型不正确")
        items[name] = file_digest(path)
    expected: dict[str, list[str]] = {}
    pending = [source]
    while pending:
        for path in pending.pop().iterdir():
            if path == source / ".git":
                continue
            name = path.relative_to(isa).as_posix()
            if "\n" in name or "\r" in name:
                raise Problem("ATS 文件名无效")
            if _is_dir(path):
                items[name] = "dir"
                pending.append(path)
            else:
                items[name] = file_digest(path)
                if path.suffix == ".cpp":
                    expected.setdefault(path.parent.name, []).append(path.stem)
    manifest = "".join(f"{items[name]}  {name}\n" for name in sorted(items))
    if digest(manifest.encode()) != _SHA256:
        raise Problem("智远脚本或 Damo 源码校验失败，请使用原始 LF 检出并将构建产物放在独立目录")
    return {suite: sorted(cases) for suite, cases in sorted(expected.items())}


def inventory(root: Path) -> tuple[Path, dict[str, list[str]]]:
    """Fail closed before building or executing any files in the checkout."""
    isa = root / _CHECKOUT / _ISA
    if git_id(isa.parent) != ZH_REV or git_id(isa / _ATS) != ATS_REV:
        raise Problem("缺少锁定版本的智远 ATS 源码或向量子模块，请先在独立源码目录准备环境")
    try:
        return isa, _check(isa)
    except OSError as exc:
        raise Problem("智远 ATS 必需文件缺失或不可读") from exc


def setup(root: Path) -> None:
    """Install once, validate existing files without modifying them on later runs."""
    root.mkdir(parents=True, exist_ok=True)
    target = root / _CHECKOUT
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            fresh = Path(tmp) / _CHECKOUT
            fresh.mkdir()
            _git(fresh, "init", "--quiet")
            _git(fresh, "config", "core.autocrlf", "false")
            _git(fresh, "remote", "add", "origin", REPOS[ZH][0])
            _git(fresh, "fetch", "--depth=1", "--no-tags", "origin", ZH_REV)
            _git(fresh, "checkout", "--detach", ZH_REV)
            _git(fresh, "submodule", "update", "--init", "--depth=1", "--", f"{_ISA}/{_ATS}")
            _git(fresh / _ISA / _ATS, "config", "core.autocrlf", "false")
            inventory(Path(tmp))
            fresh.rename(target)
    _, suites = inventory(root)
    print(f"智远 {ZH_REV} · Damo {ATS_REV} · {len(suites)} 个套件，{sum(map(len, suites.values()))} 个用例")
