"""Render offline, printable Chinese reports without user-controlled markup or runtime CDNs."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from .results import metrics, sample_stats

ASSETS = Path(__file__).parent / "assets"
STATES = {
    "PASS": "通过", "FAIL": "失败", "ERROR": "执行异常", "TIMEOUT": "超时", "PARTIAL": "部分完成",
    "SKIP": "跳过", "NOT_RUN": "未执行", "N/A": "不适用", "INFRA_ERROR": "环境错误", "UNKNOWN": "未判定",
    "CRASH": "进程异常", "NOFINISH": "缺少结束标记",
}
KINDS = {"qemu": "QEMU 模拟", "linux": "Linux 设备", "plan": "离线计划", "jtag": "JTAG 上板",
         "import": "导入记录"}
PROFILES = {"quick": "快速档", "standard": "标准档", "extended": "扩展档", "ats": "智远 ATS 向量测试"}
SOURCES = {"catalog": "指令目录", "plan": "官方计划表", "offline": "离线校验", "summary": "导入日志",
           "simulator": "QEMU 裸机模拟 · Sail 参考签名",
           "hardware": "JTAG 执行", "evidence": "导入证据"}
NAMES = {"k1": "SpacemiT K1", "k3": "SpacemiT K3", "dp1000": "UR-DP1000", "shared": "RV64 通用",
         "auto": "未识别"}
SECTIONS = ["指令集", "架构", "固件", "兼容性", "性能", "稳定性", "执行"]
BRAND = """<svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true">
<rect width="32" height="32" rx="8" fill="#123747"/>
<path d="M7 9h11a5 5 0 0 1 0 10h-3l6 6h-5l-9-9h11a2 2 0 1 0 0-4H7z" fill="white"/>
<path d="m20 19 3 3 5-9h-4z" fill="#54e2b4"/></svg>"""
ARROW = """<svg width="15" height="15" viewBox="0 0 20 20" aria-hidden="true">
<path d="M4 10h12m-5-5 5 5-5 5" fill="none" stroke="currentColor" stroke-width="1.7"
stroke-linecap="round" stroke-linejoin="round"/></svg>"""
PRINT = """<svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true">
<path d="M5 7V2h10v5M5 14H2V7h16v7h-3M5 11h10v7H5zM14 9h1" fill="none" stroke="currentColor"
stroke-width="1.5" stroke-linejoin="round"/></svg>"""


def e(text):
    return escape(str(text), quote=True)


def fmt(value):
    if value is None:
        return "—"
    if abs(value) >= 1000:
        return f"{value:,.1f}"
    if 0 < abs(value) < 0.001:
        return f"{value:.2g}"
    return f"{value:,.3f}".rstrip("0").rstrip(".")


def stamp(utc):
    t = datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8)))
    return t.strftime("%Y-%m-%d %H:%M:%S")


def tag(status):
    key = status if status in STATES else "UNKNOWN"
    return f'<span class="tag {key.replace("/", "")}"><i></i>{STATES[key]}</span>'


def _badge_counts(counts):
    return "".join(f'<span class="counter">{tag(key)}<b>{e(n)}</b></span>'
                   for key, n in counts.items() if n)


def _page(title, body, *, history=False):
    style = (ASSETS / "report.css").read_text(encoding="utf-8")
    script = (ASSETS / "report.js").read_text(encoding="utf-8")
    home = "./index.html" if history else "../../index.html"
    tools = "" if history else (
        '<a class="back" href="../../index.html">所有批次</a><a href="report.md" download>Markdown</a>'
        '<a href="report.json" download>JSON</a><a href="metrics.csv" download>CSV</a>'
        f'<button type="button" id="print">{PRINT}打印 / PDF</button>'
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{e(title)} · RISCV-Performance</title>
<style>{style}</style></head><body>
<header class="top"><div class="container"><a class="brand" href="{home}">{BRAND}RISCV-Performance</a>
<nav aria-label="报告工具">{tools}</nav></div></header>
<main class="container">{body}</main>
<footer class="container"><span>RISCV-Performance</span><span>时间采用 UTC+8 · 原始证据仅在控制端留存</span></footer>
<script>{script}</script></body></html>"""


def _coverage(board):
    isa = board["isa"]
    counts = isa.get("instruction_counts", {})
    total = sum(counts.values()) - counts.get("N/A", 0)
    recorded = total - counts.get("NOT_RUN", 0)
    return counts, total, recorded


def _heading(board):
    info = board["info"]
    extras = []
    if info:
        extras = [
            f'{info.get("cores", "—")} 核', f'{fmt(info.get("memory_kib", 0) / 1024)} MiB',
            "Linux " + info.get("kernel", ""),
            (board.get("ats") or {}).get("compiler") or
            (info.get("compiler", "") + " " + info.get("compiler_version", "")).strip(),
        ]
    platform = NAMES.get(board["platform"], board["platform"])
    result = f"""<div class="device-heading">
    <div><div class="meta">{e(KINDS[board["kind"]])} &nbsp; / &nbsp; {e(platform)}</div>
    <h2>{e(board["id"])} {tag(board["status"])}</h2>
    <div class="minor">{e("  ·  ".join(filter(None, extras)) or board.get("group", "Damo RV ATS"))}</div></div>
    <div class="elapsed">耗时 <b>{fmt(board["seconds"])}</b> 秒</div></div>"""
    if board["kind"] == "qemu":
        result += '<div class="banner"><b>模拟环境</b> 本批次用于验证流程。下列数据不代表实体芯片性能。</div>'
    elif board["kind"] == "plan":
        result += '<div class="banner"><b>离线计划</b> 此页只展示智远测试范围，未产生板端成绩。</div>'
    elif board["kind"] == "import":
        result += '<div class="banner"><b>历史证据</b> 页首时间为导入时间，原始运行时间以实验室记录为准。</div>'
    for error in board["errors"]:
        result += f'<div class="banner risk"><b>{e(error["stage"])}</b> {e(error["reason"])}</div>'
    return result


