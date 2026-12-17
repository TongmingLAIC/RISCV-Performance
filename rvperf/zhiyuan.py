"""Adapter for Zhiyuan_RV_ISA_Testing/tools/isa-test and its evidence format."""

from __future__ import annotations

import os
import re
import shutil
from collections import Counter
from pathlib import Path

from .common import Problem, Process, checked_name, execute, file_digest, git_id, record, write
from .config import ISA

STATUSES = ("PASS", "NOT_RUN", "UNKNOWN", "INFRA_ERROR", "TIMEOUT", "FAIL")
INSTR_FILE = "instruction-results.tsv"
ELF_FILE = "elf-instruction-results.tsv"


def _rows(text, size):
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != size:
            raise Problem("智远 TSV 列数与接口不符")
        yield fields


def _text(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise Problem(f"智远证据文件缺失或过大 {path.name}")
    return path.read_text(encoding="utf-8-sig")


def _checked_elf(path):
    if not re.fullmatch(r"[\w.+/-]+\.elf", path, re.ASCII) or any(
        p in ("", ".", "..") for p in path.split("/")
    ):
        raise Problem("无效的 ELF 相对路径")
    return path


def _keyvals(path):
    result = {}
    for line in _text(path).splitlines():
        key, eq, value = line.partition("=")
        if not key or not eq or key in result:
            raise Problem("智远选择参数重复或缺少字段")
        result[key] = value
    return result


def _snapshot(folder, names, dest):
    """Read only the files used by this adapter and retain their exact bytes privately."""
    for name in sorted(names):
        src = folder / name
        if (src.is_symlink() or not src.is_file() or not src.resolve().is_relative_to(folder.resolve())
                or src.stat().st_size > 32 * 1024 * 1024):
            raise Problem("智远证据文件缺失、超出目录或过大")
        write(dest / name, src.read_bytes())


def _verified_files(folder, required):
    checksum_path = folder / "SHA256SUMS"
    if not checksum_path.exists():
        return False
    found = set()
    for line in _text(checksum_path).splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](?:\./)?(.+)", line)
        if not match:
            raise Problem("智远校验清单格式错误")
        checksum, name = match.groups()
        if name not in required:
            continue
        path = (folder / name).resolve()
        if (name in found or not path.is_relative_to(folder.resolve()) or not path.is_file()
                or file_digest(path) != checksum):
            raise Problem("智远证据哈希不匹配")
        found.add(name)
    if required - found:
        raise Problem("智远校验清单未覆盖所用结果文件")
    return True


def _counts(statuses):
    return dict(Counter(statuses))


def _summary(text):
    """Reject duplicate ELF records and ambiguous PASS messages before accepting official tables."""
    parsed = {}
    for line in text.splitlines():
        parts = line.split(maxsplit=1)
        if not parts or not parts[0].endswith(".log"):
            continue
        name = _checked_elf(parts[0].removeprefix("./")[:-4] + ".elf")
        if name in parsed:
            raise Problem("同一 ELF 在 summary.log 中出现多次")
        msg = parts[1].strip() if len(parts) == 2 else ""
        if "RVCP-SUMMARY: TEST PASSED" in msg:
            match = re.fullmatch(r'RVCP-SUMMARY: TEST PASSED(?: - Test File "([^"]+)")?', msg)
            if not match or (match[1] and match[1] not in (Path(name).name, Path(name).stem + ".S")):
                raise Problem("summary.log 中出现含糊的 PASS 记录")
            status = "PASS"
        elif re.search(r"RVCP-SUMMARY: TEST (FAILED|SIGRUN)", msg):
            status = "FAIL"
        elif msg.startswith("TIMEOUT") or "RVCP-SUMMARY: TEST TIMEOUT" in msg:
            status = "TIMEOUT"
        elif "INFRA_ERROR" in msg:
            status = "INFRA_ERROR"
        else:
            status = "UNKNOWN"
        parsed[name] = status
    return parsed


