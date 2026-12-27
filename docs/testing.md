# 开发测试与复现指南

## 日常开发验证

在仓库根目录使用 Python 3.10 或更高版本运行以下命令。Linux 上可将 `python` 替换为 `python3`。默认单元测试无需联网或连接开发板。

```bash
python -m unittest discover -v
```

首次准备智远源码时需要联网。以下命令获取依赖、列出已注册的平台，并根据示例清单生成离线测试计划。

```bash
python -m rvperf setup --act4
python -m rvperf catalog
python -m rvperf run -c examples/plans.json
```

完成 `setup --act4` 后，可以启用额外的智远原生集成测试。在 PowerShell 中运行以下命令。

```powershell
$env:RVPERF_INTEGRATION = '1'
python -m unittest discover -v
```

在 Linux 中可以这样执行。

```bash
RVPERF_INTEGRATION=1 python3 -m unittest discover -v
```

测试使用临时目录的混合结果样本，核对真实 `tools/isa-test report` 与 Agent 对 PASS、FAIL、TIMEOUT、INFRA_ERROR、UNKNOWN、NOT_RUN 的判定。样本不会混入已发布的模拟或实验室报告。可选的开发工具为 Ruff 和 coverage.py。

```bash
ruff check rvperf tools tests
python -m coverage run --branch --source=rvperf -m unittest discover
python -m coverage report
```

## 无板复现

下述模拟工具为可选开发依赖。通过 SSH 使用实机时无需 QEMU、Sail 模拟镜像、Node 或浏览器。

### 仅 Linux 和智远指令目录

