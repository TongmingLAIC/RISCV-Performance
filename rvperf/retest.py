"""One bounded Linux follow-up, keeping the original assessment and evidence intact."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path

from . import linux
from .artifacts import verify
from .common import Problem, Process, dumps, file_digest, read_json, utc, write
from .config import PROFILES
from .publish import TOKEN
from .results import BAD, assess, metrics
from .sources import REPOS, TIRPC_APK, TIRPC_SHA256


def check_samples(value):
    if type(value) is not int or not 1 <= value <= 30:
        raise Problem("采样轮数须为 1–30 的整数")
    return value


@dataclass(frozen=True)
class Policy:
    samples: int = 5
    cv_threshold: float = 10

    def __post_init__(self):
        check_samples(self.samples)
        if (type(self.cv_threshold) not in (float, int) or not math.isfinite(self.cv_threshold)
                or not 0 < self.cv_threshold <= 100):
            raise Problem("补测变异系数阈值须大于 0 且不超过 100（%）")


def load_source(directory: Path, devices, profile):
    """Read only trusted private batches. Never replay a stored script or use an archived SSH host."""
    if directory.is_symlink() or not TOKEN.fullmatch(directory.name):
        raise Problem("请指定原始私有批次目录")
    verify(directory)
    data = read_json(directory / "report.json")
    if (not isinstance(data, dict) or data.get("schema") != "rvperf.v1" or data.get("id") != directory.name
            or data.get("profile") != profile or profile not in PROFILES
            or not isinstance(data.get("devices"), list)):
        raise Problem("原批次格式、ID 或测试档位不匹配")
    sources = {}
    for device in devices:
        if device.transport == "none" or device.isa.mode != "plan":
            raise Problem("历史补测仅接受 Linux 设备及默认 plan 模式，不重复执行 ACT4")
        matching = [b for b in data["devices"] if isinstance(b, dict) and b.get("id") == device.id]
        if len(matching) != 1 or matching[0].get("kind") not in ("linux", "qemu"):
            raise Problem("原批次中未找到唯一的同 ID Linux 设备")
        old = matching[0]
        raw = directory / "raw" / device.id
        if not all((raw / name).is_file() for name in ("measure.rc", "measure.out", "payload.sh")):
            raise Problem("缺少首轮 Linux 测量日志，请使用原始私有批次")
        verify(raw)
        if (file_digest(raw / "SHA256SUMS") != old.get("evidence_sha256")
                or not isinstance(old.get("parameters"), dict) or not isinstance(old.get("info"), dict)
                or file_digest(raw / "payload.sh") != old["parameters"].get("payload_sha256")):
            raise Problem("原批次缺少有效的首轮 Linux 测量记录")
        sources[device.id] = (raw, old)
    return sources


def restore(source, board, settings, names, logs):
    """Reassess the original transcript with the current parser and a matching instruction map."""
    raw, old = source
    if (old.get("kind"), old.get("platform")) != (board["kind"], board["platform"]):
        raise Problem("原测与补测设备的平台或类型不一致")
    for key in ("cpu_online", "cpu_allowed", "cpu_groups"):
        if key in old["info"] and old["info"][key] != board["info"].get(key):
            raise Problem("原测与补测可用 CPU 范围或架构分组不同，请重新执行完整评测")
    for key in ("arch", "detected", "vendor", "marchid", "isa", "cores", "kernel", "compiler",
                "compiler_version", "memory_kib", "pagesize", "scaling_governor", "cpuinfo_max_freq"):
        if old["info"].get(key) != board["info"].get(key):
            raise Problem(f"原测与补测环境不同（{key}），请重新执行完整评测")
    recorded = old["parameters"]
    initial = replace(settings, samples=check_samples(recorded.get("samples")))
    sizes = linux.parameters(old["info"], initial)
    if any(recorded.get(k) != v for k, v in sizes.items()):
        raise Problem("原测参数与当前档位不同，请检查压力时长及原始记录")
    # Only carry known public fields forward, never arbitrary archive metadata.
    params = sizes | {"rpc_headers": recorded.get("rpc_headers") is True,
                      "payload_sha256": recorded["payload_sha256"]}
    if "tirpc_headers_sha256" in recorded:
        if recorded["tirpc_headers_sha256"] != TIRPC_SHA256:
            raise Problem("原测 libtirpc 头文件版本不匹配")
        params["tirpc_headers_sha256"] = TIRPC_SHA256
    for name in ("stream", "coremark", "lmbench"):
        key = name + "_revision"
        if recorded.get(key) not in (None, REPOS[name][1]):
            raise Problem("原测基准源码版本不同，请重新执行完整评测")
        params[key] = recorded.get(key)
    available = linux.parameters(board["info"], settings)
    if any(available[k] < sizes[k] for k in ("workers", "memory_mib", "file_mib")):
        raise Problem("当前可用资源不足以重现原测负载")
    proc = Process(int((raw / "measure.rc").read_text(encoding="utf-8")),
                   (raw / "measure.out").read_text(encoding="utf-8"), "")
    tests, obs = assess(proc, params, names)
    if not any(t["id"] != "transport" and t["status"] != "NOT_RUN" for t in tests):
        raise Problem("原批次没有已完成的项目记录，请重新执行完整评测")
    source_id = raw.parent.parent.name
    write(logs / "source.json", dumps({"id": source_id, "evidence_sha256": old["evidence_sha256"]}))
    board.update(parameters=params, tests=tests, observations=obs)
    board["retest"]["source_id"] = source_id
    board["retest"]["source_evidence_sha256"] = old["evidence_sha256"]
    return replace(settings, workers=sizes["workers"], memory_mib=sizes["memory_mib"] or settings.memory_mib,
                   file_mib=sizes["file_mib"] or settings.file_mib)


def _can_retry_skip(key, info, settings, sources):
    # A later run may have new dependencies or permissions. Never expand the chosen profile.
    if key in ("coremark", "coremark_test"):
        return settings.coremark
    if key in ("gcc_clang", "clang_gcc"):
        return info.get("gcc") and info.get("clang")
    if key == "lmbench":
        return info.get("rpc_headers") or (sources / TIRPC_APK).is_file()
    if key in ("gc", "rvv"):
        return linux.parameters(info, settings)["vector" if key == "rvv" else "gc"]
    return True


def _select(board, settings, threshold, historical, sources):
    triggers = {}
    for test in board["tests"]:
        key, status = test["id"], test["status"]
        if key == "transport":
            continue
        if status in BAD or status == "NOT_RUN":
            triggers[key] = f"首轮 {status}"
        elif (historical and status in ("SKIP", "PARTIAL")
              and _can_retry_skip(key, board["info"], settings, sources)):
            triggers[key] = "首轮跳过，复查环境" if status == "SKIP" else "首轮未完成，复查环境"
        elif status == "PASS":
            noisy = [m["label"] for m in test["metrics"] if (m["cv_pct"] or 0) >= threshold]
            if noisy:
                triggers[key] = f'{"、".join(noisy)} 变异系数 ≥ {threshold:g}%'
    if {"coremark", "coremark_test"} & triggers.keys():
        for key in ("coremark_test", "coremark"):
            triggers.setdefault(key, "CoreMark 配套自检与性能测量")
    return triggers


def follow_up(board, device, settings, policy, names, sources, logs, *, source=None):
    result = board["retest"] = {
        "status": "NOT_RUN", "reason": "", "samples": policy.samples, "cv_threshold": policy.cv_threshold,
        "triggers": {}, "tests": [], "parameters": {}, "observations": {},
    }
    if source:
        settings = restore(source, board, settings, names, logs)
    obs = board["observations"]
    if not source and (obs.get("thermal_stop") or (obs.get("peak_temperature") or 0) >= 85):
        result["reason"] = "首轮触发温度保护，未追加负载"
        return
    if not source and (not obs.get("finished") or any(t["id"] == "transport" for t in board["tests"])):
        result["reason"] = "首轮会话不完整，未自动重连"
        return
    triggers = _select(board, settings, policy.cv_threshold, bool(source), sources)
    result["triggers"] = triggers
    if not triggers:
        result["reason"] = "没有需要补测的可执行项目"
        return
    cases = tuple(triggers)
    print(f"  Linux 补测 · {', '.join(cases)}", flush=True)
    result["started"] = utc()
    proc, params = linux.measure(device, board["info"], replace(settings, samples=policy.samples),
                                 sources, logs, cases=cases)
    result["parameters"] = params
    tests, observations = assess(proc, params, names, cases=cases)
    result.update(tests=tests, observations=observations, finished=utc())
    states = {t["status"] for t in tests}
    if states & {"ERROR", "TIMEOUT"}:
        result["status"] = "ERROR"
    elif "FAIL" in states:
        result["status"] = "FAIL"
    elif states != {"PASS"}:
        result["status"] = "PARTIAL"
    else:
        result["status"] = "PASS"
    noisy = [m["label"] for m in metrics(result).values() if (m["cv_pct"] or 0) >= policy.cv_threshold]
    if noisy:
        result["reason"] = "补测后仍有较大波动的指标包括" + "、".join(noisy)
