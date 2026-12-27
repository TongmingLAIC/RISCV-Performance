"""Parse bounded stages, requiring complete output and independent benchmark validation."""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict

from .common import Problem, Process

# The stage id is the only string shared with the shell protocol. Public descriptions are static.
CASES = {
    "rv64i": ("指令集", "RV64I 用户态检查", "对照智远 rv64i-I 指令目录逐条检查运算、访存与跳转"),
    "gc": ("指令集", "RV64GC 代表指令", "检查高位乘法、除零和溢出、原子加、浮点标志、双精度融合乘加及压缩加法"),
    "rvv": ("指令集", "向量 RVV 1.0", "分段加载、加法与写回 263 个元素，逐项核对尾部"),
    "traps": ("架构", "用户态异常传递", "在隔离进程内核对非法指令与 ebreak 产生的 SIGILL、SIGTRAP 和信号来源"),
    "architecture": ("架构", "Linux 架构接口", "核对 RV64、HWCAP I/M/A、跨页字节拷贝和双线程原子计数"),
    "fdt": ("固件", "设备树 FDT", "检查内核提供的设备树头、魔数、块偏移与长度边界"),
    "acpi": ("固件", "ACPI · FADT", "检查 FACP 表签名、声明长度与字节校验和"),
    "smbios": ("固件", "SMBIOS 入口", "检查 2.x 或 3.x 入口的锚点、长度和字节校验和"),
    "abi": ("兼容性", "本机编译器 ABI", "分离编译调用双方，验证 LP64、栈对齐、混合结构体与溢出参数"),
    "gcc_clang": ("兼容性", "GCC → Clang", "GCC 构建调用方，Clang 构建被调用方"),
    "clang_gcc": ("兼容性", "Clang → GCC", "Clang 构建调用方，GCC 构建被调用方"),
    "cpu": ("性能", "整数与浮点", "校验整数链、FP64 四条乘加链及多线程整数吞吐"),
    "pmu": ("性能", "硬件计数器", "用 perf_event_open 分组统计当前线程整数链的用户态指令数与周期数，要求计数时间占比 ≥ 95%"),
    "memory": ("性能", "内存访问时延", "固定种子的单环随机置换，逐次依赖加载后检查回到起点"),
    "system": ("性能", "内核与进程通信", "直接执行 getpid 系统调用，测量父子进程管道往返"),
    "file": ("性能", "临时文件读写", "含 fsync 的写入、回读与内容比对，数据可能命中页缓存"),
    "stress": ("稳定性", "持续负载校验", "各线程循环执行整数与四路 FP64 运算，每 400 万次核对结果，负载期间采样热区温度"),
    "stream": ("性能", "基于 STREAM 的单线程测试", "每轮 10 次，剔除首次后取各核函数最快一次，再对多轮取中位数"),
    "coremark_test": ("性能", "CoreMark 正确性", "使用校验种子运行，核对 CRC 自检与至少 10 秒计时"),
    "coremark": ("性能", "CoreMark 单线程", "仅在两次自检均通过并满足计时条件时保留迭代率"),
    "lmbench": ("性能", "lmbench · lat_syscall",
                "lat_syscall -N 5 null 测量 getppid，版本 s.lat_syscall.c 1.11 97/06/15 22:38:58-07:00 lm"),
}
METRICS = {
    "integer": ("整数依赖链", "Mstep/s", "higher"),
    "parallel": ("多线程整数吞吐", "Mstep/s", "higher"),
    "fp64": ("FP64 乘加", "MFLOP/s", "higher"),
    "ipc": ("整数依赖链 IPC", "指令/周期", "higher"),
    "latency": ("随机依赖访存", "ns/次", "lower"),
    "getpid": ("getpid 系统调用", "ns/次", "lower"),
    "pipe_rtt": ("管道往返", "µs/次", "lower"),
    "file_sync": ("写入含 fsync", "MB/s", "higher"),
    "file_read": ("缓存回读及校验", "MB/s", "higher"),
    "stress_elapsed": ("负载持续时间", "s", "context"),
    "stress_blocks": ("完整校验块数", "块", "context"),
    "copy": ("Copy", "MB/s", "higher"),
    "scale": ("Scale", "MB/s", "higher"),
    "add": ("Add", "MB/s", "higher"),
    "triad": ("Triad", "MB/s", "higher"),
    "coremark": ("CoreMark 迭代率", "iter/s", "higher"),
    "lmbench": ("lmbench · getppid", "µs/次", "lower"),
    "vlen_bits": ("向量寄存器长度", "bit", "context"),
}
EXPECTED = {
    "pmu": ["ipc"],
    "cpu": ["integer", "fp64", "parallel"], "memory": ["latency"],
    "system": ["getpid", "pipe_rtt"], "file": ["file_sync", "file_read"],
    "stress": ["stress_elapsed", "stress_blocks"], "rvv": ["vlen_bits"],
}
MULTI = {"cpu", "memory", "system", "file", "stream"}
BAD = {"FAIL", "ERROR", "TIMEOUT"}
NUM = r"([0-9]+(?:\.[0-9]+)?(?:[Ee][-+]?[0-9]+)?)"


