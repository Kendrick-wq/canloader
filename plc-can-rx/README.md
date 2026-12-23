# PLCnext CAN 收发工程

当前部署使用以下两个 AXC F 3152（Runtime 24.0.9 LTS）工程：

- **Hyper Charger**：[CanDuplex-Slot7-500k-LTS-24.0.9.pcwex](CanDuplex-Slot7-500k-LTS-24.0.9.pcwex)，已编译输出位于 `CanDuplex-Slot7-500k-LTS-24.0.9/`。
- **Mega Power**：[MegaPower-PN-24.pcwex](MegaPower-PN-24.pcwex)，面向 `192.168.20.12` 的 PROFINET 远程 CAN 架构。

旧的 AXC F 2152 工程和早期 CanDuplex 归档已清理；需要历史版本时从 Git 历史恢复。

## Mega Power 参数任务临时过滤版

运行 `python customer-upgrade/mega_param_project.py`，在 PLCnext Engineer 2026 中打开
`dist/mega-power-auto/MegaPower-PN-24-ParamAuto.pcwex` 并重建。生成器从仓库原工程读取硬件和端口映射，
合并 `CanReceive.st/.var` 和 `ParamFilter.st/.var`，同时设置 ESM 和三站 PROFINET 为 1 ms。
用 `python customer-upgrade/build_mega_driver.py "<新工程的 PCWE 目录>" --output-dir dist/mega-power-auto`
打包。构建控制台时使用该目录的 `mega-3152-bess.tar.gz`，保留包内的 `selected_history` 标记。

| 站点 | 程序 | CAN 模块节点 |
|---|---|---|
| 21 | main12 | 14 |
| 22 | main13 | 34 |
| 23 | main14 | 54 |

三站持续处理模块握手，采集端只启用选中站的历史写入。每次进入、查询、写入或退出参数配置时，
选中站用 `AXL_CAN_Para29_3` 临时接收目标簇发往 C8 或 FF 的参数回复（功能 3、6、9，索引 0B–0E）。
收到功能块确认且 FIFO 排空后才开始发送。任务结束恢复接收所有 ID，空闲等待下一次操作期间不保持过滤。
超过 15 秒未续期时 PLC 自行尝试恢复。此机制不改变 BCMU 的配置状态。

检查任务 `result.json` 的 `rx_before`、`rx_filtered`、`rx_after` 和 `filter_restored`。
比较过滤期间的 `fifo_overruns` 增量，分开检查 `history_misses` 和 `queue_drops`。
若恢复未确认，先核查 `CanFilterState`（0 正常、2 已过滤、6 恢复失败）、`CanFilterDiag`、
`CanFilterPnRead` 和 `CanFilterPnWrite`，不要重发结果不明的参数写入命令。


## Runtime 24.0.9 LTS（AXC F 3152）

当前现场 Runtime 为 `24.0.9.163`（Firmware 2024.0.9 LTS），使用 [CanDuplex-Slot7-500k-LTS-24.0.9.pcwex](CanDuplex-Slot7-500k-LTS-24.0.9.pcwex)。工程沿用 Slot7、500 kbps、5 ms 的收发配置；控制器的目标固件为 `04/2024.0.0`，编译产物 `PCWE.software-package-manifest.json` 中为 `targetFirmwareRevision: 24.0.0`。

用 PLCnext Engineer 2026.0.5 打开该工程，执行“项目 → 重建”。编译完成后，在 `Binaries/CanDuplex-Slot7-500k-LTS@binary/.../Configuration/Projects/PCWE` 取得 PCWE；本仓库也保存了一份已编译输出：[CanDuplex-Slot7-500k-LTS-24.0.9](CanDuplex-Slot7-500k-LTS-24.0.9)。

重新打包运行包：

```powershell
python customer-upgrade/build_release.py `
  --driver plc-can-rx/CanDuplex-Slot7-500k-LTS-24.0.9 `
  --grpc-assets build/plc-can-rx/grpc `
  --output build/customer-web-assets/release.tar.gz