在 Windows x64，脚本按 SHA-256 验证并解压 [xPack QEMU 9.2.4-1](https://github.com/xpack-dev-tools/qemu-riscv-xpack/releases/tag/v9.2.4-1) 到项目目录。Linux 主机需先提供可用的 `qemu-system-riscv64`。

```bash
python -m rvperf setup
python tools/fetch_simulator.py --download
python tools/prepare_qemu.py --download --clang
python -m rvperf run -c examples/qemu.json
```

`tools/prepare_qemu.py` 从 [Alpine 3.22 riscv64](https://dl-cdn.alpinelinux.org/alpine/v3.22/main/riscv64/) 下载锁定的 Linux、BusyBox 和编译工具，核验 `tools/alpine-rv64.sha256`。`--clang` 为可选附加层，核验 `tools/alpine-clang.sha256`，用于交叉编译器调用测试。默认镜像不接外部网络，不挂载宿主磁盘，每次引导均从内存开始。

### 验证补测、统计和交付

以下测试使用合成日志和临时目录，无需联网或接入实板。POSIX shell 可用时会额外检查生成脚本的分项调度、跳过和热保护逻辑。

```bash
python -m unittest tests.test_select_cases tests.test_retest tests.test_retest_report tests.test_bundle -v
```

完成上面的 QEMU 准备后可运行以下命令。为便于观察自动补测，这里把波动阈值调低到 0.1%。实际触发项目取决于每次采样，模拟结果只用于验证流程。

```bash
python -m rvperf run --qemu --profile quick --samples 3 --auto-retest --cv-threshold 0.1 --retest-samples 3 --bundle
python -m rvperf run --qemu --profile quick --retest-from .runs/BATCH_ID --bundle
```

第二行的 `BATCH_ID` 使用第一行生成的私有批次号。检查新报告中 `devices[].retest` 的触发原因、实际项目及样本数。解压 ZIP 后用 `python -m rvperf verify 解压目录` 校验，确认没有原始脚本或连接日志。

### 增加 ACT4 自检与 Sail 参考

该路径独立于厂商平台，使用临时 QEMU 注册表。需要完整的智远子模块。Windows 还需要 7-Zip，用于从已校验的 [QEMU Windows 安装包](https://qemu.weilnetz.de/w64/) 提取独立可执行文件和固件。脚本不会运行系统安装程序。按顺序执行下面的命令。

```bash
python -m rvperf setup --act4
python tools/fetch_simulator.py --download --act4
python tools/prepare_qemu.py --download --clang
python tools/build_qemu_act4.py
python -m rvperf run -c examples/qemu-act4.json
```

[参考模型 Sail 0.13](https://github.com/riscv/sail-riscv/releases/tag/0.13) 使用 Linux x86_64 二进制。Windows 上额外下载已锁定的 [Debian 启动文件](https://deb.debian.org/debian/dists/stable/main/installer-amd64/current/images/netboot/debian-installer/amd64/)，在不附加磁盘和网卡的 x86_64 虚拟机中运行，指定自定义内存初始化程序并在完成后关机。Linux x86_64 可直接运行 Sail。其他 Linux 主机为 `fetch_simulator.py` 和 `build_qemu_act4.py` 同时添加 `--sail-guest`，并准备 `qemu-system-x86_64`。

模拟数据的生成流程如下。

1. 按 `rvperf/assets/qemu-rv64i.tsv` 校验 ACT4 下的 51 份 `tests/rv64i/I/*.S`，采用上游 QEMU 的模型宏、链接脚本和 Sail 配置。仅提取这 51 个非特权测试所需的头文件常量。此辅助流程不生成厂商平台配置，也不代替实板的标准 ACT4/UDB 构建。
2. 在 RV64 Linux 来宾内编译签名生成程序。Sail 执行签名程序，通过上游 `sig_modify.py` 处理参考结果。将同一原始汇编再次编译成带参考签名的自检 ELF。固定中间目标文件名避免链接器写入随机文件名。
3. 逐个检查源码、参考签名、最终 ELF 及运行器摘要。任一不一致即停止。模拟器半主机调用只用于这些锁定的自检文件。
4. 建立仅属于本次运行的 QEMU 目录。调用智远 `validate`，使用 ACT4 的 `run_tests.py` 驱动 QEMU，再运行智远 `report`，逐项复核结果。Windows 下仅转换日志第一列的路径分隔符，原始日志仍保留在私有目录。
5. 用 `python tools/build_qemu_act4.py --output .work/act4-recheck` 可以在另一目录重新编译，并对照同一个哈希清单。

必要外部包只在显式传入 `--download` 时获取。固定版本可能被上游归档，Debian 的 `current` 地址也会滚动更新。脚本在文件不匹配时停止。请保留校验通过的 `.work/rvemu`、`.work/act4` 缓存供离线复建。若镜像更新，应从可信存档找回相同版本，或在独立环境重新审核版本和摘要。

### 两项可选集成测试

```bash
python tests/controller_guest.py --download
python tests/ssh_guest.py --download
```

- `controller_guest.py` 需先运行 `setup` 和 `prepare_qemu.py`。独立附加 Python、Bash 和 GNU 工具，核对 Linux 控制端、上游自测、`--local`、智远离线接口和证据再导入。它只在内存中使用上游测试适配器和示例选择文件，退出后不保留模拟板卡证据。
- `ssh_guest.py` 要求 OpenSSH 的 `ssh` 与 `ssh-keygen`，以及支持 user 网络的 QEMU。Windows 使用 `fetch_simulator.py --act4` 提取的完整版 QEMU。临时 SSH 服务仅转发到随机的 `127.0.0.1` 端口，来宾网络隔离，禁止密码登录和 root 登录。每次创建临时用户密钥与独立的主机信任文件，不使用实验室 SSH 别名、已有身份或密钥代理。加 `--probe-only` 仅验证连接。
- 对应 APK 摘要分别位于 `tools/alpine-controller.sha256` 和 `tools/alpine-ssh.sha256`。它们不打入正常评测镜像。

## 静态页面和 PDF

界面测试和自动 PDF 导出需要可供 Node.js 加载的 `playwright` 和 Chromium。可以使用 Playwright 自带的浏览器，也可将 `RVPERF_BROWSER` 指向已有 Chrome 的可执行文件。浏览器中的打印按钮无需 Node.js。

先运行一次评测生成站点。将 `BATCH_ID` 替换为 `site/runs/` 下要导出的批次目录名。

```bash
node tests/report-ui.cjs site .work/ui
node tools/print_report.cjs site/runs/BATCH_ID output/pdf/report.pdf
```

多设备批次需要在 PDF 命令最后附加设备 ID。自动导出器校验报告的四个内容文件，加载本地 HTML，去除绝对文件链接风险并按 A4 打印选定设备。生成 PDF 后可用 `pdfinfo`、`pdftoppm -png` 核对页数和渲染。PDF 作为单独的交付件，未加入原始批次的文件集合。

## Python 包

```bash
python -m pip wheel --no-deps --wheel-dir dist .
python -m pip install --no-deps dist/riscv_performance-1.0.0-py3-none-any.whl
rvperf --version
```

安装 wheel 提供 `rvperf` 命令和全部运行资源。示例、实验工具和文档随源码包提供。校验与发布命令可在未准备上游源码的环境使用。访问设备之前请先按 [接入指南](lab-guide.md) 运行 `setup`。
