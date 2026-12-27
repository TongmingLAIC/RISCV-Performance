# RISCV-Performance 使用指南

这是一个面向 RISC-V 实验室的命令行评测 Agent。它按设备清单连接目标，读取 Linux 能力和[智远测试框架](https://gitee.com/dongshan-community/zhiyuan-testing-framework)的注册表，选择可运行的测试，执行、校验并发布独立静态站点。单台设备异常会记录原因，后续设备继续运行。整个过程不需要模型服务、常驻进程或数据库。

[项目首页](../README.md) · [中文介绍](../README.zh-CN.md) · [开发测试与复现](testing.md)

## 在 K1 和 K3 实板运行智远官方向量测试

已准备好的工作区可通过 SSH 运行智远 Damo RV ATS。K1 沿用 `.\rvperf.ps1 ats --ssh lab-k1`，K3 使用 `.\rvperf.ps1 ats --ssh lab-k3 --platform k3`。省略 `--platform` 时按 K1 核验。默认设备代号分别为 `K1-01` 和 `K3-01`。默认执行全部 8 个套件的 221 个用例，每例 1,000 次迭代。完成后自动校验并更新本地站点 `site/index.html`。只测基础向量时追加 `--suite vx`。本命令无需 JTAG。

新控制端先配置普通账号的可信 SSH 别名和非交互登录。Windows x64 需要 Git for Windows、OpenSSH 及带 pip 的 Python 3.10+。在项目根目录执行以下命令，示例别名请替换为获准使用的板卡。

```powershell
.\rvperf.ps1 setup --ats
python tools/prepare_ats.py --download
.\rvperf.ps1 ats --ssh lab-k1 --id K1-01
.\rvperf.ps1 ats --ssh lab-k3 --platform k3 --bundle
```

Linux 控制端安装 Bash、Git、GNU Make、GNU 常用工具、OpenSSH 和可静态链接 RVV 及相应扩展的 `riscv64-linux-gnu-g++` 后，依次执行 `python3 -m rvperf setup --ats` 和 `python3 -m rvperf ats --ssh lab-k3 --platform k3`。两种控制端都在本地交叉编译，目标板无需开发包。板端需要 Linux 声明 V 扩展、Bash、GNU 常用工具、可执行且空间足够的 `/tmp`。

智远判定有用例失败时，报告仍会发布，Agent 返回 1。异常、超时或缺失记录返回 2。详见[原生入口与复测](lab-guide.md#智远-ats-向量套件)和[判定规则](methodology.md#智远-ats-判定)。

## 接入 Linux 综合评测

控制端需要 Python 3.10 或更高版本、Git、Bash 4.4 以上和常用 GNU 命令。SSH 连接使用系统 OpenSSH 客户端。Windows 安装 Git for Windows 后，可在项目根目录使用 `.\rvperf.ps1`。Linux 使用 `python3 -m rvperf`。Agent 本身仅依赖 Python 标准库，直接运行源码无需安装 Python 包。

目标端需要 riscv64 Linux、POSIX sh、可用的 GCC 或 Clang、本机 C 运行库与开发头文件、pthread、`timeout`、`mktemp` 和可执行的 `/tmp`。使用能非交互登录的普通账号。先通过可信渠道核对主机密钥，确保 SSH 已信任该目标。示例中的 `lab-k1` 是本地 SSH 别名，将它换成实验室实际授权的目标。

```powershell
# 只需首次准备。若当前工作区已有 .upstream，可直接进行 catalog 和 inspect
.\rvperf.ps1 setup --act4
.\rvperf.ps1 catalog
.\rvperf.ps1 inspect --ssh lab-k1
.\rvperf.ps1 run --ssh lab-k1 --id K1-01 --platform k1 --profile standard
```

同一流程在 Linux 上可这样执行。

```bash
python3 -m rvperf setup --act4
python3 -m rvperf inspect --ssh lab-k1
python3 -m rvperf run --ssh lab-k1 --id K1-01 --platform k1 --profile standard
```

- `inspect` 只探测，不编译或施加工作负载。`run` 会再次核对架构，传输受控源码，在独立临时目录编译、执行并在正常退出时清理。
- 使用 `--ssh user@host --port 2222` 可指定端口。省略 `--platform` 时按设备树与处理器信息尝试识别。无法识别的 RV64 仅使用各平台共享的 RV64I 清单。配置与识别到的平台冲突时停止该设备的负载。
- 在板上直接运行可用 `python3 -m rvperf run --local --id DUT-01`。`--local` 需要板上也具备上述控制端环境。
- `setup` 将源码放在 `.upstream/`，不安装系统软件。`--act4` 同时初始化上游锁定的 ACT4 子模块。`--isa-only` 跳过三个性能基准仓库。仅做 Linux 用户态评测时可以不取 ACT4。运行期间不联网下载依赖。

## 多设备与真实上板

把 [设备示例](../examples/ssh.json) 复制为 `lab.local.json`，只保留获准使用的目标，按实验室实际别名填写 `host`。`id` 和 `platform` 会公开，代号应避免包含个人信息和网络地址。密钥、口令、代理命令不放入清单。以下是最小配置。

```json
{
  "profile": "standard",
  "devices": [
    {"id": "K1-01", "host": "lab-k1", "platform": "k1"},
    {"id": "K3-01", "host": "lab-k3", "platform": "k3", "isa": {"group": "rv64-309"}}
  ]
}
```

```bash
python3 -m rvperf run -c lab.local.json
python3 -m rvperf run -c lab.local.json --profile extended --stress-seconds 1800
```

每个设备有一条 Linux 连接路径和一种智远 ISA 工作模式。SSH 默认运行 Linux 负载，并展示智远的计划或指令目录。需要裸机自检时，在 Linux 调试主机使用专用 JTAG 环境或导入同一设备的智远证据。JTAG 可能暂停或重置目标，必须独占板卡和探针，且仅在配置明确为 `hardware` 并传入 `--allow-jtag` 后才会执行。

| 目的 | 示例 | 能得到的结果 |
|---|---|---|
| 无板查看计划 | [plans.json](../examples/plans.json) | 智远原生计划或目录，保留未执行与不适用状态 |
| 通过 SSH 评测 Linux | [ssh.json](../examples/ssh.json) | 用户态检查、性能测量、智远指令映射 |
| 导入智远运行结果 | [evidence.json](../examples/evidence.json) | 原生证据核验，或用上游工具重建 `summary.log` 的结果表 |
| Linux 调试主机离线准备 | [offline.json](../examples/offline.json) | 构建、准备、验证、离线预检、选择及证据封存 |
| 独占 JTAG 运行 | [jtag.json](../examples/jtag.json) | 先用 `add` 做单条验证，支持扩展到指令子集、扩展套件或整组 |
| 无板验证软件 | [qemu.json](../examples/qemu.json)、[qemu-act4.json](../examples/qemu-act4.json) | 可选的隔离 Linux 和独立的 Sail 自检模拟，明确标记 QEMU |

配置内的相对路径相对于 JSON 所在目录，命令行路径相对于当前工作目录。PowerShell 启动脚本会切换到项目根目录。多台设备顺序执行，使用同一私有输出根目录的两个批次不会同时运行。

**详细操作**　[实验室上板与证据导入](lab-guide.md) · [测量方法和状态定义](methodology.md) · [复现模拟、SSH 与自动化测试](testing.md)

## 覆盖范围

`ats` 单独使用智远 `isa_ui_fixed_v0.2` 分支的 `tools/damo-rv-ats`。常规 `run` 使用智远 `e69d0cb4428763e4e2b017ee8e99fde563961f83` 和 ACT4 `e12261e166d8701f1c195ffded6fb201909bf12c`，通过 `tools/isa-test` 获取目录、选择测试、执行上板或离线流程、生成官方结果表。其余维度采用本项目的 Linux 检查与固定版本的开源基准实现，分别报告。

| 维度 | 实际执行的内容 |
|---|---|
| 指令集 | 智远 ACT4 执行或证据、独立的 51 项 RV64I 用户态检查、RV64GC 代表指令、RVV 1.0 向量尾部 |
| 架构 | HWCAP、页边界、并发原子操作、非法指令与断点的用户态信号 |
| 固件接口 | FDT 头与边界、ACPI FADT、SMBIOS 入口校验，采集内核可见的固件节点 |
| 二进制兼容 | 分别编译调用方和被调用方，检查 LP64、栈对齐、混合结构和溢出参数，覆盖 GCC 与 Clang 双向调用 |
| 性能 | CoreMark、基于 STREAM 的单线程带宽、lmbench getppid、整数与 FP64、IPC、依赖访存、系统调用、管道及文件读写 |
| 稳定性 | 多线程整数和 FP64 混合负载，固定校验值，温度采样和超时保护 |

这些检查面向工程评估，不构成 BRS、Server SoC、psABI 或完整 ISA 认证。未包含有授权要求的 SPEC CPU、完整启动链、破坏性故障注入或外部功耗仪表。详细范围以每次报告的已执行项为准。

| 档位 | 重复采样 | 单数组上限 | 临时文件上限 | 并行线程上限 | 默认压力时长 | CoreMark |
|---|---:|---:|---:|---:|---:|---|
| quick | 1 | 8 MiB | 4 MiB | 2 | 2 秒 | 跳过 |
| standard | 3 | 32 MiB | 16 MiB | 4 | 10 秒 | 启用 |
| extended | 5 | 64 MiB | 32 MiB | 8 | 60 秒 | 启用 |

重复采样适用于 CPU、访存、系统调用、文件和 STREAM。实际资源按目标可用核数和内存下调。`--stress-seconds` 接受 1 至 86400 秒，只覆盖压力阶段。长时间测试前请确认设备散热和空闲窗口。

## CPU 范围与可选的 lmbench 头文件

`inspect` 和报告会显示 Linux 在线 CPU 编号、会话允许调度的 CPU 编号，以及可识别的 `marchid` 分组。允许范围只说明调度权限，不代表每个 CPU 都实际运行过测试。Agent 不修改绑核设置。

如果板上缺少 RPC 开发头文件，可把已校验的 `libtirpc-dev-1.3.5-r0.apk` 放在控制端 `--sources` 目录顶层，和 `lmbench/` 并列。已按[开发指南](testing.md)准备 QEMU 的工作区可以复用本地缓存。

```powershell
Copy-Item -LiteralPath .work/rvemu/libtirpc-dev-1.3.5-r0.apk -Destination .upstream/
.\rvperf.ps1 run --ssh lab-k3 --platform k3 --id K3-01 --profile standard --auto-retest --bundle
```

只在缺少系统头文件且需要编译 lmbench 时读取此包。Agent 核验与 `tools/alpine-rv64.sha256` 一致的固定摘要，仅取出指定头文件用于临时编译，结束后清理。无需安装软件，也不会复制动态库。如果首轮已完成，可以按下文使用 `--retest-from` 补测。没有头文件或开发包时仍保留跳过原因。

## 自动补测与多轮分析

以下命令使用标准档，首轮采样 3 次。Agent 对需要复核的 Linux 项目追加一次补测，多轮项目在补测时各采样 5 次。请将 `lab-k1` 替换为实验室的 SSH 别名。

```bash
python -m rvperf run --ssh lab-k1 --id K1-01 --profile standard --samples 3 --auto-retest --retest-samples 5 --cv-threshold 10 --bundle
```

- `--samples` 和 `--retest-samples` 各接受 1 至 30 的整数。前者默认沿用所选档位，后者默认 5。重复采样只适用于 CPU、内存、系统调用与管道、文件、STREAM。CoreMark 性能测试始终配套运行正确性自检。
- `--auto-retest` 选取失败、执行异常、阶段超时或任一指标变异系数达到阈值的项目。阈值默认 10%，用 `--cv-threshold` 设置大于 0 且不超过 100 的百分数。单次采样不判断波动。补测最多追加一次。
- 默认不追加负载。首轮会话中断、记录不完整或触发温度保护时不会自动追加负载。当前环境缺失依赖的跳过项留待修复后再测。程序不自动安装系统软件。
- 补测只针对 Linux 测试，支持 SSH、本机及 QEMU。智远 ATS、ACT4 和 JTAG 不参与自动补测。请把无 Linux 连接的目标和独占 JTAG 任务放到其他批次。

### 修复环境后单独补测

使用可信的私有原始批次目录。将 `BATCH_ID` 替换为首次运行输出的批次号，沿用原设备 ID、档位和压力时长。确认 SSH 别名仍连接原来的开发板。

```bash
python -m rvperf run --ssh lab-k1 --id K1-01 --profile standard --retest-from .runs/BATCH_ID --retest-samples 7 --bundle
```

Agent 核验原始证据，重新探测当前设备，校对平台、内核、编译器和负载条件，再从原始输出恢复首轮结果。除异常和波动项目外，此模式还会复查可重试的跳过项，例如安装 RPC 开发头文件后的 lmbench。只运行选中的 Linux 项目，不运行存档中的脚本。原批次保持不变，本次另存一份包含首轮批次号和补测对照的新报告。

历史补测使用默认的 ISA 计划模式。设备清单里只保留需要补测的设备，不能与 `--auto-retest`、`--samples` 或 `--baseline` 同用。请始终引用含首轮测量日志的原批次。只有公开报告时，可以离线阅读或打包，不能通过它发起补测。

### 如何看结果

在网页的「补测对照」中查看触发原因和前后状态，在「性能与负载」中展开指标查看各轮样本。首轮和补测独立统计，原有失败与跳过记录保留。补测成功不会消除首轮硬失败，补测出现新的失败或错误也会影响退出码。变异系数达到阈值只提示波动。

## 报告发布和回归比较

`run` 自动写入 `site/`，直接打开 `site/index.html` 即可浏览。静态文件无需 CDN、数据库或后台服务。每个批次包含 `index.html`、`report.json`、`report.md`、`metrics.csv` 和 `SHA256SUMS`。打印按钮支持导出当前设备的 PDF。`site/catalog.json` 可供其他系统读取。

```bash
# 使用已发布、可信的实机批次作为基线
python3 -m rvperf run -c lab.local.json --baseline site/runs/BATCH_ID

# 校验或从原始批次重新发布，BATCH_ID 取自运行输出
python3 -m rvperf verify .runs/BATCH_ID
python3 -m rvperf verify site/runs/BATCH_ID
python3 -m rvperf publish .runs/BATCH_ID --site review-site

# 可选，仅供本机预览
python3 -m http.server 8080 --bind 127.0.0.1 --directory site
```

需要内网发布时，将 `--site` 指向专用的静态站点目录，或将该目录作为发布产物交给已有 Web 服务。默认只写本地文件，不调用公共托管服务。公开前复核设备代号、环境和指标是否适合分享。`.runs/` 保存原始日志、源码和证据，可能含实验室私有信息，禁止作为网站目录。

相同设备 ID、平台、负载和可比环境才计算相对变化。QEMU、失败批次中的异常设备及条件不一致的结果不参与基线计算。多个实机目标同批次运行时，网页还会并列列出通过校验的中位数，便于核对。

| 退出码 | 含义 |
|---:|---|
| 0 | 没有硬失败，仍可能存在未测或跳过项目 |
| 1 | 有测试失败 |
| 2 | 参数、环境、连接、超时、数据一致性或发布异常 |
| 3 | 使用 `--strict` 时存在未完成、跳过或只生成计划的设备 |
| 130 | 操作者中止 |

若存在多类问题，执行异常优先于测试失败。自动化系统要区分“任务成功结束”和“所有项目通过”，可以启用 `--strict` 并读取 `report.json`。

## 离线交付 ZIP

`run`、`ats` 和 `publish` 均支持在末尾加 `--bundle`，默认输出 `output/RISCV-Performance-BATCH_ID.zip`。也可用 `--bundle output/review.zip` 指定新文件名。打包不会覆盖已有文件，遇到同名文件时可以直接从刚生成的公开报告另行打包，无需重新运行测试。

```bash
python -m rvperf bundle site/runs/BATCH_ID -o output/review.zip

# 也可在按开发测试指南导出并核对 PDF 后，显式附加该文件
python -m rvperf bundle site/runs/BATCH_ID -o output/with-pdf.zip --pdf output/pdf/report.pdf
```

打包前核验公开批次，只收录 `index.html`、`report.md`、`report.json`、`metrics.csv`、`README.txt` 和覆盖全部交付内容的 `SHA256SUMS`。可选 PDF 作为 `report.pdf` 收录。附件按原样复制，请确认内容、设备和批次正确。解压后打开 `index.html` 即可离线查看当前批次，历史索引仍在原站点。可用 `python -m rvperf verify 解压目录` 核验。

## 项目结构

- `rvperf/agent.py` 负责任务编排、设备隔离、结论和基线。
- `rvperf/ats.py` 调用智远 SSH 入口，`ats_sources.py` 和 `ats_build.py` 校验源码并交叉编译，`ats_parse.py` 核对逐例结果。
- `rvperf/zhiyuan.py` 对接智远统一命令和证据格式，`rvperf/simulator.py` 仅处理独立的 QEMU ACT4 验证。
- `rvperf/linux.py`、`rvperf/payload/` 负责探测、SSH 传输和目标端 C 测试。
- `rvperf/results.py` 汇总状态、原始样本、统计数据与计时有效性。
- `rvperf/retest.py` 选择补测项目并复核历史测量，`rvperf/bundle.py` 处理离线打包。
- `rvperf/artifacts.py`、`rvperf/publish.py`、`rvperf/report.py` 负责校验和发布。
- `examples/`、`tools/`、`tests/` 包含清单、可选模拟工具和回归测试。

智远、ACT4、CoreMark、STREAM、lmbench 与模拟器保留各自上游许可和运行规则。源码包包含项目代码、摘要清单、文档和示例配置，不包含第三方仓库、工具链、历史报告或实验室原始日志。
