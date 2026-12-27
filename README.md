<h1 align="center">RISCV-Performance</h1>
<p align="center"><b>Automated benchmarking and instruction set testing for RISC-V boards</b></p>
<p align="center">
  <a href="#test-coverage">Test Coverage</a> ·
  <a href="#reporting">Reporting</a> ·
  <a href="README.zh-CN.md">简体中文</a>
</p>

**RISCV-Performance** is a command-line agent that combines the [Zhiyuan Testing Framework](https://gitee.com/dongshan-community/zhiyuan-testing-framework) with Linux benchmarks. It can run directly on an RV64 Linux board, connect to a board over SSH, or evaluate multiple boards from a [device inventory](examples/ssh.json).

The agent detects each board’s capabilities, adjusts workloads to the available CPU cores and memory, and verifies the results before publishing a report.

## Test Coverage

| Workflow | What the agent does |
| --- | --- |
| Zhiyuan Damo RV ATS | Runs Linux user-space vector tests on SpacemiT K1 and K3 over SSH. |
| Zhiyuan ACT4 | Runs bare-metal instruction set tests via JTAG or verifies imported test records. |
| Linux benchmarks | Measures CPU throughput, memory latency and bandwidth, system call latency, and file I/O using CoreMark, STREAM, lmbench, and built-in tests. |
| Compatibility and stability | Checks firmware interfaces, ABI compatibility between GCC and Clang, and correctness under sustained load. |

## Reporting

On boards with several CPU groups, the report shows online CPUs and the CPUs available to the session, grouped by RISC-V architecture ID when Linux exposes it.

The agent publishes a local static site with per-device results and timing charts. Reports include sample counts, mean, median, range, population standard deviation, and coefficient of variation. Comparable Linux runs can be checked against a baseline.

Add `--auto-retest` to a Linux run to repeat failed or noisy tests once. The report keeps the original and follow-up results separate. After fixing a missing dependency, use `--retest-from .runs/BATCH_ID` with the same board ID and profile to revisit eligible tests.

```bash
python -m rvperf run --ssh lab-k1 --id K1-01 --profile standard --auto-retest --bundle
python -m rvperf ats --ssh lab-k3 --platform k3 --bundle
```

`--bundle` packages the HTML, Markdown, JSON, CSV, and checksums in a ZIP under `output/`. To package a published report without a board, use `python -m rvperf bundle site/runs/BATCH_ID`. Raw logs stay private.

**Documentation in Chinese** · [User Guide](docs/usage.md) · [Hardware Setup](docs/lab-guide.md) · [Methodology](docs/methodology.md)
