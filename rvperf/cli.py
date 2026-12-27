"""Command-line interface. No daemon, model service or database is required."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__, agent, config, linux, retest, sources
from .artifacts import verify
from .bundle import bundle, check_output
from .common import Problem, dumps
from .publish import publish, separate
from .zhiyuan import Framework


def _root(parser):
    parser.add_argument("--sources", type=Path, default=Path(".upstream"), help="智远和基准源码根目录")
    parser.add_argument("--framework", type=Path, help="指定智远仓库或其 Zhiyuan_RV_ISA_Testing 目录")


def _devices(parser):
    targets = parser.add_mutually_exclusive_group(required=True)
    targets.add_argument("-c", "--config", type=Path, help="JSON 设备清单")
    targets.add_argument("--ssh", metavar="ALIAS", help="非交互 SSH 目标")
    targets.add_argument("--local", action="store_true", help="在当前 RV64 Linux 上运行")
    targets.add_argument("--qemu", action="store_true", help="使用预备的隔离模拟环境")
    parser.add_argument("--id", help="公开设备 ID，快捷连接默认为 DUT-01")
    parser.add_argument("--platform", help="快捷连接指定平台，默认自动探测")
    parser.add_argument("--port", type=int, help="SSH 端口")


def parser():
    p = argparse.ArgumentParser(prog="rvperf", description="RISCV-Performance · 智远自动评测与静态报告")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("setup", help="下载锁定版本的上游源码，不安装系统软件")
    init.add_argument("--sources", type=Path, default=Path(".upstream"))
    init.add_argument("--act4", action="store_true", help="同时初始化 ACT4 子模块")
    init.add_argument("--isa-only", action="store_true", help="跳过 CoreMark、STREAM、lmbench 下载")
    init.add_argument("--ats", action="store_true", help="单独准备智远 v0.2 与 Damo 向量子模块")
    vector = sub.add_parser("ats", help="通过智远 SSH 入口执行 K1 或 K3 的 Linux 向量测试")
    vector.add_argument("--ssh", required=True, help="目标板的非交互 SSH 别名")
    vector.add_argument("--platform", choices=("k1", "k3"), default="k1", help="待核验的平台，默认为 k1")
    vector.add_argument("--port", type=int)
    vector.add_argument("--id", help="报告中的公开设备代号，默认 K1-01 或 K3-01")
    vector.add_argument("--sources", type=Path, default=Path(".upstream"))
    vector.add_argument("--runs", type=Path, default=Path(".runs"))
    vector.add_argument("--site", type=Path, default=Path("site"))
    vector.add_argument("--toolchain", type=Path, default=Path(".work/ats-compiler") if os.name == "nt" else None,
                        help="本地 Clang 工具链目录，Linux 默认使用 PATH 中的 RV64 Linux G++")
    vector.add_argument("--cache", type=Path, default=Path(".work/ats-cache"))
    vector.add_argument("--jobs", type=int, default=4, help="本地并行编译数")
    vector.add_argument("--suite", action="append", default=[], help="指定套件，可重复，默认运行全部")
    vector.add_argument("--runtime", type=int, default=1000, help="每例迭代次数")
    vector.add_argument("--seed", type=int, default=1, help="随机种子")
    vector.add_argument("--timeout", type=int, default=60, help="单例超时秒数")
    vector.add_argument("--deadline", type=int, default=1800, help="板端运行总时限秒数")
    _root(sub.add_parser("catalog", help="运行智远 platforms、groups 并显示版本"))
    check = sub.add_parser("inspect", help="只读探测，输出经过筛选的设备能力")
    _devices(check)
    run = sub.add_parser("run", help="探测、计划、执行、校验和发布")
    _devices(run)
    _root(run)
    run.add_argument("--profile", choices=config.PROFILES, help="覆盖清单档位")
    run.add_argument("--samples", type=int, help="首轮多次采样项目的轮数，1–30")
    follow = run.add_mutually_exclusive_group()
    follow.add_argument("--auto-retest", action="store_true", help="首轮结束后自动补测一次失败或高波动项目")
    follow.add_argument("--retest-from", type=Path, metavar="ARCHIVE",
                        help="读取原私有批次，仅补测异常、高波动及可重试的跳过项目")
    run.add_argument("--retest-samples", type=int, help="补测的重复采样轮数，1–30，默认 5")
    run.add_argument("--cv-threshold", type=float, help="触发补测的变异系数百分比，默认 10")
    run.add_argument("--stress-seconds", type=int, help="覆盖压力测试持续时间，1–86400 秒")
    run.add_argument("--runs", type=Path, default=Path(".runs"), help="私有原始记录")
    run.add_argument("--site", type=Path, default=Path("site"), help="独立静态站点目录")
    run.add_argument("--baseline", type=Path, help="用于同条件比较的公开批次目录")
    run.add_argument("--allow-jtag", action="store_true", help="允许配置中明确声明的独占硬件测试")
    run.add_argument("--strict", action="store_true", help="有未测项也返回非零退出码")
    pub = sub.add_parser("publish", help="将已校验私有批次发布到静态目录")
    pub.add_argument("archive", type=Path)
    pub.add_argument("--site", type=Path, default=Path("site"))
    for command in (run, vector, pub):
        command.add_argument("--bundle", type=Path, metavar="OUTPUT.zip", nargs="?", const=True,
                             help="发布后自动打包，省略文件名时写入 output/ 目录")
    pack = sub.add_parser("bundle", help="校验并打包已有公开报告，不连接设备")
    pack.add_argument("directory", type=Path, help="site/runs/ 下的单批次目录")
    pack.add_argument("-o", "--output", type=Path, default=True, help="目标 ZIP 文件，默认写入 output/")
    pack.add_argument("--pdf", type=Path, help="附加自行确认过的本批次 PDF")
    check_files = sub.add_parser("verify", help="核验一个公开或私有批次的文件名和 SHA-256")
    check_files.add_argument("directory", type=Path)
    return p


def selected(args):
    if args.config:
        if any(x is not None for x in (args.id, args.platform, args.port)):
            raise Problem("--config 不与 --id、--platform、--port 混用")
        return config.load(args.config)
    kind = "ssh" if args.ssh is not None else "qemu" if args.qemu else "local"
    item = {"transport": kind, "platform": args.platform or "auto",
            "id": args.id or ("QEMU-RV64" if args.qemu else "DUT-01")}
    if args.ssh is not None:
        item["host"] = args.ssh
    if args.port is not None:
        item["port"] = args.port
    return config.inventory({"devices": [item]})


def _bundle(directory, target, pdf=None):
    if target is True:
        target = Path("output") / f"RISCV-Performance-{directory.name}.zip"
    print("报告压缩包", bundle(directory, target, pdf=pdf).resolve())


def _publish(archive, args):
    link = publish(archive, args.site)
    print("评测报告", link.resolve())
    print("站点入口", (args.site / "index.html").resolve())
    if args.bundle:
        _bundle(link.parent, args.bundle)


def _main(args):
    if isinstance(getattr(args, "bundle", None), Path):
        check_output(args.bundle)
    if args.command == "setup":
        if args.ats:
            from . import ats_sources
            if args.act4 or args.isa_only:
                raise Problem("--ats 使用独立源码目录，请与 --act4 或 --isa-only 分开执行")
            ats_sources.setup(args.sources)
        else:
            sources.setup(args.sources, act4=args.act4, benchmarks=not args.isa_only)
    elif args.command == "ats":
        from . import ats
        item = {"id": args.id or f"{args.platform.upper()}-01", "transport": "ssh",
                "platform": args.platform, "host": args.ssh}
        if args.port is not None:
            item["port"] = args.port
        _, devices = config.inventory({"devices": [item]})
        for private in (args.runs, args.cache, args.sources, args.toolchain):
            if private is not None:
                separate(args.site, private)
        archive, data = ats.run(device=devices[0], sources=args.sources, runs=args.runs,
                                suites=args.suite, runtime=args.runtime, seed=args.seed,
                                timeout=args.timeout, deadline=args.deadline, toolchain=args.toolchain,
                                cache=args.cache, jobs=args.jobs)
        print("私有记录", archive.resolve())
        _publish(archive, args)
        return agent.exit_code(data)
    elif args.command == "inspect":
        import tempfile
        _, devices = selected(args)
        result = {}
        failed = False
        with tempfile.TemporaryDirectory() as tmp:
            for d in devices:
                if d.transport == "none":
                    result[d.id] = {"transport": "none"}
                    continue
                try:
                    result[d.id] = linux.discover(d, Path(tmp) / d.id)
                except (Problem, OSError) as exc:
                    failed = True
                    result[d.id] = {"error": str(exc)}
        print(dumps(result), end="")
        return 2 if failed else 0
    elif args.command == "verify":
        n = verify(args.directory)
        print(f"SHA-256 一致，共 {n} 个文件")
    elif args.command == "publish":
        _publish(args.archive, args)
    elif args.command == "bundle":
        _bundle(args.directory, args.output, args.pdf)
    else:
        fw = Framework(args.framework or args.sources / sources.ZH)
        if args.command == "catalog":
            print(f"智远 {fw.revision}\nACT4 {fw.act4}")
            print(fw.catalog(), end="")
        else:
            profile, devices = selected(args)
            separate(args.site, args.runs)
            policy = None
            if args.auto_retest or args.retest_from:
                policy = retest.Policy(samples=5 if args.retest_samples is None else args.retest_samples,
                                       cv_threshold=10 if args.cv_threshold is None else args.cv_threshold)
            elif args.retest_samples is not None or args.cv_threshold is not None:
                raise Problem("--retest-samples 和 --cv-threshold 需配合 --auto-retest 或 --retest-from")
            if args.retest_from:
                separate(args.site, args.retest_from)
            archive, data = agent.run(framework=fw, profile=args.profile or profile,
                                      devices=devices, sources=args.sources, runs=args.runs,
                                      baseline=args.baseline, allow_jtag=args.allow_jtag,
                                      stress_seconds=args.stress_seconds, samples=args.samples,
                                      policy=policy, retest_from=args.retest_from)
            print("私有记录", archive.resolve())
            _publish(archive, args)
            return agent.exit_code(data, strict=args.strict)
    return 0


def main(argv=None):
    try:
        return _main(parser().parse_args(argv))
    except KeyboardInterrupt:
        print("任务已中止。已完成的设备记录保留在私有批次目录。", file=sys.stderr)
        return 130
    except (Problem, OSError, ValueError) as exc:
        print(f"rvperf · {exc}", file=sys.stderr)
        return 2