def _summary(board):
    counts, total, _ = _coverage(board)
    tests = board["tests"]
    passed = board["counts"].get("PASS", 0)
    smoke = next((t.get("instructions", []) for t in tests if t["id"] == "rv64i"), [])
    isa = board["isa"]
    num_elf = sum(isa.get("elf_counts", {}).values())
    good = sum(r["status"] == "PASS" for r in smoke)
    act4 = ("ACT4 指令通过", str(counts.get("PASS", 0)) if total else "—", f"/ {total}" if total else "",
            f'{counts.get("NOT_RUN", 0)} 项未执行')
    if total and counts.get("NOT_RUN", 0) == total:
        act4 = ("ACT4 指令验证", "未执行", "", f"{total} 个适用目标")
    if tests:
        items = [
            ("首轮 Linux 通过" if board.get("retest") else "Linux 测试通过", str(passed), f"/ {len(tests)}",
             f'{board["counts"].get("SKIP", 0)} 项跳过'),
            ("用户态指令通过", str(good) if smoke else "—", f"/ {len(smoke)}" if smoke else "", "RV64I 基础检查"),
            act4,
            ("性能指标", str(sum(m["direction"] != "context" for m in metrics(board).values())), "项",
             "首轮通过校验的指标" if board.get("retest") else "通过校验的指标"),
        ]
    else:
        items = [
            ("指令目标", str(sum(counts.values())) if counts else "—", "", "含平台不适用项"),
            ("适用目标", str(total) if counts else "—", "", f'{counts.get("N/A", 0)} 项不适用'),
            act4,
            ("ELF 记录", str(isa.get("recorded", 0)) if num_elf else "—",
             f"/ {num_elf}" if num_elf else "", "日志记录 / 清单总数"),
        ]
    return _cards(items)


def _cards(items):
    cards = "".join(f'<div><span>{e(title)}</span><strong>{e(value)} <small>{e(suffix)}</small></strong>'
                    f'<span>{e(detail)}</span></div>' for title, value, suffix, detail in items)
    return f'<div class="stats">{cards}</div>'


def _sample_chart(m):
    values = m["samples"]
    if len(values) < 2:
        return '<span class="single">单次</span>'
    maximum = max(values)
    coords = [(4 + 84 * i / (len(values) - 1), 29 - 25 * n / maximum) for i, n in enumerate(values)]
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.7"/>' for x, y in coords)
    points = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    samples = " / ".join(fmt(n) for n in values)
    return f"""<svg viewBox="0 0 92 32" class="spark" role="img" aria-label="{e(samples)}">
    <title>{e(samples)}</title><path d="M3 29H89" stroke="#d6dfdf"/>
    <polygon fill="#e3f5f0" points="4,29 {points} 88,29"/><polyline points="{points}" fill="none"
    stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>{dots}</svg>"""


def _measurements(board):
    """Keep each phase's samples independent and show paired values next to one another."""
    groups = {}
    for phase, run in (("initial", board), ("retest", board.get("retest", {}))):
        for test in run.get("tests", []):
            if test["status"] != "PASS":
                continue
            for m in test["metrics"]:
                if not {"stddev", "count", "mean"} <= m.keys():  # Older v1 reports omit these.
                    m = m | sample_stats(m["samples"])
                groups.setdefault((test["id"], m["id"]), []).append((phase, test, m))
    for rows in groups.values():
        yield from rows


def _comparisons(board):
    """Include failed runs, incomplete follow-ups and checks that have no numeric metric."""
    follow = board.get("retest", {})
    first = {t["id"]: t for t in board["tests"]}
    second = {t["id"]: t for t in follow.get("tests", [])}
    triggers = follow.get("triggers", {})
    for key in dict.fromkeys([*triggers, *second]):
        yield key, first.get(key, {}), second.get(key, {}), triggers.get(key, "")


def _retest_context(follow):
    parts = []
    if follow.get("source_id"):
        parts.append(f'首轮批次 {follow["source_id"]}')
    parts.extend((f'重复采样项目计划补测 {follow["samples"]} 轮', f'变异系数阈值 {fmt(follow["cv_threshold"])}%'))
    obs = follow.get("observations", {})
    if obs.get("peak_temperature") is not None:
        parts.append(f'补测峰值温度 {fmt(obs["peak_temperature"])} °C')
    if obs.get("filesystem"):
        parts.append(f'补测文件系统 {obs["filesystem"]}')
    return " · ".join(parts)


def _retest(board):
    follow = board.get("retest")
    if not follow:
        return ""
    rows = []
    for key, first, second, trigger in _comparisons(board):
        label = second.get("label") or first.get("label", key)
        reason = second.get("reason")
        note = f'<div class="reason">{e(reason)}</div>' if reason else ""
        rows.append(f'<tr><td>{e(label)}</td><td>{tag(first["status"]) if first else "—"}</td>'
                    f'<td>{tag(second.get("status", "NOT_RUN"))}</td><td>{e(trigger)}{note}</td></tr>')
    table = ""
    if rows:
        table = f"""<div class="scroll"><table class="checks"><thead><tr><th>项目</th><th>首轮</th>
        <th>补测</th><th>触发原因与结果</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>"""
    reason = follow.get("reason") or ("" if follow.get("tests") else "未收到补测结果")
    note = f'<p class="context">{e(reason)}</p>' if reason else ""
    return f"""<section class="box retest"><div class="section-title"><h3>补测对照</h3>
    {tag(follow["status"])}</div><p class="context">{e(_retest_context(follow))}</p>{table}{note}</section>"""