def _skip_reason(case, params):
    if case in ("coremark", "coremark_test"):
        return "快速档未启用" if not params["coremark"] else "缺少锁定版本的 CoreMark 源码"
    if case == "stream" and not params["stream_revision"]:
        return "缺少锁定版本的 STREAM 源码"
    return {
        "gc": "内核未完整声明 RV64GC 基础扩展",
        "pmu": "缺少 perf 头文件、计数器不可用、权限不足或有效计数时间不足",
        "rvv": "内核未声明 V 扩展",
        "architecture": "未取得 AT_HWCAP",
        "fdt": "无可读 FDT 原始表",
        "acpi": "无可读 FACP 表",
        "smbios": "无可读 SMBIOS 入口",
        "gcc_clang": "需要同时安装 GCC 和 Clang",
        "clang_gcc": "需要同时安装 GCC 和 Clang",
        "lmbench": "缺少锁定版本的 lmbench 源码" if params.get("rpc_headers") else "缺少可读 RPC 开发头文件",
        "file": "临时目录可用空间或内存不足",
        "memory": "可用内存不足或无法获取",
        "stream": "可用内存不足或无法获取",
    }.get(case, "环境不满足")


def _frames(text):
    frames = defaultdict(list)
    current = None
    lines = []
    finished = False
    temps = []
    fs = "unknown"
    for line in text.splitlines():
        if line.startswith("RVP_BEGIN "):
            key = line[10:]
            if current or key not in CASES or finished:
                raise Problem("测试输出的起始标记无效")
            current = key
            lines = []
        elif line.startswith("RVP_END "):
            found = re.fullmatch(r"RVP_END (\w+) ([0-9]{1,3})", line)
            if not found or not current or found[1] != current:
                raise Problem("测试输出的结束标记无效")
            frames[current].append((int(found[2]), "\n".join(lines)))
            current = None
        elif current:
            lines.append(line)
            if current == "stress" and re.fullmatch(r"stress_peak_mc=\d{1,6}", line):
                peak = int(line.split("=")[1])
                if 0 < peak <= 150000:
                    temps.append(peak / 1000)
        elif line == "RVP:finished=1":
            if finished:
                raise Problem("输出结束标记重复")
            finished = True
        elif re.fullmatch(r"RVP:temp=\d{1,6}", line):
            t = int(line.split("=")[1])
            if 0 < t <= 150000:
                temps.append(t / 1000)
        elif re.fullmatch(r"RVP:fs=[A-Za-z0-9_/-]{1,24}", line):
            fs = line[7:]
    return frames, finished and not current, temps, fs


def _match(text, pattern):
    numbers = re.findall(pattern, text, re.MULTILINE)
    if len(numbers) != 1:
        raise Problem("未收到唯一有效的数值")
    value = float(numbers[0])
    if not math.isfinite(value) or not 0 < value < 1e18:
        raise Problem("数值超出有效范围")
    return value


def _values(key, text, params):
    values = {}
    for metric in EXPECTED.get(key, []):
        values[metric] = _match(text, rf"^{metric}={NUM}$")
    if key == "stress" and values["stress_elapsed"] < params["stress_seconds"] * 0.99:
        raise Problem("持续负载时间不足")
    if key == "stream":
        if "Solution Validates:" not in text or "Failed Validation" in text:
            raise Problem("STREAM 数据校验未通过")
        size = _match(text, r"^Array size\s*=\s*(\d+) ")
        if size != params["memory_mib"] * 131072:
            raise Problem("STREAM 数组长度与请求不一致")
        for name in ("Copy", "Scale", "Add", "Triad"):
            values[name.lower()] = _match(text, rf"^{name}:\s+{NUM}\s+")
    if key in ("coremark", "coremark_test"):
        run = "validation" if key == "coremark_test" else "performance"
        if (f"2K {run} run parameters" not in text or "Correct operation validated." not in text
                or "ERROR" in text or "Errors detected" in text):
            raise Problem("CoreMark 自检或运行参数不符合要求")
        if _match(text, rf"^Total time \(secs\):\s*{NUM}\s*$") < 10:
            raise Problem("CoreMark 有效计时少于 10 秒")
        rate = _match(text, rf"^Iterations/Sec\s*:\s*{NUM}\s*$")
        if key == "coremark":
            values["coremark"] = rate
    if key == "lmbench":
        values["lmbench"] = _match(text, rf"(?i:^Simple syscall:\s+{NUM}\s+microseconds)")
    return values


def sample_stats(samples):
    """Describe a single measurement phase. A singleton says nothing about repeatability."""
    if not samples or any(type(x) not in (float, int) or not 0 < x < 1e18 for x in samples):
        raise Problem("指标样本须为有效正数")
    mean = statistics.fmean(samples)
    stddev = statistics.pstdev(samples) if len(samples) > 1 else None
    return {"count": len(samples), "mean": round(mean, 6),
            "stddev": round(stddev, 6) if stddev is not None else None,
            "median": round(statistics.median(samples), 6), "min": min(samples), "max": max(samples),
            "cv_pct": round(100 * stddev / mean, 2) if stddev is not None else None}