def read_tables(folder: Path, *, mode: str, summary: Path | None = None, selected=None,
                exit_code=0, verified=False) -> dict:
    """Retain official instruction and ELF denominators separately, including selection gaps."""
    rows = {}
    mapping = {}
    elf_results = {}
    builds = set()
    failed_elfs = set()
    if (folder / "build-failures.tsv").exists():
        for _, _, ins, path, _ in _rows(_text(folder / "build-failures.tsv"), 5):
            builds.add(checked_name(ins, "instruction"))
            if path != "-":
                failed_elfs.add(_checked_elf(path))
    for ins, state, _ in _rows(_text(folder / INSTR_FILE), 3):
        checked_name(ins, "instruction")
        if ins in rows or state not in (*STATUSES, "N/A"):
            raise Problem("指令结果存在重复项或未知状态")
        rows[ins] = state
        mapping[ins] = []
    for index, suite, path, targets, state in _rows(_text(folder / ELF_FILE), 5):
        _checked_elf(path)
        checked_name(suite, "suite")
        if index != str(len(elf_results) + 1) or path in elf_results or state not in STATUSES:
            raise Problem("ELF 结果存在重复项或未知状态")
        elf_results[path] = state
        for ins in targets.split(", "):
            if ins not in rows or rows[ins] == "N/A" or path in mapping[ins]:
                raise Problem("ELF 表与指令表不匹配")
            mapping[ins].append(path)
    if not rows:
        raise Problem("指令表为空")
    if builds - rows.keys() or failed_elfs - elf_results.keys():
        raise Problem("构建失败清单含计划外目标")
    actual = _summary(_text(summary)) if summary else {}
    if set(actual) - set(elf_results):
        raise Problem("summary.log 含计划外 ELF")
    if selected is None:
        selected = set(elf_results)
    if selected - set(elf_results) or set(actual) - selected:
        raise Problem("智远结果超出所选测试范围")
    for path, state in elf_results.items():
        expected = "FAIL" if path in failed_elfs else actual.get(path, "NOT_RUN")
        if state != expected:
            raise Problem("ELF 表与 summary.log 或构建失败清单不一致")
    for ins, paths in mapping.items():
        if ins in builds:
            expected = "FAIL"
        elif paths:
            expected = max((elf_results[path] for path in paths), key=STATUSES.index)
        else:
            expected = "N/A"
        if rows[ins] != expected:
            raise Problem("指令状态与关联 ELF 不一致")
    if mode in ("offline", "plan") and actual:
        raise Problem("离线计划包含运行结果，拒绝混用")
    states = {elf_results[path] for path in selected}
    if builds or "FAIL" in states:
        status = "FAIL"
    elif "TIMEOUT" in states or exit_code == 124:
        status = "TIMEOUT"
    elif exit_code or states & {"UNKNOWN", "INFRA_ERROR"}:
        status = "ERROR"
    elif mode in ("plan", "offline"):
        status = "NOT_RUN"
    elif not selected or "NOT_RUN" in states or len(selected) != len(elf_results):
        status = "PARTIAL"
    else:
        status = "PASS"
    return {
        "status": status, "source": mode, "verified": verified,
        "elf_counts": _counts(elf_results.values()), "instruction_counts": _counts(rows.values()),
        "selected": len(selected), "recorded": len(actual), "build_failed": len(builds),
        "instructions": [{"name": key, "status": value, "elfs": mapping[key]} for key, value in rows.items()],
        "elfs": elf_results,
    }


def _bash():
    if os.name == "nt":
        for top in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
            root = Path(os.getenv(top, "C:/Program Files"))
            for path in (root / "Git/bin/bash.exe", root / "Programs/Git/bin/bash.exe"):
                if path.is_file():
                    return str(path)
    return shutil.which("bash") or "bash"