def _performance(board):
    measurements = list(_measurements(board))
    if not measurements:
        return ""
    rows = []
    any_baseline = any("change_pct" in m for _, _, m in measurements)
    threshold = board.get("retest", {}).get("cv_threshold", 10)
    keys = ("coremark", "cpu", "pmu", "stream", "memory", "system", "lmbench", "file", "rvv", "stress")
    for key in keys:
        for phase, test, m in measurements:
            if test["id"] != key:
                continue
            direction = {"higher": "↑", "lower": "↓", "context": ""}[m["direction"]]
            name = e(m["label"])
            if key == "stream":
                name = "STREAM · " + name
            if board.get("retest"):
                name = ("补测" if phase == "retest" else "首轮") + " · " + name
            cv = m["cv_pct"]
            dispersion = "—" if cv is None else fmt(cv) + "%"
            cls = ' class="noisy"' if cv is not None and cv >= threshold else ""
            delta = ""
            if any_baseline:
                delta = "<td>—</td>"
                if "change_pct" in m:
                    suffix = "improve" if m["gain_pct"] >= 0 else "decline"
                    delta = f'<td class="{suffix}">{m["change_pct"]:+.2f}%</td>'
            samples = " · ".join(fmt(n) for n in m["samples"])
            count = f'{m["count"]} 轮 ' if m["count"] > 1 else ""
            rows.append(f"""<tr class="phase-{phase}">
            <td><details><summary>{name} <span class="direction">{direction}</span></summary>
            <div class="samples">{e(test["method"])}<br>采样值 {e(samples)}</div></details></td>
            <td class="value">{fmt(m["median"])} <span>{e(m["unit"])}</span></td>
            <td>{count}{_sample_chart(m)}</td><td>{fmt(m["min"]) + " – " + fmt(m["max"]) if m["count"] > 1 else "—"}</td>
            <td{cls}>{dispersion}</td><td>{fmt(m["mean"])} / {fmt(m["stddev"])}</td>{delta}</tr>""")
    th = "<th>变化</th>" if any_baseline else ""
    change = " 变化按本轮中位数相对基线计算，绿色表示改善。" if any_baseline else ""
    return f"""<section class="box measurement"><div class="section-title">
    <h3>性能与负载</h3><span>↑ 越高越好　↓ 越低越好</span></div>
    <div class="scroll"><table class="numbers"><thead><tr><th>指标</th><th>中位数</th><th>逐轮采样</th>
    <th>最小 – 最大</th><th>变异系数</th><th>平均值 / 总体标准差</th>{th}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>
    <p class="caption"><span class="screen">展开指标可查看方法和原始数值。</span>各行独立统计，单次采样不计算标准差和变异系数。
    每条折线以零为起点，按本行最大值缩放。橙色标出变异系数 ≥ {fmt(threshold)}% 的项目。{change}</p></section>"""


def _filters(placeholder, states):
    options = "".join(f'<option value="{e(k)}">{e(STATES[k])}</option>' for k in STATES if k in states)
    return f"""<div class="filters">
    <input type="search" placeholder="{e(placeholder)}" aria-label="{e(placeholder)}">
    <select aria-label="筛选状态"><option value="">全部状态</option>{options}</select>
    <span class="matches" aria-live="polite"></span></div>"""


def _tests(board):
    if not board["tests"]:
        return ""
    rows = []
    for group in SECTIONS:
        for test in board["tests"]:
            if test["category"] != group:
                continue
            reason = f'<div class="reason">{e(test["reason"])}</div>' if test["reason"] else ""
            rows.append(f"""<tr data-status="{e(test["status"])}"><td>{e(group)}</td>
            <td><b>{e(test["label"])}</b></td><td>{tag(test["status"])}</td>
            <td>{e(test["method"])}{reason}</td></tr>""")
    title = "首轮 Linux 检查明细" if board.get("retest") else "Linux 检查明细"
    return f"""<section class="box filterable linux-tests"><div class="section-title"><h3>{title}</h3>
    <div class="counts">{_badge_counts(board["counts"])}</div></div>
    {_filters("搜索项目或方法", board["counts"])}
    <div class="scroll"><table class="checks"><thead><tr><th>维度</th><th>项目</th><th>结果</th><th>依据与说明</th></tr>
    </thead><tbody>{"".join(rows)}</tbody></table></div></section>"""


def _isa(board):
    isa = board["isa"]
    if not isa:
        return ""
    counts, _, _ = _coverage(board)
    smoke = {}
    for test in board["tests"]:
        if test["id"] == "rv64i":
            smoke = {r["name"]: r["status"] for r in test.get("instructions", [])}
    rows = []
    instructions = {row["name"]: row for row in isa["instructions"]}
    for name in dict.fromkeys([*instructions, *smoke]):
        row = instructions.get(name)
        state = row["status"] if row else ""
        files = row["elfs"] if row else []
        if files:
            links = "".join(f'<div>{tag(isa["elfs"][p])} <code>{e(p)}</code></div>' for p in files)
            files_cell = f'<details><summary>{len(files)} 个 ELF</summary>{links}</details>'
        else:
            files_cell = "—"
        linux_col = "<td>" + (tag(smoke[name]) if name in smoke else "—") + "</td>" if smoke else ""
        search = f"{state} {smoke.get(name, '')}".strip()
        rows.append(f'<tr data-status="{e(search)}"><td><code>{e(name)}</code></td>{linux_col}'
                    f'<td>{tag(state) if state else "—"}</td><td>{files_cell}</td></tr>')
    states = set(counts) | set(smoke.values())
    linux_head = "<th>用户态检查</th>" if smoke else ""
    verified = " · 证据哈希已核对" if isa.get("verified") else ""
    print_rows = ""
    if len(instructions) <= 80:
        for state in counts:
            names = " ".join(n for n, row in instructions.items() if row["status"] == state)
            print_rows += f'<div class="print-list">{tag(state)} <code>{e(names)}</code></div>'
    else:
        failed = " ".join(n for n, row in instructions.items() if row["status"] not in ("PASS", "NOT_RUN", "N/A"))
        if failed:
            print_rows = f'<div class="print-list">待复核指令 <code>{e(failed)}</code></div>'
    msg = (f'已选 {isa["selected"]} 个 ELF，日志记录 {isa["recorded"]} 个。'
           if isa["elf_counts"] and isa["source"] not in ("plan", "offline")
           else "仅列出指令清单，暂无 ELF 快照。" if not isa["elf_counts"] else "")
    return f"""<section class="box isa-summary"><div class="section-title">
    <h3>智远指令集验证</h3>{tag(isa["status"])}</div>
    <p class="context"><code>{e(board["group"])}</code> · {e(SOURCES[isa["source"]])}{verified}　{e(msg)}</p>
    <div class="isa-stats"><span>ACT4 指令</span><div class="counts">{_badge_counts(counts)}</div></div>
    <div class="isa-stats"><span>ELF 文件</span><div class="counts">{_badge_counts(isa["elf_counts"]) or "—"}</div></div>
    <div class="print-only">{print_rows}</div>
    <p class="caption">用户态检查独立运行，不能替代 Sail 参考签名和实板验证。ACT4 仅在关联 ELF 全部通过时计为通过。平台不适用项单独列出。</p>
    <details class="expand filterable"><summary>逐条核对指令与 ELF <span>共 {len(rows)} 行</span></summary>
    {_filters("搜索指令或 ELF", states)}
    <div class="scroll limit"><table class="instructions"><thead><tr><th>指令</th>{linux_head}
    <th>智远 ACT4</th><th>映射文件</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></details></section>"""


