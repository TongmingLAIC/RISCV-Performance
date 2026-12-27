"""Discovery → capability-based plan → Linux workload → optional exclusive JTAG → publication."""

from __future__ import annotations

import secrets
import time
import traceback
from collections import Counter
from dataclasses import replace
from pathlib import Path

from . import __version__, linux, retest
from .artifacts import controller_lock, seal, verify
from .common import Problem, dumps, read_json, utc, write
from .config import PROFILES, Device
from .results import BAD, assess, metrics
from .zhiyuan import Framework


def _add_error(board, logs, where, exc):
    write(logs / (where + "-exception.txt"), traceback.format_exc())
    reason = str(exc) if isinstance(exc, Problem) else "执行时发生异常，详见本地私有日志"
    board["errors"].append({"stage": where, "reason": reason})
    print(f"  {where} · {reason}", flush=True)


def _platform(device, info, framework):
    detected = info.get("detected")
    configured = device.platform
    if detected == "qemu" and (configured != "auto" or device.isa.mode not in ("plan", "simulator")):
        raise Problem("探测到模拟器，禁止关联实板平台、运行或证据")
    if detected not in (None, "generic", "qemu") and configured not in ("auto", detected):
        raise Problem("设备树与配置平台不符，未执行负载或 JTAG")
    if configured != "auto":
        if configured not in framework.platforms:
            raise Problem("配置指定的平台未在智远注册")
        return configured
    if detected in framework.platforms:
        return detected
    # All three registered platforms share this particular map. For an unknown SoC, use
    # only the common instruction list, never a vendor-specific build or hardware runner.
    if device.isa.group != "rv64i-I":
        raise Problem("未知平台只能引用共享 rv64i-I 清单")
    return "shared"


def _reference(framework, platform):
    if platform != "shared":
        return platform
    candidates = [p for p in framework.platforms if (p, "rv64i-I") in framework.groups]
    maps = {framework.registered(p, "rv64i-I")[7] for p in candidates}
    if len(maps) != 1:
        raise Problem("无法确定智远共享 RV64I 指令表")
    return candidates[0]


def _advice(board):
    notes = []
    if board["errors"]:
        notes.append("存在执行错误。先检查下方错误原因和私有日志，再复测受影响项目。")
    failures = [t["label"] for t in board["tests"] if t["status"] in BAD]
    if failures:
        notes.append("需要复核的测试包括" + "、".join(failures) + "。")
    isa = board.get("isa", {})
    if isa.get("source") == "simulator":
        notes.append("ACT4 使用独立的 QEMU 裸机配置核对 Sail 参考签名。这些结果只属于模拟器，不能转作 K1、K3 或 DP1000 的实板结论。")
    elif isa.get("source") in ("catalog", "plan", "offline") and board["kind"] != "qemu":
        notes.append("智远 ACT4 尚无实板执行记录。可导入同一设备的智远证据，或在独占调试主机运行 JTAG。")
    if isa.get("status") in BAD:
        notes.append("智远结果含失败或运行异常，请按指令表核对 ELF 和板端执行日志。")
    elif isa.get("status") == "PARTIAL":
        notes.append("智远仅覆盖了部分测试范围，未选中或缺失的记录保留为未执行。")
    if isa.get("rebuilt_elfs"):
        notes.append(f'本次使用的 {isa["rebuilt_elfs"]} 个 ELF 与参考快照哈希不同，复测时请核对构建环境。')
    if isa.get("source") in ("evidence", "summary") and not isa.get("verified"):
        notes.append("导入结果缺少可核对的原始哈希清单，来源仍需人工确认。")
    if board["kind"] == "qemu":
        notes.append("仅验证工具链和测试流程。模拟速度受宿主机与动态翻译影响，不能推断实体芯片表现。")
    if board["observations"].get("filesystem") in ("tmpfs", "ramfs"):
        notes.append("临时目录位于内存文件系统，文件吞吐率只反映该路径，不代表磁盘或闪存带宽。")
    follow_up = board.get("retest", {})
    for stage, params in (("首轮", board["parameters"]), ("补测", follow_up.get("parameters", {}))):
        if params.get("tirpc_headers_sha256"):
            notes.append(f"{stage} lmbench 使用经过校验的临时 libtirpc 开发头文件，未安装系统软件。")
    temperatures = [board["observations"], follow_up.get("observations", {})]
    if any(o.get("thermal_stop") or (o.get("peak_temperature") or 0) >= 85 for o in temperatures):
        notes.append("检测到热区温度达到 85 °C。请检查散热并在温度恢复后重新测试。")
    threshold = follow_up.get("cv_threshold", 10)
    unstable = [m["label"] for m in metrics(board).values() if (m["cv_pct"] or 0) >= threshold]
    if follow_up.get("source_id"):
        notes.append("首轮 Linux 数据来自已校验的历史批次，本次只执行补测。当前指令目录不代表原批次的 ACT4 结果。")
    if follow_up.get("tests"):
        notes.append("补测结果单独统计，首轮的失败、异常和跳过记录均保留。")
    elif unstable:
        notes.append(f"多轮变异系数达到 {threshold:g}% 的指标有" + "、".join(unstable) + "。建议在空闲环境复测。")
    if any(t["id"] == "gcc_clang" and t["status"] == "SKIP" for t in board["tests"]):
        notes.append("首轮未能同时使用 GCC 与 Clang，跳过了跨编译器调用检查。")
    return notes