```

运行时 Python 是 3.10，因此重新构建 EXE 时必须同时加入 `build/customer-web-assets/runtimes`（尤其 `runtimes/cp310`）；只打包根的 `dependencies.tar.gz` 会提示 `Offline package cp310 is missing`。

## CAN 模块与任务

`CanReceive.st` 和 `CanReceive.var` 包含 IEC 61131-3 收发代码和变量。收发共用 `AXL_CAN_COMM_4` 实例，按 CANbus_11 库的 E_1000 例程接入。接收模式 2 为每帧使用独立槽位，保留重复 ID 的报文。`IN64byte` 映射至 `main12.CanInputPD`，`main12.CanOutputPD` 映射至 `OUT64byte`，用于模块收发握手。启动时没有待发送帧。

## 脚本发送接口

由一个本机进程负责写入。变量路径以 `Arp.Plc.Eclr/main12.` 开头。提交变量为未映射的 GDS 输入端口，状态可像接收变量一样用本机 gRPC 读取。

1. 等待 `CanTxReady`，读取 `CanTxResultSequence`。新请求序号为结果序号加一，从 1 开始，最大值后回到 1。
2. 先写入 `CanTxFrame` 的 `diID`、`iDLC`、`xFrameFormat`、`xFrameType` 和 `arrData[1..8]`，核对写入结果。标准帧 ID 为 11 位，扩展帧 ID 为 29 位。扩展帧和远程帧的对应标志为 TRUE。
3. 将序号单独写入 `CanTxSubmitSequence` 来提交，每次只提交一帧。结果序号匹配前保持整个请求不变。连接异常时先核对该序号和 PLC 是否重启，再决定下一步。
4. `CanTxAcceptedSequence` 等于请求序号表示 PLC 已处理该提交。完成后 `CanTxResultSequence` 等于请求序号，同周期的 `CanTxResult` 给出结果。

| 结果 | 含义 |
| --- | --- |
| 1 | 功能块确认已交给 CAN 模块的发送 FIFO。物理总线出帧由对端抓包验证。 |
| 2 | ID 或 DLC 无效。 |
| 3 | 接口未就绪或 TX 故障已锁定。 |
| 4 | 交接超时或总线故障，交付结果不确定。置位 `CanTxFault` 并停止接受新发送任务。检查现场和对端后，可通过重启 PLC 应用重新初始化。程序不会重放这帧。 |

`CanTxModulePending` 提供模块发送缓冲排队信息。模块报告待发送达到 60 帧时，PLC 暂缓接收下一条发送任务，脚本应继续等待当前请求结果。

## 批量发送接口

同一时刻由一个本机进程负责发送。新批量接口和单帧接口共用模块，在一批完成后可切回单帧发送。批量发送期间不要直接写库内部的 `CanData.arrMessagesSend`。

1. 等待 `CanBatchReady`，读取 `CanBatchResultSequence`。新请求序号是结果序号加一，从 1 开始，达到 UDINT 最大值后回到 1。
2. 将 1 至 208 帧按下表打包，通过 GDS `IDataAccessService.Write` 写入 `CanBatchPayload`（`ARRAY[0..831] OF DWORD`），再写入 `CanBatchCount`（`INT`）。每帧占四个连续 DWORD，第一帧从索引 0 开始。只使用前 `4 × CanBatchCount` 个 DWORD。
3. 在确认以上写入成功后，单独写 `CanBatchSubmitSequence`（`UDINT`）来提交。保持输入直至 `CanBatchAcceptedSequence` 等于提交序号。其它发送请求应等这批结束后再提交。
4. `CanBatchBusy` 表示正在处理，`CanBatchHandoffCount` 给出已交给模块的帧数。读到 `CanBatchResultSequence` 匹配时，再检查同一 PLC 周期的 `CanBatchResult` 和 `CanBatchHandoffCount`。

| 每帧的字偏移 | 内容 |
| --- | --- |
| 0 | bit 0–28 为 CAN ID，bit 29 为扩展帧，bit 30 为远程帧，bit 31 保留为 0。 |
| 1 | DLC，值 0–8。 |
| 2 | 数据字节 0–3，字节 0 占最低 8 位。 |
| 3 | 数据字节 4–7，字节 4 占最低 8 位。 |

PLC 在发送前校验整批，按顺序分组交给模块。返回码沿用单帧定义。结果 1 表示所有帧已交给模块，结果 2 或 3 表示整批拒绝，结果 4 表示仅能确认已交接的前缀，剩余帧的交付结果不确定。发生结果 4 时停止发送，检查对端状态后再决定是否重新初始化和重试。

批量输入为 PLC 顶层的标量数组。Python `canloader` 使用批量接口发送段数据，控制帧仍走单帧接口。用 `--check` 确认批量接口就绪，再在隔离总线上验证帧顺序、整段吞吐和故障反馈。

## 在线验证

在允许 PLC 暂停的维护窗口内，通过 PLCnext Engineer 将工程写入并启动。使用现有的工程在线诊断，或在已有安全配置下通过 PLCnext OPC UA 读取 `main12` 的诊断变量。

| 变量 | 检查内容 |
| --- | --- |
| `CanRxReady`、`CanRxDiag`、`CanRxAddDiag` | 功能块已进入运行，主诊断码为 `16#8000` |
| `CanRxCount`、`CanRxLast` | 计数随报文增长，末帧 ID、DLC 和数据与已知报文一致 |
| `CanRxHistory`、`CanRxLastIndex` | 最近 200 帧，最后写入槽由索引给出。`xUsed = FALSE` 表示该历史槽尚无数据 |
| `CanRxTxCount` | 功能块累计交给模块发送 FIFO 的报文数，现场未提交发送时预期为 0 |
| `CanRxBusOff`、`CanRxOverrun`、`CanRxInvalid` | 分别指示总线关闭、接收溢出、非法长度，后两项会保持到程序重新初始化 |
| `CanRxOverrunEvents` | 检测到的溢出上升沿次数。一次溢出可能涉及多帧。 |
| `CanRxModulePending`、`CanRxModuleHighWater` | 模块报告的接收队列深度及其观测峰值 |

