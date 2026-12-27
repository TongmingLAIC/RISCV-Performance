"""Run pinned Zhiyuan Damo RV ATS through its SSH CLI on RV64 Linux."""
from __future__ import annotations

import csv
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

from . import __version__, ats_build, ats_sources, linux
from .artifacts import controller_lock, seal
from .ats_parse import HEADER, parse_summary
from .common import Problem, dumps, execute, file_digest, record, utc, write
from .zhiyuan import _bash, _keyvals, _verified_files

# This upstream runner launches Linux ELFs. The K3-specific JTAG scripts are bare-metal only.
RUNNER = "XUANTIE-RV/platforms/k1/run-ats.sh"
PLATFORMS = ("k1", "k3")
CLI = "tools/damo-rv-ats"
TEMP_NAME = re.compile(r"/tmp/rvperf\.[a-zA-Z0-9]{8}")


def _connection(device):
    # Read only the two effective fields needed by Zhiyuan. Preserve the SSH
    # alias, including its ProxyJump, nonstandard port and host key settings.
    arg = ["-p", str(device.port)] if device.port else []
    cfg = execute(["ssh", "-G", *arg, "--", device.host], timeout=15)
    fields = {k: v for line in cfg.out.splitlines() for k, _, v in [line.partition(" ")]
              if k in ("user", "port")}
    user, port = fields.get("user", ""), fields.get("port", "")
    if cfg.code or not re.fullmatch(r"[a-zA-Z_0-9][a-zA-Z_0-9.-]*", user) or not port.isdigit():
        raise Problem("无法确定智远 SSH 用户和端口")
    return user, port


# Upstream has explicit DAMO_BOARD_SSH/SCP hooks. Accept exactly its deployment
# and evidence transfers. Discard insecure -o flags and route through the same
# native OpenSSH alias and host-key policy as discovery. No password collection.
_OPTIONS = r"""#!/usr/bin/env bash
set -euo pipefail
export MSYS2_ARG_CONV_EXCL='*'
opts=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10
      -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o ForwardAgent=no
      -o ForwardX11=no -o ClearAllForwardings=yes)
[[ "$RVP_DIR" =~ ^/tmp/rvperf\.[a-zA-Z0-9]{8}$ ]] || exit 41
"""
_SCP = _OPTIONS + r"""
src="${@: -2:1}"
dst="${!#}"
case "$src|$dst" in
    "evidence/board/ats.tgz|$RVP_PAIR:$RVP_DIR/ats.tgz"|\
    "$RVP_PAIR:$RVP_DIR/ats-results/summary.csv|evidence/board/summary.csv"|\
    "$RVP_PAIR:$RVP_DIR/ats-results/environment.txt|evidence/board/environment.txt") ;;
    *) exit 42 ;;
esac
exec "$RVP_SCP" "${opts[@]}" -P "$RVP_PORT" "$src" "$dst"
"""
_SSH = _OPTIONS + r"""
[[ "${@: -2:1}" == "$RVP_PAIR" ]] || exit 42
cmd="${!#}"
if [[ "$cmd" == "mkdir -p '$RVP_DIR'" ]]; then
    exec "$RVP_SSH" -T "${opts[@]}" -p "$RVP_PORT" -- "$RVP_PAIR" "test -f '$RVP_DIR/expected.sha256'"
fi
[[ "$cmd" == "cd '$RVP_DIR' && "*'&& bash ats/run-ats.sh '* ]] || exit 42
# Only the fresh private workspace can be touched. MSYS tar doesn't preserve
# Linux execute bits reliably. Verify the extracted bytes before executing.
args="${cmd##*&& bash ats/run-ats.sh }"
[[ "$args" == "'$RVP_RUNTIME' '$RVP_SEED' '$RVP_TIMEOUT'" ]] || exit 42
{
    printf 'set -eu\numask 077\nulimit -c 0\nexport LC_ALL=C\n'
    printf '%s\n' "test -f '$RVP_DIR/expected.sha256'"
    printf '%s\n' "cd '$RVP_DIR'" 'mkdir ats' 'tar xzf ats.tgz -C ats'
    printf '%s\n' '(cd ats && sha256sum -c ../expected.sha256) >verified.log'
    printf '%s\n' 'chmod 700 ats/*/*.elf'
    printf '%s\n' "sed -i \"s|^ATS=.*|ATS='$RVP_DIR/ats'|; s|^OUT=.*|OUT='$RVP_DIR/ats-results'|\" ats/run-ats.sh"
    printf '%s\n' "timeout -k 5 $RVP_LIMIT bash ats/run-ats.sh $args </dev/null"
} | "$RVP_SSH" -T "${opts[@]}" -p "$RVP_PORT" -- "$RVP_PAIR" sh -s
"""