def _one(device: Device, framework, settings, sources, logs: Path, allow_jtag, policy, source):
    logs.mkdir(parents=True, exist_ok=False, mode=0o700)
    board = {
        "id": device.id, "platform": device.platform, "transport": device.transport,
        "group": device.isa.group, "mode": device.isa.mode,
        "kind": "qemu" if device.transport == "qemu" else (
            "plan" if device.transport == "none" and device.isa.mode in ("offline", "plan")
            else "import" if device.transport == "none" and device.isa.mode == "evidence"
            else "jtag" if device.transport == "none" else "linux"
        ),
        "started": utc(), "info": {}, "parameters": {}, "observations": {},
        "tests": [], "errors": [], "isa": {},
    }
    start = time.monotonic()
    step = "discovery"
    print(f"[{device.id}] {device.transport} · {device.isa.mode}", flush=True)
    try:
        info = {}
        if device.transport != "none":
            info = linux.discover(device, logs)
            board["info"] = info
            if info["detected"] == "qemu":
                board["kind"] = "qemu"
        step = "catalog"
        platform = _platform(device, info, framework)
        board["platform"] = platform
        ref = _reference(framework, platform)
        framework.registered(ref, device.isa.group)
        if info:
            plan = framework.instruction_plan(ref, "rv64i-I", logs)
            if device.isa.mode == "plan" and device.isa.group == "rv64i-I":
                board["isa"] = plan
            names = [row["name"] for row in plan["instructions"] if row["status"] != "N/A"]
            print(f"  RV64I · {len(names)} 项，{'读取历史测量' if source else '执行 Linux 负载'}", flush=True)
            stage = "linux"
            try:
                if not source:
                    proc, params = linux.measure(device, info, settings, sources, logs)
                    board["parameters"] = params
                    board["tests"], board["observations"] = assess(proc, params, names)
                    if device.isa.mode == "hardware" and (proc.code or not board["observations"]["finished"]
                            or any(t["id"] == "transport" for t in board["tests"])):
                        raise Problem("Linux 会话异常结束，不进入板端调试模式")
                if policy:
                    stage = "retest"
                    retest.follow_up(board, device, settings, policy, names, sources, logs / stage,
                                     source=source)
            except (Problem, OSError, ValueError) as exc:
                if "retest" in board:
                    board["retest"].update(status="ERROR", reason="补测未能完成，请核对执行错误")
                _add_error(board, logs, stage, exc)
        step = "zhiyuan"
        if device.isa.mode == "simulator":
            from .simulator import simulate
            print("  智远 · QEMU / rv64i-I · Sail 自检 ELF", flush=True)
            board["isa"] = simulate(framework, device, logs)
        elif not board["isa"] and not (board["errors"] and device.isa.mode == "hardware"):
            print(f"  智远 · {platform} / {device.isa.group}", flush=True)
            board["isa"] = framework.evaluate(ref, device.isa, logs, allow_jtag)
    except Exception as exc:  # noqa: BLE001 - archive unexpected errors and continue the remaining devices
        _add_error(board, logs, step, exc)
    board["seconds"] = round(time.monotonic() - start, 2)
    board["counts"] = dict(Counter(t["status"] for t in board["tests"]))
    states = set(board["counts"]) | {board["isa"].get("status", "NOT_RUN")}
    if board.get("retest", {}).get("status") in BAD | {"PARTIAL"}:
        states.add(board["retest"]["status"])
    if board["errors"] or "ERROR" in states or "TIMEOUT" in states:
        board["status"] = "ERROR"
    elif "FAIL" in states:
        board["status"] = "FAIL"
    elif board["kind"] == "plan" or (not board["tests"] and board["isa"].get("source") == "offline"):
        board["status"] = "NOT_RUN"
    elif board["isa"].get("source") in ("summary", "evidence") and not board["isa"].get("verified") or (states & {"PARTIAL", "NOT_RUN", "SKIP"}
          or board["isa"].get("instruction_counts", {}).get("NOT_RUN")):
        board["status"] = "PARTIAL"
    else:
        board["status"] = "PASS"
    board["notes"] = _advice(board)
    board["evidence_sha256"] = seal(logs)
    print(f"  {board['status']} · Linux {board['counts']} · ACT4 {board['isa'].get('status', '—')}", flush=True)
    return board


