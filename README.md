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
| Zhiyuan Damo RV ATS | Runs user-space vector tests on SpacemiT K1 over SSH. |
| Zhiyuan ACT4 | Runs bare-metal instruction set tests via JTAG or verifies imported test records. |
| Linux benchmarks | Measures CPU throughput, memory latency and bandwidth, system call latency, and file I/O using CoreMark, STREAM, lmbench, and built-in tests. |
| Compatibility and stability | Checks firmware interfaces, ABI compatibility between GCC and Clang, and correctness under sustained load. |

## Reporting

The agent publishes a local static site with per-device summaries, individual test outcomes, and performance metrics. It can compare compatible Linux runs against a baseline and export reports in Markdown, JSON, and CSV. Raw logs stay separate from the published files.

**Documentation in Chinese** · [User Guide](docs/usage.md) · [Hardware Setup](docs/lab-guide.md) · [Methodology](docs/methodology.md)