def _environment():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DAMO_", "FST_", "BASH_FUNC_", "RVP_")) and k not in
           ("BASH_ENV", "ENV", "MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKEFILES", "CDPATH", "TAR_OPTIONS")}
    env["DAMO_REPORT_PYTHON"] = Path(sys.executable).as_posix()
    return env


def _workspace(device, hashes, byte_count):
    if device.platform not in PLATFORMS:
        raise Problem("不支持的 ATS 目标平台")
    manifest = "".join(f"{sha}  {name}\n" for name, sha in hashes.items())
    script = r"""set -eu
umask 077
test "$(uname -m)" = riscv64 || exit 40
dt=/sys/firmware/devicetree/base/compatible
test -r "$dt" || dt=/proc/device-tree/compatible
tr '\000' '\n' < "$dt" | grep -Eq '^spacemit,@PLATFORM@(x)?([._-].*)?$' || exit 40
for t in bash sha256sum tar gzip timeout sed awk find grep; do command -v "$t" >/dev/null || exit 41; done
test "$(df -Pk /tmp | awk 'END {print $4}')" -ge @FREE@ || exit 42
test "$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)" -ge @FREE@ || exit 42
for zone in /sys/class/thermal/thermal_zone*/temp; do
    if [ -r "$zone" ] && [ "$(cat "$zone")" -ge 85000 ]; then exit 43; fi
done
dir=$(mktemp -d /tmp/rvperf.XXXXXXXX)
trap 'rm -f "$dir/probe" "$dir/expected.sha256"; rmdir "$dir"' EXIT
printf '#!/bin/sh\nexit 0\n' > "$dir/probe"
chmod 700 "$dir/probe"
"$dir/probe" || exit 44
rm -f "$dir/probe"
cat > "$dir/expected.sha256" <<'HASHES'
@HASHES@HASHES
trap - EXIT
printf '%s\n' "$dir"
"""
    proc = linux.call(device, script.replace("@PLATFORM@", device.platform)
                      .replace("@FREE@", str(byte_count * 2 // 1024 + 262144))
                      .replace("@HASHES@", manifest), 30)
    if proc.code or not TEMP_NAME.fullmatch(proc.out.strip()):
        raise Problem({40: f"执行前 {device.platform.upper()} 身份核验失败", 41: "板端缺少 ATS 必需工具",
                       42: "板端临时空间或内存不足", 43: "板端热区达到 85 °C，未运行",
                       44: "板端 /tmp 禁止执行测试程序"}.get(
                           proc.code, "无法建立独立的 ATS 临时目录"))
    return proc.out.strip()


def _cleanup(device, path):
    if not TEMP_NAME.fullmatch(path):
        raise Problem("拒绝清理非本批次的目录")
    cmd = f"test ! -e {path} || (test -f {path}/expected.sha256 && rm -rf -- {path}); test ! -e {path}"
    if linux.call(device, cmd, 30).code:
        raise Problem("未能确认板端临时目录已清理，请核对私有日志")


def _stage(work, isa, folder, expected, hashes, toolchain):
    # The upstream SSH branch calls make even with --no-build. Stage the real
    # makefiles and C++ sources with prebuilt targets, and pass --no-clean.
    for suite, names in expected.items():
        dest = work / "src" / suite
        dest.mkdir(parents=True)
        src = isa / "XUANTIE-RV/damo-rv-ats" / suite
        shutil.copyfile(src / "Makefile", dest / "Makefile")
        for name in names:
            source = dest / (name + ".cpp")
            shutil.copyfile(src / source.name, source)
            os.utime(source, (946684800, 946684800))
            key = f"{suite}/{name}.elf"
            path = work / "src" / key
            shutil.copyfile(folder / key, path)
            path.chmod(0o700)
            if file_digest(path) != hashes[key]:
                raise Problem("缓存中的 ELF 已改变，未上传")
    for path in (CLI, CLI + "-report.py", RUNNER):
        write(work / path, (isa / path).read_bytes())
    for name, script in (("ssh-ats", _SSH), ("scp-ats", _SCP)):
        write(work / "bin" / name, script)
        (work / "bin" / name).chmod(0o700)
    if toolchain and os.name == "nt":
        shutil.copyfile(toolchain / "gnumake-bin/bin/make.exe", work / "bin/make.exe")


def _invoke(work, args, env, timeout):
    return execute([_bash(), "-c", 'export PATH="$PWD/bin:/usr/bin:$PATH"; exec bash tools/damo-rv-ats "$@"',
                    "ats", *args], cwd=work, env=env, timeout=timeout)


def _run_cli(device, isa, expected, folder, hashes, logs, params, toolchain):
    user, port = _connection(device)
    host = device.host.rsplit("@", 1)[-1]
    runner_hash = file_digest(isa / RUNNER)
    env = _environment()
    env.update(DAMO_BOARD_SSH="./bin/ssh-ats", DAMO_BOARD_SCP="./bin/scp-ats",
               RVP_PAIR=f"{user}@{host}", RVP_PORT=port, RVP_RUNTIME=str(params["runtime"]),
               RVP_SEED=str(params["seed"]), RVP_TIMEOUT=str(params["timeout"]),
               RVP_LIMIT=str(params["deadline"]), RVP_SSH=Path(shutil.which("ssh") or "ssh").as_posix(),
               RVP_SCP=Path(shutil.which("scp") or "scp").as_posix())
    with tempfile.TemporaryDirectory(dir=logs) as tmp:
        work = Path(tmp).resolve()
        _stage(work, isa, folder, expected, hashes, toolchain)
        proc = _invoke(work, ["suites", "--source", "src"], env, 60)
        record(logs, "suites", proc)
        if proc.code or proc.out.split() != sorted(expected):
            raise Problem("智远 CLI 发现的套件与计划不一致")
        size = sum((folder / key).stat().st_size for key in hashes)
        remote = _workspace(device, {**hashes, "run-ats.sh": runner_hash}, size)
        try:
            env["RVP_DIR"] = remote
            write(logs / "remote.txt", remote)
            args = ["run", "--source", "src", "--all", "--no-clean", "--evidence", "evidence",
                    "--board", host, "--board-user", user, "--board-port", port, "--board-dir", remote,
                    "--board-runner", RUNNER,
                    "--board-runtime", env["RVP_RUNTIME"], "--board-seed", env["RVP_SEED"],
                    "--board-timeout", env["RVP_TIMEOUT"], "--toolchain",
                    "clang" if toolchain else "gcc"]
            write(logs / "invocation.json", dumps(args))
            print(f"  智远 tools/damo-rv-ats run · {len(expected)} 套件 · {len(hashes)} 例", flush=True)
            result = _invoke(work, args, env, params["deadline"] + 420)
            record(logs, "native", result)
        finally:
            try:
                if (work / "evidence").is_dir():
                    (work / "evidence").rename(logs / "evidence")
            finally:
                _cleanup(device, remote)
    return result.code


def _results(evidence, expected, params, code):
    """Only count the fresh board verdicts, with a second check against the native CLI."""
    required = {"board/summary.csv", "manifest.txt", "suite-results.tsv", "summary.log"}
    env_record = evidence / "board/environment.txt"
    if env_record.exists():
        required.add("board/environment.txt")
    if code not in (0, 10, 20, 21) or not _verified_files(evidence, required):
        raise Problem("智远未返回完整可校验的板端结果")
    fields = _keyvals(evidence / "manifest.txt")
    checks = {"runner": "board", "suites": " ".join(expected), "board_runtime": str(params["runtime"]),
              "board_seed": str(params["seed"]), "board_timeout_sec": str(params["timeout"])}
    if any(fields.get(k) != value for k, value in checks.items()):
        raise Problem("智远板端清单与运行参数不一致")
    if env_record.exists():
        values = _keyvals(env_record)
        if any(values.get(k) != str(params[k]) for k in ("runtime", "seed", "timeout")):
            raise Problem("板端实际参数与智远清单不一致")
    raw = (evidence / "board/summary.csv").read_text(encoding="utf-8")
    result = parse_summary(raw, expected, runtime=params["runtime"])
    required_rows = {}
    overall = 0
    summary = ["SUITE\tSTATUS\tEXIT_CODE\tPASSED\tFAILED\tTIMEOUT\tTOTAL"]
    for suite in result["suites"]:
        name, counts = suite["id"], suite["counts"]
        required_rows[name, "build"] = ("make", "PASS", "0")
        if counts.get("TIMEOUT"):
            outcome = ("TIMEOUT", "20")
        elif counts.get("NOT_RUN") == suite["expected"]:
            outcome = ("NO_RESULT", "21")
        elif counts.get("PASS", 0) + counts.get("NOT_RUN", 0) < suite["expected"]:
            outcome = ("FAIL", "10")
        else:
            outcome = ("PASS", "0")
        required_rows[name, "run"] = ("board", *outcome)
        # Reproduce merge_status and write_summary in the pinned CLI. The latter
        # excludes CRASH and NOFINISH from TOTAL; retain both in our own report.
        if not overall or outcome[1] == "20":
            overall = int(outcome[1])
        values = [counts.get(k, 0) for k in ("PASS", "FAIL", "TIMEOUT")]
        summary.append("\t".join(map(str, (name, *outcome, *values, sum(values)))))
    summary.extend(["", f"TOTAL suites={len(expected)}"])
    if (evidence / "summary.log").read_text(encoding="utf-8").splitlines() != summary:
        raise Problem("智远汇总表与逐例结果不一致")
    with (evidence / "suite-results.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            actual = (row.get("RUNNER"), row.get("STATUS"), row.get("EXIT_CODE"))
            if required_rows.pop((row.get("SUITE"), row.get("ACTION")), None) != actual:
                raise Problem("智远套件状态与逐例结果不一致")
    if required_rows or code != overall:
        raise Problem("智远套件记录不完整或返回码冲突")
    signals = sum(c.get("diagnostic") == "意外非法指令" for c in result["cases"])
    return {**result, "unexpected_sigill_cases": signals, "cli_exit_code": code}


def _notes(result, info):
    notes = []
    suites = {s["id"]: s for s in result["suites"]}
    if "vx" in suites:
        vx = suites.pop("vx")
        notes.append(f'基础向量套件 vx 通过 {vx["counts"].get("PASS", 0)} / {vx["expected"]} 例。')
    if result["unexpected_sigill_cases"]:
        notes.append(f'{result["unexpected_sigill_cases"]} 个失败用例的首条错误记录为意外非法指令信号。')
    mismatches = [c["name"] for c in result["cases"] if c.get("diagnostic") == "寄存器自检不符"]
    if mismatches:
        examples = "、".join(mismatches[:4]) + (" 等" if len(mismatches) > 4 else "")
        notes.append(f'{len(mismatches)} 个用例出现寄存器自检不符，涉及 {examples}。')
    extensions = set(info["isa"].split("_"))
    absent = [s for s, row in suites.items() if row["counts"].get("FAIL") and s not in extensions
              and not (s == "zvknh" and extensions.intersection({"zvknha", "zvknhb"}))]
    if absent:
        notes.append(f'内核 ISA 字符串未单列 {"、".join(absent)}。保留官方失败判定，'
                     '仅凭本次用户态结果无法区分硬件缺失与系统未启用。')
    if result["counts"].get("NOT_RUN"):
        notes.append("回传记录少于计划数，缺失用例计入未执行。")
    return notes


def run(*, device, sources, runs, suites=(), runtime=1000, seed=1, timeout=60, deadline=1800,
        toolchain=None, cache=Path(".work/ats-cache"), jobs=4):
    if device.transport != "ssh" or device.platform not in PLATFORMS or ":" in device.host:
        raise Problem("智远板端 ATS 需要 K1 或 K3 的 SSH 别名或 IPv4 主机")
    for field, value, upper in (("runtime", runtime, 1000000), ("seed", seed, 2147483647),
                                ("timeout", timeout, 3600), ("deadline", deadline, 86400), ("jobs", jobs, 12)):
        if type(value) is not int or not 1 <= value <= upper:
            raise Problem(f"{field} 需要 1–{upper} 的整数")
    if deadline < timeout:
        raise Problem("板端总时限不能小于单例超时")
    isa, available = ats_sources.inventory(sources)
    if set(suites) - available.keys():
        raise Problem("可选智远套件为 " + ", ".join(available))
    expected = {s: names for s, names in available.items() if not suites or s in suites}
    params = {"runtime": runtime, "seed": seed, "timeout": timeout, "deadline": deadline}
    start = utc()
    token = start.replace("-", "").replace(":", "") + "-" + secrets.token_hex(3)
    directory = runs / token
    logs = directory / "raw" / device.id
    ats = {**parse_summary(HEADER, expected, runtime=runtime), **params, "revision": ats_sources.ATS_REV,
           "runner": RUNNER, "runner_sha256": file_digest(isa / RUNNER)}
    board = {"id": device.id, "kind": "linux", "platform": device.platform, "status": "ERROR", "started": start,
             "info": {}, "errors": [], "notes": [], "tests": [], "counts": {}, "isa": {}, "parameters": {},
             "observations": {}, "ats": ats}
    data = {"schema": "rvperf.v1", "version": __version__, "id": token, "started": start, "profile": "ats",
            "framework": {"revision": ats_sources.ZH_REV, "act4": "", "cli_sha256": file_digest(isa / CLI)},
            "devices": [board]}
    with controller_lock(runs):
        directory.mkdir(mode=0o700)
        logs.mkdir(parents=True)
        before = time.monotonic()
        stage = f"探测 {device.platform.upper()}"
        print(f"{device.id} · 智远 ATS · {token}", flush=True)
        try:
            info = board["info"] = linux.discover(device, logs)
            base = info.get("isa", "").split("_")[0]
            if (info.get("arch") != "riscv64" or info["detected"] != device.platform
                    or not base.startswith("rv64") or "v" not in base[4:]):
                raise Problem(f"未确认 {device.platform.upper()} 平台或内核未声明 V 扩展")
            stage = "交叉编译"
            folder, spec, hashes = ats_build.build(isa, expected, toolchain, cache, jobs)
            ats["compiler"] = spec["compiler"]
            write(logs / "build.json", dumps({**spec, "elf_sha256": hashes}))
            stage = "智远板端运行"
            code = _run_cli(device, isa, expected, folder, hashes, logs, params, toolchain)
            stage = "核验智远结果"
            ats.update(_results(logs / "evidence", expected, params, code))
            board["notes"] = _notes(ats, info)
            if device.platform == "k3":
                board["notes"].append("K3 通过 SSH 运行智远 Damo RV ATS 的 Linux 用户态用例，"
                                      "复用上游 k1 目录的运行脚本。未执行 K3 专用的 JTAG 裸机流程。")
            board["status"] = ats["status"]
        except (Problem, OSError, ValueError, csv.Error) as exc:
            write(logs / "error.txt", traceback.format_exc())
            reason = str(exc) if isinstance(exc, Problem) and stage != "交叉编译" else "执行失败，详见私有 error.txt"
            board["errors"].append({"stage": stage, "reason": reason})
            print(f"  {stage} · {reason}", file=sys.stderr)
        board["seconds"] = round(time.monotonic() - before, 2)
        board["evidence_sha256"] = seal(logs)
        data["finished"] = utc()
        write(directory / "report.json", dumps(data))
        seal(directory)
        print(f'  {board["status"]} · {ats["counts"]}', flush=True)
    return directory, data