def _stats(name, samples):
    label, unit, direction = METRICS[name]
    return {"id": name, "label": label, "unit": unit, "direction": direction, "samples": samples,
            **sample_stats(samples)}


def _result(case, items, params, names):
    group, name, detail = CASES[case]
    out = {"id": case, "category": group, "label": name, "method": detail, "status": "PASS",
           "reason": "", "metrics": []}

    def mark(state, reason):
        out["status"], out["reason"] = state, reason
        return out

    if not items:
        return mark("NOT_RUN", "缺少执行记录")
    codes = [rc for rc, _ in items]
    if all(c == 77 for c in codes):
        if case == "pmu":
            reason = {
                "permission": "当前账号没有访问用户态性能计数器的权限",
                "unsupported": "内核或平台不支持所请求的硬件计数器组合",
                "headers": "工具链缺少 Linux perf 头文件或系统调用定义",
                "unavailable": "当前无法打开或启用硬件计数器",
                "incomplete": "未能读到成组的周期数和指令数",
                "coverage": "计数为零或成组计数有效时间低于 95%",
            }.get(items[0][1].strip().removeprefix("pmu_skip="))
            if reason:
                return mark("SKIP", reason)
        return mark("SKIP", _skip_reason(case, params))
    if any(code in (124, 137, 143) for code in codes):
        return mark("TIMEOUT", "板端超时或进程被中止")
    if 70 in codes:
        return mark("ERROR", "编译或链接失败，详见私有执行日志")
    if case == "rv64i" and 78 not in codes:
        targets = re.findall(r"^INS ([a-z0-9_.]+) (PASS|FAIL)$", items[0][1], re.MULTILINE)
        states = dict(targets)
        out["instructions"] = [{"name": n, "status": states.get(n, "NOT_RUN")} for n in names]
        if not names or len(targets) != len(states) or set(states) != set(names):
            return mark("ERROR", "运行指令集合与智远 rv64i-I 清单不一致")
        if "FAIL" in states.values():
            return mark("FAIL", "部分指令与预期不符")
    if any(code in (1, 132, 135, 139) for code in codes):
        return mark("FAIL", "自检返回失败或程序异常终止")
    if 78 in codes:
        return mark("PARTIAL", "热区达到 85 °C，已停止后续测试负载")
    if any(codes):
        return mark("ERROR", "运行环境错误或采样不完整")
    expected = params["samples"] if case in MULTI else 1
    if len(items) != expected:
        return mark("ERROR", f"应有 {expected} 轮，实际收到 {len(items)} 轮")
    samples = defaultdict(list)
    try:
        for _, text in items:
            if case == "architecture":
                out["pagesize"] = int(_match(text, r"^pagesize=(\d+)$"))
                if not re.search(r"^hwcap=[a-f0-9]+$", text, re.MULTILINE):
                    raise Problem("未记录 HWCAP")
            for metric, value in _values(case, text, params).items():
                samples[metric].append(value)
    except Problem as exc:
        return mark("FAIL" if "校验" in str(exc) or "自检" in str(exc) else "ERROR", str(exc))
    out["metrics"] = [_stats(label, values) for label, values in samples.items()]
    return out


def assess(proc: Process, params, names, *, cases=None):
    frames, finished, temps, fs = _frames(proc.out)
    expected = set(CASES if cases is None else cases)
    if not expected or not expected <= CASES.keys() or frames.keys() - expected:
        raise Problem("采集结果与指定测试范围不符")
    if ("coremark" in expected) != ("coremark_test" in expected):
        raise Problem("CoreMark 性能和自检须配对执行")
    tests = [_result(key, frames[key], params, names) for key in CASES if key in expected]
    by_id = {test["id"]: test for test in tests}
    if ("coremark" in expected and by_id["coremark_test"]["status"] != "PASS"
            and by_id["coremark"]["status"] == "PASS"):
        by_id["coremark"].update(status="PARTIAL", reason="配套验证未通过，迭代率已排除", metrics=[])
    if proc.code or not finished or any(not frames[key] for key in expected):
        tests.append({
            "id": "transport", "category": "执行", "label": "采集完整性",
            "method": "检查进程退出码和完整记录", "metrics": [],
            "status": "TIMEOUT" if proc.timed_out else "ERROR",
            "reason": {40: "架构在执行前发生变化", 41: "板端缺少必要工具",
                       42: "板端临时目录或文件创建失败", 124: "控制端等候超时",
                       255: "SSH 会话中断"}.get(proc.code, "结果流中断或缺少必要记录"),
        })
    return tests, {
        "filesystem": fs, "peak_temperature": max(temps) if temps else None,
        "temperature_samples": len(temps), "finished": finished,
        "thermal_stop": any(rc == 78 for items in frames.values() for rc, _ in items),
    }


def metrics(device):
    return {m["id"]: m for test in device.get("tests", []) for m in test["metrics"]
            if test["status"] == "PASS"}