def _cpu_scope(info):
    """A session may be allowed to run on only one of several CPU groups."""
    entries = []
    for key, label in (("cpu_online", "在线 CPU"), ("cpu_allowed", "会话允许 CPU")):
        if info.get(key):
            entries.append((label, info[key]))
    for group in info.get("cpu_groups", []):
        scope = f'可用 {group["allowed"]}' if group["allowed"] else "本会话不可用"
        entries.append((f'CPU {group["online"]}', f'marchid {group["marchid"]} · {scope}'))
    return entries


def _environment(board, data):
    info, params, obs = board["info"], board["parameters"], board["observations"]
    is_ats = data["profile"] == "ats"
    ats = board.get("ats") or {}
    entries = []
    if info:
        entries += [
            ("系统", " ".join([info.get("os", "Linux"), info.get("os_version", ""), info["arch"]])),
            ("可用核数", str(info.get("available_cores", info.get("cores", "—")))),
            ("可用内存", f'{fmt(info["free_kib"]/1024)} MiB' if "free_kib" in info else "—"),
            ("MMU", info.get("mmu", "—")),
            ("调频策略", info.get("scaling_governor", "—")),
            ("起始负载", info.get("load1", "—")),
            ("固件接口", " · ".join(label for k, label in [
                ("devicetree", "DT"), ("acpi", "ACPI"), ("smbios", "SMBIOS"), ("efi", "UEFI")
            ] if info.get(k)) or "未发现"),
            ("KVM 节点", "可见" if info.get("kvm") else "未发现"),
        ]
        entries.extend(_cpu_scope(info))
    if is_ats:
        entries += [(label, f"{ats[key]}{unit}") for key, label, unit in (
            ("runtime", "运行参数 runtime", ""), ("seed", "随机种子", ""), ("timeout", "单例超时", " 秒")
        ) if ats.get(key) is not None]
    elif params:
        entries += [("并行线程", params["workers"]), ("重复采样", f'{params["samples"]} 轮'),
                    ("单数组", f'{params["memory_mib"]} MiB'),
                    ("临时文件", f'{params["file_mib"]} MiB · {obs.get("filesystem", "—")}'),
                    ("热区采样峰值", f'{fmt(obs["peak_temperature"])} °C' if obs.get("peak_temperature") else "无读数")]
    hardware = ""
    if entries:
        listing = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in entries)
        isa = f'<details><summary>内核声明的 ISA</summary><code>{e(info["isa"])}</code></details>' if info.get("isa") else ""
        hardware = f'<section class="box"><h3>运行环境</h3><dl>{listing}</dl>{isa}</section>'
    fw = data["framework"]
    versions = [("Agent", data["version"]), ("智远", fw["revision"][:12])]
    if is_ats:
        versions.append(("Damo RV ATS", (ats.get("revision") or "—")[:12]))
        if ats.get("compiler"):
            versions.append(("测试程序编译器", ats["compiler"]))
    else:
        versions.append(("ACT4", fw["act4"][:12]))
    for key, label in (("gcc_version", "GCC"), ("clang_version", "Clang")):
        if info.get(key):
            versions.append((("板端 " if is_ats else "") + label, info[key]))
    for key, label in (("qemu_version", "QEMU"), ("reference", "参考配置")):
        if board["isa"].get(key):
            versions.append((label, board["isa"][key]))
    repeat = board.get("retest", {}).get("parameters", {})
    for key, label in (("coremark_revision", "CoreMark"), ("stream_revision", "STREAM"),
                       ("lmbench_revision", "lmbench")):
        if revision := params.get(key) or repeat.get(key):
            versions.append((label, revision[:12]))
    if headers := params.get("tirpc_headers_sha256") or repeat.get("tirpc_headers_sha256"):
        versions.append(("libtirpc 头文件摘要", headers[:12]))
    rows = "".join(f"<dt>{e(k)}</dt><dd><code>{e(v)}</code></dd>" for k, v in versions)
    notes = "".join(f"<li>{e(note)}</li>" for note in board["notes"] if not (
        board["kind"] == "qemu" and note.startswith("仅验证工具链")))
    advise = f'<section class="box notes"><h3>结果解读</h3><ul>{notes}</ul></section>' if notes else ""
    hashes = [("原始证据清单", board["evidence_sha256"])]
    if board.get("retest", {}).get("source_evidence_sha256"):
        hashes.append(("首轮证据清单", board["retest"]["source_evidence_sha256"]))
    printed = "".join(f'<p class="print-only caption">{e(label)} SHA-256　<code>{e(value)}</code></p>'
                      for label, value in hashes)
    if is_ats:
        hashes += [("智远命令入口", fw.get("cli_sha256")), ("板端运行脚本", ats.get("runner_sha256"))]
    evidence = "".join(f"<div>{e(label)} SHA-256<code>{e(value)}</code></div>" for label, value in hashes if value)
    return f"""<aside>{advise}{hardware}<section class="box"><h3>版本与证据</h3>
    <dl>{rows}</dl><details><summary>原始证据摘要</summary>{evidence}</details>
    {printed}
    <a href="SHA256SUMS" download>报告校验清单 {ARROW}</a></section></aside>"""


