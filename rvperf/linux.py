"""Linux transport, capability discovery and payload assembly."""

from __future__ import annotations

import os
import re
import time
from dataclasses import asdict
from pathlib import Path

from .common import Problem, Process, digest, execute, record, write
from .config import Device, Profile
from .guest import guest
from .results import CASES
from .sources import REPOS, TIRPC_APK, TIRPC_SHA256, benchmark_files, tirpc_headers

PAYLOAD = Path(__file__).parent / "payload"
NATIVE = {
    "abi.c": ("abi", "gcc_clang", "clang_gcc"),
    "rv64i.c": ("rv64i",), "gc.c": ("gc",), "rvv.c": ("rvv",), "traps.c": ("traps",), "pmu.c": ("pmu",),
    "platform.c": ("architecture", "fdt", "acpi", "smbios"),
    "native.c": ("cpu", "memory", "system", "file", "stress"),
}


def call(device: Device, script: str, timeout: int) -> Process:
    if device.transport == "qemu":
        return guest(device.guest_dir, script, timeout)
    if device.transport == "ssh":
        args = [
            "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3", "-o", "ForwardAgent=no",
            "-o", "ClearAllForwardings=yes", "-o", "ForwardX11=no", "-o", "RequestTTY=no",
        ]
        if device.port:
            args += ["-p", str(device.port)]
        args += ["--", device.host, "sh", "-s"]
    elif device.transport == "local" and os.name == "posix":
        args = ["/bin/sh", "-s"]
    else:
        raise Problem("local 需要 Linux 主机。Windows 可连接 SSH 或使用 qemu。")
    return execute(args, data=script, timeout=timeout)