class Framework:
    def __init__(self, path: Path):
        root = path.resolve()
        self.root = root / "Zhiyuan_RV_ISA_Testing" if (root / "Zhiyuan_RV_ISA_Testing").is_dir() else root
        self.tools = self.root / "tools/isa-test.d"
        if not (self.root / "tools/isa-test").is_file():
            raise Problem("未找到智远 tools/isa-test，请先运行 setup 或设置 --framework")
        self.platforms = {r[0]: r[1] for r in _rows(_text(self.tools / "platforms.tsv"), 5)}
        if not self.platforms:
            raise Problem("智远平台注册表为空")
        self.groups = {}
        for row in _rows(_text(self.tools / "groups.tsv"), 11):
            key = (row[0], row[1])
            if row[0] not in self.platforms or key in self.groups:
                raise Problem("平台或测试组注册表无效")
            self.groups[key] = row
        self.revision = git_id(self.root if (self.root / ".git").exists() else self.root.parent)
        self.act4 = git_id(self.root / "riscv-arch-test")
        self.tool_hash = file_digest(self.root / "tools/isa-test")

    def registered(self, platform, group):
        if (platform, group) not in self.groups:
            raise Problem(f"智远未注册测试组 {platform}/{group}")
        return self.groups[(platform, group)]

    def invoke(self, logs, *args, timeout=120, check=True, registry=None) -> Process:
        env = os.environ.copy()
        for key in ("ISA_TEST_PLATFORM_REGISTRY", "ISA_TEST_GROUP_REGISTRY", "BASH_ENV", "ENV"):
            env.pop(key, None)
        if registry:
            env.update(ISA_TEST_PLATFORM_REGISTRY=(registry / "platforms.tsv").resolve().as_posix(),
                       ISA_TEST_GROUP_REGISTRY=(registry / "groups.tsv").resolve().as_posix(),
                       ISA_TEST_VERIFY_SHA256="1")
        normalized = [a.resolve().as_posix() if isinstance(a, Path) else str(a) for a in args]
        result = execute([_bash(), "tools/isa-test", *normalized], cwd=self.root, env=env, timeout=timeout)
        if logs is not None:
            record(logs, "isa-" + args[0], result)
        if check and result.code:
            raise Problem(f"智远 {args[0]} 退出码 {result.code}")
        return result

    def catalog(self):
        return self.invoke(None, "platforms").out + self.invoke(None, "groups").out

    def instruction_plan(self, platform, group, logs):
        self.registered(platform, group)
        proc = self.invoke(logs, "instructions", "-p", platform, "-g", group)
        instructions = []
        seen = set()
        for name, tag, _ in _rows("\n".join(proc.out.splitlines()[1:]), 3):
            checked_name(name, "instruction")
            if tag not in ("MAPPED", "N/A") or name in seen:
                raise Problem("智远指令目录无法识别")
            seen.add(name)
            instructions.append({"name": name, "status": "N/A" if tag == "N/A" else "NOT_RUN", "elfs": []})
        if not instructions:
            raise Problem("智远指令目录为空，请先构建并 prepare 相应测试组")
        return {
            "source": "catalog", "status": "NOT_RUN", "verified": False,
            "instructions": instructions, "instruction_counts": _counts(r["status"] for r in instructions),
            "elf_counts": {}, "elfs": {}, "selected": 0, "recorded": 0, "build_failed": 0,
        }

    def plan(self, platform, group, logs):
        row = self.registered(platform, group)
        manifest = self.root / row[6]
        dynamic = (self.root / row[5]).parent
        if (dynamic / ".isa-test-selected-group").is_file():
            manifest = dynamic / "elf-manifest.tsv"
        if not manifest.is_file() or not any(_rows(_text(manifest), 3)):
            return self.instruction_plan(platform, group, logs)
        dest = logs / "plan"
        self.invoke(logs, "report", "-p", platform, "-g", group, "--output", dest, timeout=900)
        return read_tables(dest, mode="plan")

    def evidence(self, platform, group, path, logs, *, live_code=None, requested=None):
        """Import a native evidence directory or rebuild the official tables for a raw summary."""
        self.registered(platform, group)
        folder = path if path.is_dir() else path.parent
        summary = folder / "summary.log" if path.is_dir() else path
        if not path.exists():
            raise Problem("找不到指定的智远证据")
        request = folder / "selection/request.txt"
        native = request.is_file() and path.is_dir()
        if not native:
            if live_code is not None or not summary.is_file():
                raise Problem("没有智远选择清单或 summary.log")
            if not _summary(_text(summary)):
                raise Problem("summary.log 没有 ELF 执行记录")
            saved = logs / "imported/summary.log"
            write(saved, summary.read_bytes())
            summary = saved
            table = logs / "reconstructed"
            self.invoke(logs, "report", "-p", platform, "-g", group, "--summary", summary, "--output", table,
                        timeout=900)
            return read_tables(table, mode="summary", summary=summary)
        required = {ELF_FILE, INSTR_FILE, "selection/request.txt", "selection/runner-exit-code.txt",
                    "selection/selected-elfs.tsv", "selection/elf-manifest.tsv"}
        if summary.is_file():
            required.add("summary.log")
        if (folder / "build-failures.tsv").is_file():
            required.add("build-failures.tsv")
        if live_code is None:
            dest = logs / "imported"
            extra = {"SHA256SUMS"} if (folder / "SHA256SUMS").exists() else set()
            _snapshot(folder, required | extra, dest)
            folder = dest
            summary = folder / "summary.log"
        meta = _keyvals(folder / "selection/request.txt")
        if (meta.get("platform"), meta.get("group")) != (platform, group):
            raise Problem("智远证据的平台或测试组不匹配")
        mode = meta.get("mode")
        if mode not in ("hardware", "offline") or (requested and mode != requested):
            raise Problem("智远证据的运行模式不匹配")
        verified = _verified_files(folder, required)
        if live_code is not None and not verified:
            raise Problem("智远运行未完成证据封存")
        manifest = {}
        for _, sha, name in _rows(_text(folder / "selection/elf-manifest.tsv"), 3):
            if name in manifest or not re.fullmatch("[a-f0-9]{64}", sha):
                raise Problem("智远 ELF 快照条目重复或哈希格式错误")
            manifest[_checked_elf(name)] = sha
        records = list(_rows(_text(folder / "selection/selected-elfs.tsv"), 2))
        if not records or records.pop(0) != ["SHA256", "ELF"]:
            raise Problem("智远 ELF 选择清单表头不正确")
        selected = {_checked_elf(name) for sha, name in records if re.fullmatch("[a-f0-9]{64}", sha)}
        if str(len(selected)) != meta.get("selected_elf_count") or len(selected) != len(records):
            raise Problem("智远选择清单数量或哈希错误")
        rc = _text(folder / "selection/runner-exit-code.txt").strip()
        if not rc.isdigit() or (live_code is not None and int(rc) != live_code):
            raise Problem("智远运行退出码缺失或不一致")
        result = read_tables(folder, mode=mode, summary=summary if summary.exists() else None,
                             selected=selected, exit_code=int(rc), verified=verified)
        if manifest.keys() != result["elfs"].keys():
            raise Problem("ELF 快照与结果表范围不一致")
        # Rebuilt ELFs can legitimately differ from the reference snapshot. The upstream
        # runner records their real digest separately, with strict matching opt-in.
        result["rebuilt_elfs"] = sum(manifest[name] != sha for sha, name in records)
        if not selected and not result["build_failed"]:
            raise Problem("智远未选中 ELF 且没有构建失败记录")
        if live_code is None and mode == "hardware":
            result["source"] = "evidence"
        return result

    def evaluate(self, platform: str, isa: ISA, logs: Path, allow_jtag=False):
        pair = ["--platform", platform, "--group", isa.group]
        self.registered(platform, isa.group)
        if isa.mode == "plan":
            return self.plan(platform, isa.group, logs)
        if isa.mode == "evidence":
            return self.evidence(platform, isa.group, isa.evidence, logs)
        if isa.mode not in ("offline", "hardware"):
            raise Problem("此模式不能调用智远上板运行器")
        if isa.mode == "hardware" and not allow_jtag:
            raise Problem("实板运行须显式启用 --allow-jtag")
        if os.name != "posix":
            raise Problem("智远离线及 JTAG Runner 需要 Linux 控制端")
        suites = [v for s in isa.suites for v in ("--suite", s)]
        if isa.build:
            self.invoke(logs, "build", *pair, *suites, timeout=isa.deadline)
        if isa.prepare or isa.build:
            self.invoke(logs, "prepare", *pair, *suites, timeout=isa.deadline)
        self.invoke(logs, "validate", *pair, timeout=isa.deadline)
        flags = []
        if isa.env_file:
            flags.extend(["--env-file", isa.env_file])
        if isa.hart is not None:
            flags.extend(["--hart", isa.hart])
        if isa.mode == "offline":
            flags.append("--offline")
        self.invoke(logs, "preflight", "--platform", platform, *flags, timeout=120)
        selectors = suites + [v for i in isa.instructions for v in ("--instruction", i)]
        dest = logs / "native"
        run = self.invoke(logs, "run", *pair, *(selectors or ["--all"]), *flags,
                          "--timeout", isa.per_test, "--evidence", dest, timeout=isa.deadline, check=False)
        if not (dest / INSTR_FILE).exists():
            raise Problem(f"智远 run 未生成结果表，退出码 {run.code}")
        return self.evidence(platform, isa.group, dest, logs, live_code=run.code, requested=isa.mode)
