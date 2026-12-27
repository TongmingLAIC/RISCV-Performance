<h1 align="center">RISCV-Performance</h1>
<p align="center"><b>面向 RISC-V 开发板的自动化性能评测与指令集验证</b></p>
<p align="center">
  <a href="#测试范围">测试范围</a> ·
  <a href="#报告发布">报告发布</a> ·
  <a href="README.md">English</a>
</p>

**RISCV-Performance** 是一款集成[智远测试框架](https://gitee.com/dongshan-community/zhiyuan-testing-framework)和 Linux 性能基准的命令行评测 Agent。它支持在 RV64 Linux 本机运行，也可以通过 SSH 连接单块开发板，或按[设备清单](examples/ssh.json)批量评测。

Agent 自动探测每块开发板的硬件能力，根据可用的 CPU 核数和内存调整测试负载，执行测试并校验结果。

## 测试范围

| 测试项目 | 功能 |
| --- | --- |
| 智远 Damo RV ATS | 通过 SSH 在 SpacemiT K1 和 K3 上运行 Linux 用户态向量指令测试。 |
| 智远 ACT4 | 通过 JTAG 运行裸机指令集测试，或导入并校验已有测试记录。 |
| Linux 性能评测 | 使用 CoreMark、STREAM、lmbench 和内置程序，测量 CPU 吞吐量、内存时延与带宽、系统调用时延及文件 I/O 性能。 |
| 兼容性与稳定性 | 检查固件接口、GCC 与 Clang 之间的二进制接口兼容性，以及持续负载下的计算正确性。 |

## 报告发布

报告区分系统在线 CPU 和当前会话允许使用的 CPU。Linux 提供完整的架构 ID 时，还会按 `marchid` 分组展示。

Agent 将设备概况、逐项测试结果和性能指标发布到本地静态站点。报告展示采样轮数、均值、中位数、极值、总体标准差和变异系数，支持同等条件下的性能基线对比。

在 Linux 评测中加入 `--auto-retest`，可对失败、异常或波动较大的项目自动补测一次。报告分别展示首轮和补测结果。补齐缺失依赖后，可用原设备 ID 和测试档位配合 `--retest-from .runs/BATCH_ID` 单独补测。

```bash
python -m rvperf run --ssh lab-k1 --id K1-01 --profile standard --auto-retest --bundle
python -m rvperf ats --ssh lab-k3 --platform k3 --bundle
```

`--bundle` 会将 HTML、Markdown、JSON、CSV 和校验清单打包到 `output/`。也可以用 `python -m rvperf bundle site/runs/BATCH_ID` 离线打包已发布的报告。原始日志留在本地。

[使用指南](docs/usage.md) · [上板配置](docs/lab-guide.md) · [评测方法](docs/methodology.md)
