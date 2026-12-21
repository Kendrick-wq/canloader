# Canloader

通过 PLCnext 的 CAN 扩展模块查询设备并升级 BCMU 和 BMU 固件。仓库包含 PLC 收发工程、在 PLC 上运行的 Python 升级程序、Windows 客户端，以及独立的 Hypercharger 站点数据分析工具。

Windows 客户端通过 SSH 连接 PLC。PLC 上的 Python 程序通过本机 GDS 接口调用 CAN 收发工程。BCMU（Net 0）和 BMU（Net 1）共用一条物理 CAN 通道，通过报文中的 Net 字段区分。当前工程配置为 AXC F 3152、AXL F IF CAN 1H、500 kbps。

## 仓库目录

| 路径 | 内容 |
| --- | --- |
| [`plc-can-rx/`](plc-can-rx/README.md) | PLCnext Engineer 工程和 ST 源码，提供接收历史、单帧和批量发送接口 |
| [`python/`](python/README.md) | Python Canloader，负责解析固件、执行升级和保留升级日志 |
| [`customer-upgrade/`](customer-upgrade/README.md) | Windows 客户端，支持设备查询、固件升级、取消任务和下载日志 |
| [`hypercharger-analysis/`](hypercharger-analysis/README.md) | 离线批量分析 CSV 和 XLSX，支持曲线查看、规则识别和导出结果 |
| [`scripts/`](scripts/) | 命令行启动和 CAN 循环采集脚本 |
| [`canbus/`](canbus/) | CANbus 库、官方文档及 PLCnext Engineer 例程 |
| [`docs/`](docs/plc-can-gateway.md) | PLC 与 Python 的接口和部署配置 |

## 快速开始

**Windows 固件升级。** 完整解压 `PLC-BCMU-Upgrader.zip`，双击 `PLC-BCMU-Upgrader.exe`。连接 PLC 后查询设备，核对地址和 Boot/App 版本，选择 BCMU 或 BMU 对应的 HEX，再开始升级。交付包的构建步骤见[客户端说明](customer-upgrade/README.md)。

**PLC 命令行调试。** 部署 PLC 收发工程、Python 程序和 GDS 依赖后，在 PLC 的 `/opt/canloader` 中运行 `python3 canloader --check` 检查接口。把单个固件文件放在该目录后，可用 `python3 canloader --dry-run` 检查固件解析。正式升级的命令和日志位置见 [Python 说明](python/README.md)。

**修改 PLC 收发程序。** 使用 PLCnext Engineer 2026.0.5 打开当前工程：Hyper Charger 使用 [CanDuplex-Slot7-500k-LTS-24.0.9.pcwex](plc-can-rx/CanDuplex-Slot7-500k-LTS-24.0.9.pcwex)，Mega Power 使用 [MegaPower-PN-24.pcwex](plc-can-rx/MegaPower-PN-24.pcwex)。工程结构、接口变量和收发验证步骤见 [PLC 工程说明](plc-can-rx/README.md)。

**离线分析站点数据。** 双击 [Hypercharger 分析工具](hypercharger-analysis/index.html)，导入 CSV 或 XLSX 文件，查看曲线和规则识别结果。

## 客户端后续功能

软件升级已可使用，无需 Excel。数据查看和参数配置共用 Excel 协议模板；数据查看已接入实时 CAN 采集与解析，参数读写仍待接入。方案见[客户端说明](customer-upgrade/README.md#功能与页面规划)。