历史槽的 `udiSequence` 从 1 开始，最大值后回到 1，用于检测脚本是否漏读被覆盖的槽位。现场验收应在隔离的 500 kbps 测试总线上运行。先让对端发带连续序号的帧，核对 PLC 和脚本的数量、ID、DLC 及数据。再提交已知的 PLC 发送帧，确认对端每帧收到一次。最后按现场峰值及突发流量同时收发，并核对对端序号、PLC 溢出和脚本漏帧。仅在实测通过的负载和采集间隔内确认无丢帧。

## PLC 上的循环日志

`scripts/log-plc-can.py` 通过 PLCnext 本机 gRPC Unix socket 订阅 `main12` 的接收历史，每 200 ms 取一次来自同一个 PLC 任务周期的快照。采集阶段写入临时文件，每 60 秒原子替换 `can.log`。因此 `can.log` 始终供查看最近一个完整的 60 秒窗口，启动后第一分钟内正在采集的内容位于 `.can.log.next`。

设备上的目录为 `/opt/plcnext/canlog`。SSH 登录后可查看最近十行。

```sh
tail -n 10 /opt/plcnext/canlog/can.log
```

日志中的时间是 PLC 读到快照时的 UTC 时间，同一批帧可能具有相同时间。`plc_rx_overrun=1` 表示 PLC 端曾发生溢出，`logger_missed_frames` 表示采集端从序号判断缺失的帧数。

脚本的 Python 依赖为 `grpcio==1.71.2`、`protobuf==5.29.5` 和 [PLCnext 官方 gRPC 定义](https://github.com/PLCnext/gRPC/tree/64e9e97c515e6f55e83b102ece962b46bac563c8/protobuf)生成的 Python 存根。设备上已放在 `/opt/plcnext/canlog/deps`。重新运行时，在该目录执行 `PYTHONPATH=deps python3 log-plc-can.py`。脚本使用本地锁防止多个实例同时覆盖同一个日志。

## Mega Power · PROFINET 远程 CAN（AXC F 3152）

[MegaPower-PN-24.pcwex](MegaPower-PN-24.pcwex)面向 `192.168.20.12` 的 AXC F 3152 / Runtime 24.0.9.163，用于验证 PROFINET 远程 CAN 架构：

```text
AXC F 3152（IO Controller）
  └─ PROFINET
      └─ bess1（AXL F BK PN TPS，192.168.20.21/24）
          └─ 另两站 bess2（192.168.20.22）、bess3（192.168.20.23）使用相同五槽组态
          ├─ 1  AXL SE DO16/1
          ├─ 2  AXL SE DI16/1
          ├─ 3  AXL SE RS485
          ├─ 4  AXL SE SC-A
          └─ 5  AXL F IF CAN 1H（500 kbit/s）
```

工程复用 `main12` 的 `CanRx*` 读取接口。第 5 槽的 `Arp.Io.PnC/14.CAN_IN` 和 `Arp.Io.PnC/14.CAN_OUT` 分别连接 `main12.CanInputPD` 和 `main12.CanOutputPD`。前四槽按实际硬件组态，未增加业务控制逻辑。

注意：

- 三站站名与地址为 `bess1=192.168.20.21`、`bess2=192.168.20.22`、`bess3=192.168.20.23`，网关为 `192.168.20.1`。部署前确认同一二层网络内站名唯一且没有被其他设备占用。离线修改工程不会改变设备当前地址。
- 三个站分别使用 `main12`、`main13`、`main14` 三套程序实例；CAN 过程映像对应 `Arp.Io.PnC/14`、`/34`、`/54`，CRInputFrameID 分别为 `36864`、`36865`、`36866`。CAN 参数按客户 PMS 的 bess1 配置（0x560=0、0x561=0、0x562=500000）。
- PLCnext Engineer 2026.0.5 重建时会提示 DO16/1 和 DO16 两条设备描述弃用警告。替换描述后需核对生成的 `device-aruid-1.tic` 包含第 1 至 5 槽，第 5 槽 ModuleId 为 177。
- 本工程当前仍保留原工程中的本地 Axioline F 节点，仅用于沿用原程序；若现场没有本地模块，诊断中可能出现本地模块缺失，不影响 PROFINET 远程 CAN 收发。
- 20.12 的启动/停止开关必须处于 RUN 位置。若 PLC 状态为 `Stop|SuspendedBySwitch`，RSC 的 Start 会被 `Arp.Hardware.DeviceHmi` 拒绝，日志会记录 `Start/Stop switch is not in position 'Run'`。
- 编译输出位于 `Binaries/MegaPower-PN-24@binary/RES_*/Configuration/Projects/PCWE`，按 `PCWE` 目录打包后提取到 `/opt/plcnext/projects/PCWE`。
