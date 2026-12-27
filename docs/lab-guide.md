# 实验室接入、智远上板与证据

## 选择路径

日常性能回归可通过 SSH 运行，无需 JTAG。需要验证裸机 ISA 时，使用连接板卡与调试探针的 Linux 控制端。另一种常见做法是由实验室已有的智远环境产出证据，再在 Windows 或 Linux 评测端导入。

| 环境 | Linux 负载 | 智远指令目录与计划 | 导入结果 | 智远 ACT4 build / prepare / run |
|---|---|---|---|---|
| Windows 加 Git for Windows | SSH 或 QEMU | 支持 | 支持 | 由 Linux 调试主机执行 |
| Linux 控制主机 | SSH 或 QEMU | 支持 | 支持 | 具备工具链和对应硬件后可用 |
| RV64 Linux 本机 | `--local` | 支持 | 支持 | 仍需独立调试环境，不能用板上进程调试正在运行的同一系统 |

连接权限由实验室管理。SSH 使用系统配置、主机信任存储和密钥代理，强制 `BatchMode=yes`、`StrictHostKeyChecking=yes`，关闭代理转发、X11 转发与端口转发。使用独立账号，按实验室流程确认主机指纹。清单中不要保存密码或密钥。

## 智远 ATS 向量套件

在 Windows x64 或 Linux 控制端执行 [K1 和 K3 准备命令](usage.md#在-k1-和-k3-实板运行智远官方向量测试)。`setup --ats` 将[智远 isa_ui_fixed_v0.2](https://gitee.com/dongshan-community/zhiyuan-testing-framework/tree/6f213f3388f53a550c29eeaa6d51c20e7b592db1) 和 [Damo RV ATS](https://github.com/XUANTIE-RV/damo-rv-ats/tree/71772632b209242489d89809423774a3ca32607a) 放入独立的 `.upstream/zhiyuan-ats`。原来的 ACT4 工作区可照常使用。

```powershell
.\rvperf.ps1 ats --ssh lab-k1
.\rvperf.ps1 ats --ssh lab-k1 --suite zvbb --suite zvbc --seed 1 --runtime 1000
.\rvperf.ps1 ats --ssh lab-k3 --platform k3 --bundle
```

- K3 复用智远 SSH 入口配套的 Linux 用户态脚本。上游把该脚本放在 `platforms/k1` 目录中。Agent 在构建前核对平台和向量扩展，传输前再核验设备树。K3 专用的 JTAG 裸机流程另行配置。
- 默认选择全部 8 个套件。可多次指定 `--suite`，可用值为 `vx`、`zvbb`、`zvbc`、`zvkg`、`zvkned`、`zvknh`、`zvksed`、`zvksh`。默认单例超时 60 秒，板端总时限 1,800 秒，可调整 `--timeout` 和 `--deadline`。
- Agent 校验固定版本的全部向量源码、CLI 和板端脚本，按各套件 Makefile 的 CXXFLAGS 交叉编译静态 ELF。Windows 工具链存放在 `.work/ats-compiler`，包含 Clang、LLD、GNU Make、RV64 头文件和静态库。首次准备后可用 `python tools/prepare_ats.py` 离线核验。构建缓存位于 `.work/ats-cache`。
- Agent 将所选源码、Makefile 和预编译目标放入独立目录，调用原版 `tools/damo-rv-ats suites`、`run --all --no-clean --board …`。SSH 和 SCP 使用智远提供的传输钩子，保留控制端主机密钥检查。上传后在板端验证 ELF 和脚本摘要，按上游方式重设脚本的输入输出目录，执行 `XUANTIE-RV/platforms/k1/run-ats.sh`。任务结束清理本次临时目录。
- `.runs/<批次>/raw/<代号>/evidence/` 保存本次回传的 `board/summary.csv`、环境记录、套件表、摘要和智远命令日志。控制端 Python 可导入 openpyxl 时，上游还可生成包含连接信息的 Excel 文件，仅在私有目录保留。板端逐例 stdout 和 stderr 随临时目录清理，公开文件只包含筛选后的字段。
- `site/index.html` 按时间列出批次。可用 `.\rvperf.ps1 verify .runs/<批次>` 和 `.\rvperf.ps1 verify site/runs/<批次>` 分别核验。使用 `--site` 可指定独立静态站点目录。

## 智远注册表

运行 `python3 -m rvperf catalog` 可以查看当前上游注册表。以下是随项目验证的版本，合计 3 个平台和 9 种平台与测试组组合。

| platform | rv64i-I | rv64-309 | rva22s64-base | riscv-arch-all |
|---|---|---|---|---|
| `k1` | 支持 | — | — | 支持 |
| `k3` | 支持 | 支持 | 支持 | 支持 |
| `dp1000` | 支持 | 仅已支持子集 | — | 支持 |

`rv64i-I` 的共享指令表含 51 项。K3 的 `rv64-309` 含 309 个目标、296 个 ELF。UR-DP1000 的同组有 297 个适用目标和 12 个不适用目标，映射到 284 个 ELF。`riscv-arch-all` 的范围随实际选择与构建结果变化。它会尝试平台可能尚未实现的扩展，请查看每次证据的选择范围与构建失败表。

先做无板核对。

```bash
python3 -m rvperf setup --act4
python3 -m rvperf catalog
python3 -m rvperf run -c examples/plans.json
```

计划模式有有效快照时调用 `tools/isa-test report`，缺少 ELF 快照时调用 `instructions`。如果动态测试组连指令表也未准备好，应先在上游环境构建和准备。不要将设备树匹配或 Linux 测试通过视为裸机执行记录。

## 设备清单

根对象接受 `profile` 和 `devices`。设备数量为 1 至 128，ID 不区分大小写且同一批次内唯一。仅使用字母、数字、点、短横线和下划线，首位为字母或数字，长度不超过 63。纯 IP 地址不允许作为公开设备代号。

| 字段 | 行为 |
|---|---|
| `id` | 必填。用于展示、目录名、基线匹配 |
| `transport` | 默认 `ssh`。也可选择 `local`、`qemu`、`none` |
| `host`、`port` | 仅 SSH 可用。主机支持别名、`user@host` 和 IPv6，端口单独填写 |
| `platform` | 默认 `auto`。无 Linux 连接、导入证据、离线或硬件模式需要指定智远平台注册名 |
| `isa` | 默认 `{"mode":"plan","group":"rv64i-I"}` |
| `guest_dir` | 仅模拟器使用，默认项目内 `.work/rvemu` |

`isa` 对象支持以下字段。配置文件声明测试参数，不接受自定义命令、密码、任意环境变量或初始化脚本。

| 字段 | 含义 |
|---|---|
| `mode` | `plan`、`evidence`、`offline`、`hardware` 或 `simulator` |
| `group` | 指令组名，大小写敏感 |
| `evidence` | 导入模式必填，可指向原生运行目录或单个 `summary.log` |
| `build`、`prepare` | 离线和硬件模式均可用。默认关闭，开启 build 会自动 prepare |
| `suites` | 扩展套件数组，例如 `["I","Zbb"]`。也传给已启用的构建和准备步骤 |
| `instructions` | 指令名数组，例如 `["add","sub"]`。仅控制执行选择，无选择条件时执行整个已准备组 |
| `env_file` | Linux 实验室可信的智远平台环境文件，由上游工具加载 |
| `hart` | 可选硬件线程，非负整数，具体可用范围由平台再次检查 |
| `per_test` | 上游单条测试超时，默认 60 秒 |
| `deadline` | 构建、准备、验证、Runner 等各主要命令的超时上限，默认每个 3600 秒 |
| `simulator_dir` | 仅 `simulator` 模式使用，需指向经哈希校验的 51 组 Sail 签名和自检 ELF |

`--framework` 可指定可信的智远仓库根目录或其 `Zhiyuan_RV_ISA_Testing` 子目录。`--sources` 是包含智远和各性能基准的父目录。这两者可分别指定。源代码、上游工具、平台环境文件和私有批次属于控制端信任边界，不能使用来源不明的文件。

## K3 的离线准备和 JTAG 运行

本项目不代替实验室配置 OpenOCD、GDB、探针方式、测试内存、时钟、复位策略或 ACT4 工具链。请在 Linux 控制端按[智远上游仓库](https://gitee.com/dongshan-community/zhiyuan-testing-framework)的 `Zhiyuan_RV_ISA_Testing/README.md`、`docs/零基础入门教程.md` 和对应 platform 下的文档完成配置。以下命令从项目根目录开始。

```bash
python3 -m rvperf setup --act4
ROOT="$PWD"
cd "$ROOT/.upstream/zhiyuan-testing-framework/Zhiyuan_RV_ISA_Testing"
tools/first-run.sh --platform k3
test -e local/act4.env || install -m 600 tools/act4.env.example local/act4.env
```

在这个目录核对 `local/k3.env` 和 `local/act4.env`。填入已安装的工具路径、板型、探针和实验室批准的配置，确认环境文件的访问权限。上游 ACT4 激活步骤在同一个 shell 中完成。

```bash
source tools/activate-act4.sh k3
cd "$ROOT"
python3 -m rvperf run -c examples/offline.json
```

该示例构建并准备 `rv64i-I`，调用 `validate`、`preflight --offline`、`run --offline --instruction add`。成功时 ELF 和指令仍为 `NOT_RUN`。若已有一致的准备目录，复制示例并关闭 `build` 和 `prepare`。Agent 不自动加 `--force`，避免覆盖实验室的套件选择。锁定版本的 DP1000 `rv64-309` 没有独立的复现构建目标，请遵循该组上游准备流程，使用已有工件或证据。

确认板卡可暂停、无生产负载、已独占探针、具备恢复和复位条件后，再进行 JTAG。此过程可能使目标 Linux 停止运行。Linux 性能数据应先收集。控制端需要运行在另一台计算机上。

终端 A 在智远 ISA 子目录启动并保持平台调试服务。

```bash
cd .upstream/zhiyuan-testing-framework/Zhiyuan_RV_ISA_Testing
source tools/activate-act4.sh k3
tools/isa-test server --platform k3 --env-file local/k3.env
```

终端 B 使用已激活的环境，从项目根目录执行单条测试。

```bash
python3 -m rvperf run -c examples/jtag.json --allow-jtag
```

检查 `add` 运行记录、固件状态和能否恢复目标。单条通过时，组内其余目标仍会保留为未执行。确认环境稳定后，在同一个配置目录复制示例，修改 `instructions` 数组增加覆盖。要执行全部已准备 ELF，移除 `instructions` 和 `suites`，保留 `mode` 为 `hardware` 并显式传入 `--allow-jtag`。

也可以将 `transport` 改为 `ssh`、指定 `host` 并保留 `hardware`，让同一批次先跑 Linux，再用对应探针执行智远。此时应由实验室核对 SSH 主机和探针连接的是同一块板。SSH 探测失败、型号冲突或测量会话中断时，Agent 不进入该板的 JTAG 阶段。任务结束后的复位、启动和断电由实验室按平台操作规范控制。

## 证据导入

推荐保留上游 `tools/isa-test run --evidence` 生成的完整原生目录。将其放在 `local/k3-evidence/`，或修改 [导入示例](../examples/evidence.json) 中的路径、设备代号、平台和测试组。对于不同来源的同名测试组，应核对板卡身份、构建环境和测试日期。

```bash
python3 -m rvperf run -c examples/evidence.json
```

导入会复制并核对使用到的选择文件、ELF 快照、退出码、指令表、ELF 表、可选构建失败表和日志。若附带 `SHA256SUMS`，必须覆盖所有参与判定的文件且哈希匹配。参考快照与重新构建的实际 ELF 哈希不同时会特别提示。每次实际运行留存的哈希由上游选择清单提供。

只有 `summary.log` 时，`evidence` 直接指向该文件。Agent 将调用 `tools/isa-test report --summary` 重建结果表。此时控制端需具备同一组的原始清单和映射，且报告明确标记缺少原始哈希验证。重复日志、含糊的 PASS、错误的目标文件名、清单外 ELF、表间矛盾及不安全路径会被拒绝。SHA-256 可检查文件一致性，无法凭此证明物理来源。

要合并当前 SSH 检查和已产生的智远记录，可用 [联合配置](../examples/combined.json)。SSH 登录时间与导入证据的原始执行时间可能不同，请在实验室台账中核实。

## 故障处理

| 现象 | 优先检查 |
|---|---|
| SSH 退出 255 | 目标别名、路由、已核对的主机密钥、非交互公钥登录和用户权限 |
| 未检测到 RV64 Linux | 目标架构、容器或登录 shell 的身份，不会继续编译 |
| 板端编译或执行失败 | 私有 `measure.out` 与 `measure.err`、`/tmp` 挂载权限、libc 开发文件、编译器支持 |
| ACPI、SMBIOS 或 IPC 跳过 | 平台是否提供对应接口、读权限和 PMU 支持。无需为通过率放宽系统权限 |
| 智远命令返回非零 | 查看对应 `isa-*.err`、`isa-*.out` 与上游配置，先在同目录检查 `tools/isa-test groups` |
| 停在证据校验 | 保存异常批次，核对选择、快照和原件，避免编辑结果表或跳过校验 |
| 站点拒绝写入 | `--site` 须为独立空目录或由本工具管理的站点。已生成的私有批次可经 `publish` 重发 |