def _batch(devices):
    """A concise, comparable inventory summary without treating unmeasured values as zero."""
    if len(devices) < 2:
        return ""
    rows = []
    for i, board in enumerate(devices):
        counts, applicable, _ = _coverage(board)
        total = sum(counts.values())
        isa = board["isa"]
        elf = sum(isa.get("elf_counts", {}).values())
        passed = counts.get("PASS", 0) if (isa.get("recorded") or isa.get("build_failed")) else "—"
        model = NAMES.get(board["platform"], board["platform"])
        rows.append(f"""<tr><td><a href="#device-{i}">{e(board["id"])}</a></td>
        <td>{e(model)} · {e(KINDS[board["kind"]])}</td><td><code>{e(board["group"])}</code></td>
        <td>{total or "—"}</td><td>{applicable if total else "—"}</td>
        <td>{counts.get("N/A", 0) if total else "—"}</td><td>{elf or "—"}</td><td>{passed}</td>
        <td>{tag(board["status"])}</td></tr>""")
    table = f"""<section class="box matrix"><h3>批次概览</h3><div class="scroll">
    <table><thead><tr><th>设备</th><th>平台与来源</th><th>指令组</th><th>目标指令</th>
    <th>适用</th><th>不适用</th><th>清单 ELF</th><th>ACT4 指令通过</th><th>整体状态</th></tr></thead>
    <tbody>{"".join(rows)}</tbody></table></div>
    <p class="caption">点击设备名称查看详情。一个 ELF 可以覆盖多条指令，指令也可能关联多个 ELF。破折号表示没有记录。</p>"""
    measured = [d for d in devices if d["kind"] == "linux" and metrics(d)]
    if len(measured) >= 2:
        header = "".join(f'<th>{e(d["id"])}</th>' for d in measured)
        cases = [metrics(d) for d in measured]
        by_name = {name: m for group in cases for name, m in group.items() if m["direction"] != "context"}
        values = []
        for key, row in by_name.items():
            cells = "".join(f'<td>{fmt(group[key]["median"]) if key in group else "—"}</td>' for group in cases)
            direction = "↑" if row["direction"] == "higher" else "↓"
            values.append(f'<tr><td>{e(row["label"])} {direction} · {e(row["unit"])}</td>{cells}</tr>')
        table += f"""<details class="compare"><summary>同批次 Linux 设备指标</summary>
        <div class="scroll"><table><thead><tr><th>指标与单位</th>{header}</tr></thead>
        <tbody>{"".join(values)}</tbody></table></div>
        <p class="caption">各列为本轮中位数，仅列实机路径上校验通过的指标。比较前请核对线程数、工作集、文件系统和编译环境。</p></details>"""
    return table + "</section>"


def _scope(board):
    if board["kind"] == "plan":
        return """<section class="box scope"><h3>如何使用这份计划</h3>
        <p>清单来自智远当前注册的测试组。已知映射会列出 ELF 文件，只有指令目录时会保留空缺。
        完成目标平台的构建和准备后，可在专用调试主机执行，或导入该板的智远运行记录。</p></section>"""
    if not board["tests"]:
        return """<section class="box scope"><h3>评测边界</h3>
        <p>本页仅汇总收到的智远执行记录。证据校验用于检查文件一致性，设备身份和原始运行条件需结合实验室记录确认。</p></section>"""
    return """<section class="box scope"><h3>评测边界</h3>
    <p>结果仅对应本批次配置。Linux 侧覆盖可见接口、用户态行为和有限时长的负载。未做整机规范认证、完整启动链验证或长期可靠性鉴定。</p>
    <p>微基准使用 -O2，FP64 禁用浮点收缩。基于 STREAM 的测量使用 -O3 单线程配置，未验证官方发布规则。CoreMark 使用 -O2 和独立校验种子。所有数据仅供工程分析。</p>
    </section>"""


ATS_TITLE = "智远 Damo RV ATS 向量测试"
ATS_SUITES = {
    "vx": "基础向量运算", "zvbb": "向量位操作", "zvbc": "无进位乘法",
    "zvkg": "GCM 乘加", "zvkned": "AES 轮运算", "zvknh": "SHA-2",
    "zvksed": "SM4 轮运算", "zvksh": "SM3",
}
ATS_SUITE_COLUMNS = ("套件", "测试范围", "结果", "通过 / 计划", "失败", "异常", "未执行")
ATS_CASE_FIELDS = {
    "suite": "套件", "name": "用例", "status": "判定", "iterations": "迭代次数",
    "expected_illegal": "预期非法", "errors": "错误行", "rc": "退出码", "elapsed_s": "耗时（秒）",
    "diagnostic": "首条错误分类",
}
ATS_SCOPE = ("本批次使用智远的 Linux 用户态向量套件。vx 覆盖基础向量运算，其他套件分别验证可选扩展。"
             "支持 V 扩展的设备也可能缺少部分可选扩展。判断失败原因时应核对内核声明、硬件规格和逐例日志。"
             "本批次未执行裸机 ACT4 或特权架构验证。")
ATS_TOTALS = "异常包括超时、进程异常和缺少结束标记。通过率以本批次的计划用例数为分母。"
ATS_METHOD = ("“预期非法”是测试程序预期触发非法指令的次数，单独计数。错误行统计程序报告的错误，"
              "退出码为 0 仍可能判为失败。按首条错误分类，破折号表示无记录或不适用。")