def _comparable(board, previous, profile, base_profile):
    if any(b.get("retest", {}).get("source_id") for b in (board, previous)):
        return False
    if board["kind"] != "linux" or previous.get("kind") != "linux":
        return False
    if board.get("status") in BAD or previous.get("status") in BAD:
        return False
    if profile != base_profile or board["platform"] != previous.get("platform"):
        return False
    if board["parameters"] != previous.get("parameters") or not board["parameters"]:
        return False
    for key in ("arch", "isa", "compiler", "compiler_version", "cores", "scaling_governor", "marchid",
                "cpu_online", "cpu_allowed", "cpu_groups",
                "available_cores", "vendor", "cpuinfo_max_freq", "memory_kib", "pagesize", "mmu"):
        if board["info"].get(key) != previous.get("info", {}).get(key):
            return False
    return board["observations"].get("filesystem") == previous.get("observations", {}).get("filesystem")


def compare(report, baseline):
    report["baseline"] = baseline["id"]
    previous = {d["id"]: d for d in baseline["devices"]}
    for board in report["devices"]:
        old = previous.get(board["id"])
        if not old or not _comparable(board, old, report["profile"], baseline["profile"]):
            board["notes"].append("基线与本轮设备或测量条件不可比，未计算变化。")
            continue
        old_metrics = metrics(old)
        for key, m in metrics(board).items():
            prior = old_metrics.get(key)
            if not prior or m["direction"] == "context" or m["unit"] != prior["unit"] or prior["median"] <= 0:
                continue
            delta = 100 * (m["median"] / prior["median"] - 1)
            m["baseline"] = prior["median"]
            m["change_pct"] = round(delta, 2)
            m["gain_pct"] = round(delta if m["direction"] == "higher" else -delta, 2)


def run(*, framework: Framework, devices: list[Device], profile: str, sources: Path, runs: Path,
        allow_jtag=False, baseline: Path | None = None, stress_seconds=None,
        samples=None, policy: retest.Policy | None = None, retest_from: Path | None = None):
    if stress_seconds is not None and (type(stress_seconds) is not int or not 1 <= stress_seconds <= 86400):
        raise Problem("压力测试时长须为 1–86400 秒")
    if any(d.isa.mode == "hardware" for d in devices) and not allow_jtag:
        raise Problem("硬件模式可能中止目标 Linux。确认已独占板卡及探针后用 --allow-jtag 运行。")
    settings = PROFILES[profile]
    if samples is not None:
        settings = replace(settings, samples=retest.check_samples(samples))
    if stress_seconds is not None:
        settings = replace(settings, stress_seconds=stress_seconds)
    originals = {}
    if retest_from:
        if samples is not None or baseline or runs.resolve().is_relative_to(retest_from.resolve()):
            raise Problem("历史补测不能设置首轮采样数、基线，或将新记录写入原批次")
        originals = retest.load_source(retest_from, devices, profile)
        policy = policy or retest.Policy()
    if policy and any(d.transport == "none" or d.isa.mode == "hardware" for d in devices):
        raise Problem("自动补测仅支持 Linux 负载，请将离线设备和独占 JTAG 任务另行运行")
    previous = None
    if baseline:
        verify(baseline, public=True)
        previous = read_json(baseline / "report.json")
        if previous.get("schema") != "rvperf.v1":
            raise Problem("无法识别基线报告格式")
    start = utc()
    token = start.replace("-", "").replace(":", "") + "-" + secrets.token_hex(3)
    directory = runs / token
    data = {
        "schema": "rvperf.v1", "version": __version__, "id": token, "started": start,
        "profile": profile, "framework": {"revision": framework.revision, "act4": framework.act4,
                                         "cli_sha256": framework.tool_hash},
        "devices": [],
    }
    with controller_lock(runs):
        directory.mkdir(mode=0o700)
        for device in devices:
            board = _one(device, framework, settings, sources, directory / "raw" / device.id,
                         allow_jtag, policy, originals.get(device.id))
            data["devices"].append(board)
            write(directory / "progress.json", dumps(data))
        if previous:
            compare(data, previous)
        data["finished"] = utc()
        write(directory / "report.json", dumps(data))
        (directory / "progress.json").unlink()
        seal(directory)
    return directory, data


def exit_code(data, strict=False):
    statuses = {board["status"] for board in data["devices"]}
    if "ERROR" in statuses:
        return 2
    if "FAIL" in statuses:
        return 1
    if strict and statuses - {"PASS"}:
        return 3
    return 0