def _number(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def _public_platform(raw):
    # Never forward a free-form board label, device hostname, SSH alias or serial number.
    values = " ".join(raw.get(k, "") for k in ("model", "compatible", "uarch")).lower()
    if "qemu" in values or "riscv-virtio" in values:
        return "qemu"
    if "dp1000" in values or "dp-1000" in values:
        return "dp1000"
    for key in ("k3", "k1"):
        if re.search(rf"(?<![a-z0-9]){key}(?:-?x)?(?![a-z0-9])", values):
            return key
    return "generic"


def _cpus(value):
    """Parse an ordered kernel CPU list without expanding unbounded ranges."""
    cpus = set()
    last = -1
    if len(value) > 1024:
        return cpus
    for part in value.split(","):
        pair = re.fullmatch(r"([0-9]{1,4})(?:-([0-9]{1,4}))?", part)
        if not pair:
            return set()
        start, end = int(pair[1]), int(pair[2] or pair[1])
        if not last < start <= end < 4096:
            return set()
        cpus.update(range(start, end + 1))
        last = end
    return cpus


def _ranges(cpus):
    result = []
    for cpu in sorted(cpus):
        if cpu - 1 not in cpus:
            start = cpu
        if cpu + 1 not in cpus:
            result.append(str(cpu) if start == cpu else f"{start}-{cpu}")
    return ",".join(result)


def _affinity(raw):
    online = _cpus(raw.get("cpu_online", ""))
    allowed = _cpus(raw.get("cpu_allowed", ""))
    info = {}
    if online:
        info["cpu_online"] = _ranges(online)
    if not allowed or (online and not allowed <= online):
        return info
    info["cpu_allowed"] = _ranges(allowed)
    pairs = raw.get("cpu_marchids", "")
    if not online or len(pairs) > 24 * len(online):
        return info
    groups = {}
    remaining = online.copy()
    for entry in pairs.split():
        pair = re.fullmatch(r"([0-9]{1,4}):(0x[0-9a-fA-F]{1,16})", entry)
        if not pair or int(pair[1]) not in remaining:
            return info
        cpu = int(pair[1])
        remaining.remove(cpu)
        groups.setdefault(hex(int(pair[2], 16)), set()).add(cpu)
    # Hotplug, incomplete cpuinfo, or repeated processor IDs can invalidate a snapshot.
    if not remaining:
        info["cpu_groups"] = [
            {"marchid": key, "online": _ranges(ids), "allowed": _ranges(ids & allowed)}
            for key, ids in sorted(groups.items(), key=lambda group: min(group[1]))
        ]
    return info


def parse_probe(proc: Process):
    if proc.code:
        reason = {
            40: "目标并非 riscv64 Linux，已停止板端测试",
            124: "探测超时，请检查连接和目标负载",
            127: "未找到 SSH、模拟器或启动所需文件",
            255: "SSH 连接失败，请核对别名、已信任主机密钥与非交互登录",
        }.get(proc.code, "设备探测失败，详情见私有日志")
        raise Problem(reason)
    raw = {}
    for line in proc.out.splitlines():
        if line.startswith("RVP:") and "=" in line:
            key, value = line[4:].split("=", 1)
            if key in raw:
                raise Problem("设备探测结果出现重复字段")
            raw[key] = value.strip()
    if (raw.get("done"), raw.get("arch"), raw.get("system")) != ("1", "riscv64", "Linux"):
        raise Problem("未收到完整的 RV64 Linux 身份信息")
    info = {"arch": "riscv64", "detected": _public_platform(raw), **_affinity(raw)}
    for key in ("devicetree", "efi", "acpi", "smbios", "kvm", "iommu", "gcc", "clang", "cc",
                "timeout", "mktemp", "rpc_headers"):
        info[key] = raw.get(key) == "yes"
    for key in ("cores", "available_cores", "memory_kib", "free_kib", "pagesize",
                "cpuinfo_max_freq", "scaling_cur_freq"):
        value = _number(raw.get(key))
        if 0 < value <= 2 ** 50:
            info[key] = value
    for key, pattern in {
        "compiler": r"gcc|clang|cc",
        "compiler_version": r"\d+(?:\.\d+){0,4}",
        "gcc_version": r"\d+(?:\.\d+){0,4}",
        "clang_version": r"\d+(?:\.\d+){0,4}",
        "kernel": r"\d+\.\d+(?:\.\d+)?",
        "os": r"[A-Za-z0-9_-]{1,24}",
        "os_version": r"[0-9][.0-9]{0,20}",
        "isa": r"rv64[a-z0-9_]{1,1020}",
        "mmu": r"sv(?:39|48|57|64)|bare",
        "vendor": r"0x[0-9a-fA-F]{1,16}",
        "marchid": r"0x[0-9a-fA-F]{1,16}",
        "scaling_governor": r"powersave|performance|schedutil|conservative|userspace|ondemand",
        "load1": r"[0-9]{1,6}\.[0-9]{1,3}",
    }.items():
        value = raw.get(key, "")
        if key == "kernel":
            value = value.split("-", 1)[0].split("+", 1)[0]
        if re.fullmatch(pattern, value):
            info[key] = value
    return info


def discover(device: Device, logs: Path):
    script = (PAYLOAD / "probe.sh").read_text(encoding="utf-8")
    for attempt in range(2):
        proc = call(device, script, 45)
        record(logs, f"discovery-{attempt+1}", proc)
        if attempt or device.transport != "ssh" or proc.code not in (124, 255):
            return parse_probe(proc)
        time.sleep(1)


def parameters(info: dict, profile: Profile):
    available = info.get("free_kib", 0) // 1024
    cores = info.get("available_cores", info.get("cores", 1))
    params = asdict(profile)
    # Three double arrays in STREAM. Reserve at least 5/8 of MemAvailable for the system.
    params["memory_mib"] = next(
        (n for n in (64, 32, 16, 8, 4) if n <= profile.memory_mib and n * 8 <= available), 0
    )
    params["file_mib"] = min(profile.file_mib, available // 8)
    params["workers"] = max(1, min(cores, profile.workers))
    isa = info.get("isa", "").split("_", 1)[0]
    params["vector"] = "v" in isa.removeprefix("rv64")
    params["gc"] = "gc" in isa or set("imafdc").issubset(isa.removeprefix("rv64"))
    return params


def _source(filename, content):
    if not re.fullmatch(r"(?:posix/)?[a-z0-9_]+\.[ch]|rpc/[a-z0-9_]+\.h", filename):
        raise Problem("意外的板端源文件名")
    marker = "_RVP_" + digest(content.encode())
    if not content.endswith("\n"):
        content += "\n"
    return f"cat >{filename} <<'{marker}' || exit 42\n{content}{marker}\n"


def _selection(cases):
    if cases is None:
        return set(CASES)
    if not isinstance(cases, (list, tuple)) or not cases or any(
        not isinstance(key, str) or key not in CASES for key in cases
    ):
        raise Problem("需要非空的有效 Linux 测试项目列表")
    chosen = set(cases)
    if len(chosen) != len(cases):
        raise Problem("Linux 测试项目重复")
    if ("coremark" in chosen) != ("coremark_test" in chosen):
        raise Problem("CoreMark 必须同时执行正确性检查和性能测试")
    return chosen


def _stages(selected):
    # Each marker starts a block, with no nesting. Filter before injecting any source.
    # A full run renders byte-for-byte as before so existing baselines stay comparable.
    lines = []
    keep = True
    for line in (PAYLOAD / "measure.sh").read_text(encoding="utf-8").splitlines(keepends=True):
        if line.startswith("# @cases "):
            keys = line.split()[2:]
            keep = keys == ["*"] or not selected.isdisjoint(keys)
        elif keep:
            lines.append(line)
    return "".join(lines)


def assemble(info, profile, sources: Path, *, cases=None):
    selected = _selection(cases)
    if info.get("compiler") not in ("gcc", "clang", "cc"):
        raise Problem("设备缺少 C 编译器，请提供 GCC 或 Clang")
    if not (info.get("timeout") and info.get("mktemp")):
        raise Problem("缺少 timeout 或 mktemp，无法限制运行时间或创建临时目录")
    params = parameters(info, profile)
    files = {name: (PAYLOAD / name).read_text(encoding="utf-8")
             for name, keys in NATIVE.items() if not selected.isdisjoint(keys)}
    supplemental = ("lmbench" in selected and not info.get("rpc_headers")
                    and (sources / TIRPC_APK).is_file())
    for name in ("stream", "coremark", "lmbench"):
        allowed = (name == "stream" or name == "coremark" and profile.coremark
                   or name == "lmbench" and (info.get("rpc_headers") or supplemental))
        extras = benchmark_files(sources, name) if allowed and name in selected else {}
        if extras:
            files.update({f.removeprefix("src/"): text for f, text in extras.items()})
        params[name + "_revision"] = REPOS[name][1] if extras else None
    params["rpc_headers"] = info.get("rpc_headers", False)
    script = _stages(selected)
    if supplemental and params["lmbench_revision"]:
        files.update(tirpc_headers(sources))
        params["tirpc_headers_sha256"] = TIRPC_SHA256
        script = script.replace("@SOURCES@", "mkdir rpc || exit 42\n@SOURCES@")
    native = [key for key in NATIVE["native.c"] if key in selected]
    tokens = {
        "CC": info["compiler"], "SAMPLES": params["samples"], "MEMORY": params["memory_mib"],
        "FILE": params["file_mib"], "WORKERS": params["workers"], "STRESS": params["stress_seconds"],
        "RPC_INCLUDE": "." if "tirpc_headers_sha256" in params else "/usr/include/tirpc",
        "VECTOR": int(params["vector"]), "GC": int(params["gc"]),
        "PLATFORM": " ".join(key for key in NATIVE["platform.c"] if key in selected),
        "NATIVE": " ".join(native),
        "TASKS": " ".join(key for key in native if key != "stress"),
        "ABI_SKIPS": "; ".join(f"note {key} 77" for key in ("gcc_clang", "clang_gcc") if key in selected),
    }
    for key, value in tokens.items():
        script = script.replace(f"@{key}@", str(value))
    script = script.replace("@SOURCES@", "".join(_source(k, v) for k, v in files.items()))
    params["payload_sha256"] = digest(script.encode())
    return script, params


def measure(device, info, profile, sources, logs, *, cases=None):
    script, params = assemble(info, profile, sources, cases=cases)
    write(logs / "payload.sh", script)
    result = call(device, script, 600 + 180 * params["samples"] + params["stress_seconds"])
    record(logs, "measure", result)
    return result, params