def _ats_stats(ats):
    counts = ats.get("counts", {})
    expected = ats.get("expected")
    passed = counts.get("PASS", 0)
    run = sum(counts.values()) - counts.get("NOT_RUN", 0)
    suites = ats.get("suites", [])
    return [
        ("用例通过率", f"{passed / expected:.2%}" if expected else "—", "", "通过用例 / 计划用例"),
        ("已执行用例", run, f" / {expected}" if expected else "", "含失败及异常"),
        ("通过用例", passed if run else "—", "", f'{counts.get("FAIL", 0)} 个判为失败' if run else "无运行记录"),
        ("通过套件", sum(s["status"] == "PASS" for s in suites) if suites else "—",
         f" / {len(suites)}" if suites else "", "套件内全部用例通过"),
    ]


def _ats_suite_rows(ats):
    for suite in ats.get("suites", []):
        counts = suite.get("counts", {})
        issues = sum(counts.get(k, 0) for k in ("TIMEOUT", "CRASH", "NOFINISH"))
        yield (suite["id"], ATS_SUITES.get(suite["id"], "—"), suite["status"],
               f'{counts.get("PASS", 0)} / {suite["expected"]}', counts.get("FAIL", 0), issues,
               counts.get("NOT_RUN", 0))


def _ats_case_rows(ats):
    for case in ats.get("cases", []):
        yield tuple(case.get(k) for k in ATS_CASE_FIELDS)


def _ats_table(columns, rows, css):
    head = "".join(f"<th>{label}</th>" for label in columns)
    body = []
    for row in rows:
        cells = []
        for i, val in enumerate(row):
            cell = tag(val) if i == 2 else e(val if val is not None else "—")
            cells.append(f'<td data-label="{columns[i]}">{cell}</td>')
        body.append(f'<tr data-status="{e(row[2])}">{"".join(cells)}</tr>')
    return f'<table class="{css}"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def _ats_panel(board, data):
    ats = board.get("ats") or {}
    counts = ats.get("counts", {})
    dist = "".join(f'<span class="{key}" style="flex:{int(counts[key])}"></span>'
                   for key in STATES if counts.get(key))
    suites = _ats_table(ATS_SUITE_COLUMNS, _ats_suite_rows(ats), "ats-suites")
    if not ats.get("suites"):
        suites = '<p class="context">未收到套件结果，请查看执行状态与环境记录。</p>'
    cases = ""
    if ats.get("cases"):
        cases = f"""<section id="ats-cases" class="box filterable ats-details">
        <div class="section-title"><h3>逐例结果</h3><span>原始判定见 CSV</span></div>
        {_filters("搜索套件或用例", counts)}
        <div class="scroll limit">{_ats_table(tuple(ATS_CASE_FIELDS.values()), _ats_case_rows(ats), "ats-cases")}</div>
        <p class="caption">{ATS_METHOD}</p></section>"""
    jump = f'<a href="#ats-cases" class="screen">查看逐例结果 {ARROW}</a>' if cases else ""
    return f"""<article id="device-0" data-panel="0">
    <section class="box overview">{_heading(board)}{_cards(_ats_stats(ats))}</section>
    <div class="layout"><div class="column"><section class="box">
    <div class="section-title"><h3>套件汇总</h3>{jump}</div>
    <div class="ats-distribution" aria-hidden="true">{dist}</div>
    <div class="counts ats-counts">{_badge_counts(counts)}</div>
    <div class="scroll">{suites}</div><p class="caption">{ATS_TOTALS}</p></section>
    <section class="box scope"><h3>如何解读</h3><p>{ATS_SCOPE}</p></section>
    </div>{_environment(board, data)}</div>{cases}</article>"""


def html_report(data):
    devices = data["devices"]
    if data["profile"] == "ats":
        body = f"""<div class="page-title"><h1>{ATS_TITLE}</h1>
        <div class="minor">{stamp(data["started"])} UTC+8　·　Linux 用户态　·　SSH</div>
        <code>{e(data["id"])}</code></div>{_ats_panel(devices[0], data)}"""
        return _page(ATS_TITLE, body)
    title = "智远测试计划" if all(d["kind"] == "plan" for d in devices) else "RISC-V 评测报告"
    links, panels = [], []
    for i, board in enumerate(devices):
        links.append(f'<a href="#device-{i}" data-device="{i}">{e(board["id"])} {tag(board["status"])}</a>')
        full = ' class="full-report"' if len(metrics(board)) >= 8 and len(board["tests"]) > 12 else ""
        panels.append(f"""<article id="device-{i}" data-panel="{i}"{full}>
        <section class="box overview">{_heading(board)}{_summary(board)}</section>
        <div class="layout"><div class="column">
        {_performance(board)}{_retest(board)}{_tests(board)}{_isa(board)}{_scope(board)}
        </div>{_environment(board, data)}</div></article>""")
    tabs = f'<nav class="device-list" aria-label="选择设备">{"".join(links)}</nav>' if len(links) > 1 else ""
    baseline = f' · 基线 {e(data["baseline"])}' if data.get("baseline") else ""
    body = f"""<div class="page-title"><h1>{title}</h1>
    <div class="minor">{stamp(data["started"])} UTC+8　·　{PROFILES[data["profile"]]}　·　{len(devices)} 台设备{baseline}</div>
    <code>{e(data["id"])}</code></div>{_batch(devices)}{tabs}{"".join(panels)}"""
    return _page(title, body)


def _csv_cell(value):
    # Spreadsheet applications may treat formula prefixes in text as executable expressions.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _csv_rows(board):
    yield from _measurements(board)
    for key, first, second, _ in _comparisons(board):
        for phase, test in (("initial", first), ("retest", second)):
            if not test and phase == "initial":
                continue
            if test.get("status") != "PASS" or not test.get("metrics"):
                yield phase, test or {"id": key, "status": "NOT_RUN", "reason": board["retest"]["reason"]}, {}


def csv_report(data):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    if data["profile"] == "ats":
        writer.writerow(("run_id", "device", "kind", "profile", *ATS_CASE_FIELDS))
        for board in data["devices"]:
            for row in _ats_case_rows(board.get("ats") or {}):
                writer.writerow((data["id"], board["id"], board["kind"], data["profile"], *row))
        return "\ufeff" + output.getvalue()
    writer.writerow(("run_id", "device", "kind", "profile", "case", "metric", "unit", "direction",
                     "median", "min", "max", "cv_pct", "baseline", "change_pct", "samples", "method",
                     "count", "mean", "stddev", "phase", "status", "trigger", "reason", "source_id"))
    for d in data["devices"]:
        follow = d.get("retest", {})
        for phase, test, m in _csv_rows(d):
            row = (data["id"], d["id"], d["kind"], data["profile"], test["id"], m.get("id"),
                   m.get("unit"), m.get("direction"), m.get("median"), m.get("min"), m.get("max"),
                   m.get("cv_pct"), m.get("baseline"), m.get("change_pct"), " ".join(map(str, m.get("samples", []))),
                   test.get("method"), m.get("count"), m.get("mean"), m.get("stddev"), phase, test["status"],
                   follow.get("triggers", {}).get(test["id"]), test.get("reason"), follow.get("source_id"))
            writer.writerow(map(_csv_cell, row))
    return "\ufeff" + output.getvalue()


def _ats_markdown_table(columns, rows):
    yield "| " + " | ".join(columns) + " |"
    yield "|" + "---|" * len(columns)
    for row in rows:
        yield "| " + " | ".join(e(v) if v is not None else "—" for v in row) + " |"


def _ats_markdown(data):
    board = data["devices"][0]
    ats = board.get("ats") or {}
    info = board["info"]
    fw = data["framework"]
    lines = [
        f'# {ATS_TITLE}', "", f'批次 `{data["id"]}` · {stamp(data["started"])} UTC+8',
        "", f'## {board["id"]} · {NAMES.get(board["platform"], board["platform"])} · {STATES[board["status"]]}',
        "", "　·　".join(f"{label} **{value}{tail}**" for label, value, tail, _ in _ats_stats(ats)), "",
    ]
    lines += [f'- {e(err["stage"])} · {e(err["reason"])}' for err in board["errors"]]
    lines += [f"- {e(note)}" for note in board["notes"]]
    lines += ["", ATS_SCOPE, "", "## 套件汇总", "", ATS_TOTALS, "",
              "　·　".join(f"{k} {v}" for k, v in ats.get("counts", {}).items()) or "尚无记录", ""]
    if ats.get("suites"):
        lines.extend(_ats_markdown_table(ATS_SUITE_COLUMNS, _ats_suite_rows(ats)))
    if ats.get("cases"):
        lines += ["", "## 逐例结果", "", ATS_METHOD, ""]
        lines.extend(_ats_markdown_table(tuple(ATS_CASE_FIELDS.values()), _ats_case_rows(ats)))
    lines += ["", "## 运行环境与证据", "",
              *(f"- {e(label)}　{e(value)}" for label, value in _cpu_scope(info)),
              f'- 系统　{info.get("os", "—")} {info.get("os_version", "")} · Linux {info.get("kernel", "—")}',
              f'- 内核 ISA　`{info.get("isa", "—")}`',
              f'- 测试程序编译器　{ats.get("compiler", "—")}',
              f'- 参数　runtime {ats.get("runtime", "—")} · seed {ats.get("seed", "—")} · 超时 {ats.get("timeout", "—")} 秒',
              f'- 智远　`{fw["revision"]}`', f'- Damo RV ATS　`{ats.get("revision", "—")}`',
              f'- 智远命令入口 SHA-256　`{fw.get("cli_sha256", "—")}`',
              f'- 运行脚本 SHA-256　`{ats.get("runner_sha256", "—")}`',
              f'- 原始证据清单 SHA-256　`{board["evidence_sha256"]}`', ""]
    return "\n".join(lines)


def _md_cell(text):
    return " ".join(e(text).replace("|", "&#124;").splitlines())


def _markdown_retest(board):
    follow = board.get("retest")
    if not follow:
        return []
    lines = [f'### 补测对照 · {STATES[follow["status"]]}', "", _md_cell(_retest_context(follow)), ""]
    if follow.get("reason") or not follow.get("tests"):
        lines += [_md_cell(follow.get("reason") or "未收到补测结果"), ""]
    checks = list(_comparisons(board))
    if checks:
        lines += ["| 项目 | 首轮 | 补测 | 触发原因 | 补测说明 |", "|---|---|---|---|---|"]
        for key, first, second, trigger in checks:
            label = second.get("label") or first.get("label", key)
            lines.append(f'| {_md_cell(label)} | {STATES.get(first.get("status"), "—")} | '
                         f'{STATES[second.get("status", "NOT_RUN")]} | {_md_cell(trigger)} | '
                         f'{_md_cell(second.get("reason") or "—")} |')
        lines.append("")
    if follow.get("source_evidence_sha256"):
        lines += [f'首轮证据清单 SHA-256　{_md_cell(follow["source_evidence_sha256"])}', ""]
    return lines


def markdown_report(data):
    if data["profile"] == "ats":
        return _ats_markdown(data)
    title = "# 智远测试计划" if all(d["kind"] == "plan" for d in data["devices"]) else "# RISC-V 评测报告"
    lines = [title, "", (f'批次 \x60{data["id"]}\x60 · {stamp(data["started"])} UTC+8 · '
             f'{PROFILES[data["profile"]]}'), "",
             f'智远版本 \x60{data["framework"]["revision"]}\x60 · ACT4 \x60{data["framework"]["act4"]}\x60', ""]
    if data.get("baseline"):
        lines += [f'基线批次 \x60{data["baseline"]}\x60', ""]
    if len(data["devices"]) > 1:
        lines += ["| 设备 | 平台 | 指令组 | 适用指令 | 不适用 | ELF 清单 | 状态 |", "|---|---|---|---:|---:|---:|---|"]
        for d in data["devices"]:
            counts, applicable, _ = _coverage(d)
            elfs = sum(d["isa"].get("elf_counts", {}).values())
            lines.append(f'| {d["id"]} | {NAMES.get(d["platform"], d["platform"])} | {d["group"]} | '
                         f'{applicable if counts else "—"} | {counts.get("N/A", 0) if counts else "—"} | '
                         f'{elfs or "—"} | {STATES[d["status"]]} |')
        lines.append("")
    for board in data["devices"]:
        lines += [f'## {board["id"]} · {KINDS[board["kind"]]} · {STATES[board["status"]]}', ""]
        if board["kind"] == "qemu":
            lines += ["> QEMU 模拟数据仅验证测试流程，不能用于评价实体板卡性能。", ""]
        if board["kind"] == "plan":
            lines += ["> 离线计划，没有实板运行成绩。", ""]
        for error in board["errors"]:
            lines.append(f'- {e(error["reason"])}')
        info, params = board["info"], board["parameters"]
        if info:
            lines += [(f'Linux {info.get("kernel", "—")} · {info.get("cores", "—")} 核 · '
                      f'{info.get("compiler", "—")} {info.get("compiler_version", "")} · '
                      f'{params.get("samples", "—")} 轮 · {params.get("workers", "—")} 线程'),
                      "", f'内核 ISA \x60{info.get("isa", "—")}\x60', ""]
            if scope := _cpu_scope(info):
                lines += [*(f"- {e(k)}　{e(v)}" for k, v in scope), ""]
            if params:
                lines += [(f'单数组 {params["memory_mib"]} MiB · 临时文件 {params["file_mib"]} MiB · '
                          f'文件系统 {board["observations"].get("filesystem", "—")}'), ""]
        measurements = list(_measurements(board))
        if measurements:
            lines += ["| 阶段 | 指标 | 单位 | 轮数 | 中位数 | 平均值 | 总体标准差 | 最小 – 最大 | 变异系数 | 相对基线 | 逐轮值 |",
                      "|---|---|---|---:|---:|---:|---:|---|---:|---:|---|"]
            for phase, _, m in measurements:
                cv = fmt(m["cv_pct"]) + "%" if m["cv_pct"] is not None else "—"
                change = f'{m["change_pct"]:+.2f}%' if "change_pct" in m else "—"
                label = "首轮" if phase == "initial" else "补测"
                span = f'{fmt(m["min"])} – {fmt(m["max"])}' if m["count"] > 1 else "—"
                lines.append(f'| {label} | {_md_cell(m["label"])} | {_md_cell(m["unit"])} | {m["count"]} | '
                             f'{fmt(m["median"])} | {fmt(m["mean"])} | {fmt(m["stddev"])} | {span} | '
                             f'{cv} | {change} | {" / ".join(fmt(v) for v in m["samples"])} |')
            lines += ["", "基于 STREAM 的带宽测试采用 -O3 单线程，未核验正式提交条件。CoreMark 使用 -O2。", ""]
        lines += _markdown_retest(board)
        if board["tests"]:
            label = "首轮 Linux 测试" if board.get("retest") else "Linux 测试"
            lines += [f"| 维度 | {label} | 状态 | 方法或原因 |", "|---|---|---|---|"]
            for test in board["tests"]:
                lines.append(f'| {test["category"]} | {test["label"]} | {STATES[test["status"]]} | '
                             f'{test["reason"] or test["method"]} |')
            lines.append("")
        isa = board["isa"]
        if isa:
            lines += [f'### 智远 ACT4 · {board["group"]} · {SOURCES[isa["source"]]}', ""]
            if "reference" in isa:
                lines += [f'QEMU {isa.get("qemu_version", "—")} · {isa["reference"]}', ""]
            for label, key in (("指令", "instruction_counts"), ("ELF", "elf_counts")):
                rows = [f"{k} {v}" for k, v in isa[key].items()]
                lines += [f'{label}　{" · ".join(rows) or "无快照"}', ""]
            issues = [r for r in isa["instructions"] if r["status"] not in ("PASS", "NOT_RUN", "N/A")]
            if issues:
                lines += ["| 待复核指令 | 状态 | 关联 ELF |", "|---|---|---|"]
                for row in issues:
                    paths = "、".join(f'\x60{p}\x60' for p in row["elfs"]) or "构建阶段"
                    lines.append(f'| \x60{row["name"]}\x60 | {STATES[row["status"]]} | {paths} |')
                lines.append("")
        lines.extend("- " + note for note in board["notes"])
        lines += ["", f'本地原始证据清单 SHA-256 \x60{board["evidence_sha256"]}\x60', ""]
    lines += ["本报告仅为工程测试记录。用户态检查不等同于 ACT4 实板验证，结果不构成正式认证。", ""]
    return "\n".join(lines)


def history(items):
    rows = []
    for row in items:
        names = " / ".join(d["id"] for d in row["devices"])
        kinds = " · ".join(dict.fromkeys(KINDS[d["kind"]] for d in row["devices"]))
        badges = "".join(tag(status) for status in dict.fromkeys(d["status"] for d in row["devices"]))
        rows.append(f"""<a class="entry" href="runs/{e(row["id"])}/index.html">
        <div><b>{e(names)}</b><span>{e(kinds)} · {PROFILES[row["profile"]]}</span></div>
        <div class="date">{stamp(row["started"])}<code>{e(row["id"])}</code></div>
        <div class="badges">{badges}</div>{ARROW}</a>""")
    return _page("评测档案", f"""<div class="page-title"><h1>RISC-V 评测档案</h1>
    <div class="minor">共 {len(items)} 个批次　·　按开始时间倒序排列</div></div>
    <section class="box history">{"".join(rows)}</section>
    <p class="minor">每份报告包含测试范围、执行状态、指标和校验清单。离线计划与 QEMU 模拟结果均单独标识。</p>""", history=True)
