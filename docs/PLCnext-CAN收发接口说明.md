# PLCnext CAN 收发接口说明

上层业务通过 Python 类 [PlcGdsCan](../python/canloader/plc_gds.py) 收发 CAN 报文。这个类运行在 PLC 的 Linux 系统中，通过本机 gRPC 接口读写 PLCnext 全局数据空间（GDS）中的变量。PLC 工程负责与 CAN 扩展模块交换数据。

开发新的上层业务时，只要现有工程已运行且接口满足需求，就可以通过 SSH 在 PLC 上运行 Python 脚本，无需打开 PLCnext Engineer。

## 1. 从电脑到 CAN 总线

```text
客户电脑
  网页界面 + 本地 Python 服务
           │ SSH 执行任务、回传数据和进度，SFTP 传送文件
           ▼
PLC 的 Linux 系统
  /opt/canloader/ 下的 Python 业务程序
           │ 调用 PlcGdsCan
           ▼
  本机 gRPC 接口 /run/plcnext/grpc.sock
           │ 读写、订阅 GDS 变量
           ▼
  PLCnext Runtime → PCWE 工程 → main12
           │ AXL_CAN_COMM_4 功能块与 Axioline 过程数据
           ▼
  AXL F IF CAN 1H 扩展模块
           │ CAN 500 kbps
           ▼
       BCMU / BMU
```

| 位置 | 用途 |
| --- | --- |
| `/opt/plcnext/projects/PCWE/` | PLCnext Runtime 加载的 CAN 收发工程 |
| `/opt/plcnext/projects/PCWE/Plc/Eclr/eCLR.img` | 编译后的 PLC 程序 |
| `/opt/plcnext/projects/current` | 当前工程的软链接，调试设备上指向 `PCWE` |
| `/opt/canloader/runtime/device_job.py` | 工具通过 SSH 启动的任务入口 |
| `/opt/canloader/releases/<版本哈希>/python/canloader/` | 当前版本的 Python 业务代码和 `plc_gds.py` |
| `/opt/canloader/dependencies/` | Python 依赖缓存 |

工程归档对应 AXC F 3152 控制器，CAN 收发任务配置为 5 ms。收发共用一个 `AXL_CAN_COMM_4` 实例。模块的 `IN64byte` 映射到 `main12.CanInputPD`，程序的 `main12.CanOutputPD` 映射到模块的 `OUT64byte`。Python 通过下述 GDS 接口操作，硬件握手由 PLC 任务完成。

## 2. Python 如何访问 GDS

PLCnext Runtime 提供两个 gRPC 服务，使用 Protobuf 编码。PC 端只需通过 SSH 启动 PLC 上的业务任务，无需把 gRPC 端口开放到客户网络。

| 接口 | 当前用法 |
| --- | --- |
| `IDataAccessService` | 读取就绪状态和发送结果，写入报文及提交序号 |
| `ISubscriptionService` | 订阅接收状态、计数器和历史缓存，读取同一快照中的数据 |
| 本机 Unix Socket | `/run/plcnext/grpc.sock` |
| 默认变量前缀 | `Arp.Plc.Eclr/main12.` |

下文变量名均省略前缀。例如，接收历史的完整路径为 `Arp.Plc.Eclr/main12.CanRxHistory`。如果更换 PLC 程序实例名，可在构造 `PlcGdsCan` 时指定 `prefix`。变量类型、结构或握手方式发生变化时，还需适配 Python 接口。

## 3. 接收报文

PLC 将每一帧写入 200 帧环形缓存。同一个 CAN ID 连续出现时，每一帧各占一个槽位。Python 首次订阅时以当前计数为起点，后续根据计数增量和最新槽位，按顺序取出新帧。

| GDS 变量 | 含义 |
| --- | --- |
| `CanRxReady` | 接收接口已就绪 |
| `CanRxCount` | 接收累计序号，达到上限后从 1 开始 |
| `CanRxLastIndex` | 最新一帧在环形缓存中的位置 |
| `CanRxHistory` | 最近 200 帧，包含有效标志、CAN ID、DLC、序号、扩展帧标志、远程帧标志和最多 8 字节数据 |
| `CanRxOverrun` | 接收溢出标志 |
| `CanRxBusOff` | CAN 控制器进入 Bus-Off 状态 |
| `CanRxInvalid` | 接收数据无效标志 |
| `CanRxDiag`、`CanRxAddDiag` | 模块诊断码和附加诊断码 |

### 如何判断有没有丢帧

| 检查位置 | 现象与含义 |
| --- | --- |
| CAN 模块与 PLC | 检查 `CanRxOverrun`、`CanRxBusOff` 和诊断码 |
| PLC 环形缓存 | 如果两次快照之间新增超过 200 帧，较早的帧会被覆盖。Python 检测到缺帧会输出 `PLC CAN receive missed … frame(s)` |
| Python 接收队列 | 队列容量为 2048 帧。队列满时移除最旧帧，`dropped_frames` 增加 |
| PC 实时状态页 | [telemetry.py](../python/canloader/telemetry.py) 每秒按数据键汇总并回传最新值，同一秒的中间更新可能不显示。需要逐帧分析时应使用报文采集功能 |

例如总线实际接收速率为 1000 帧/秒时，200 帧历史仅覆盖约 200 ms。能否完整接收还取决于突发流量、PLC 调度和 Python 消费速度，需要在目标负载下验证。

## 4. 发送报文

**同一时间只允许一个发送方写入提交变量。** 单帧和批量发送共用 CAN 模块。多个独立脚本同时提交可能覆盖彼此的数据，Python 实例内部的锁无法协调其他进程。

### 4.1 单帧发送

用于主动查询、参数配置和控制指令。Python 调用 `send(frame)`，底层按以下顺序执行。

1. 等待 `CanTxReady`，读取 `CanTxResultSequence`，计算下一序号。序号从 1 开始，达到 UDINT 上限后回到 1。
2. 写入 `CanTxFrame` 的 `diID`、`iDLC`、`xFrameFormat`、`xFrameType` 和 `arrData[1..8]`。标准帧使用 11 位 ID，扩展帧使用 29 位 ID。
3. 确认数据写入成功后，单独写入 `CanTxSubmitSequence`。在结果返回前保持请求内容不变。
4. `CanTxAcceptedSequence` 与请求序号一致，表示 PLC 已处理该提交。等待 `CanTxResultSequence` 匹配，再检查同一快照的 `CanTxResult`。

`CanTxModulePending` 表示模块发送缓冲区的排队情况。待发送达到 60 帧时，PLC 暂缓接收下一条发送任务。`CanTxFault` 表示发送故障已锁定。

### 4.2 批量发送

固件升级使用批量接口减少 gRPC 往返。一次可提交 **1 至 208 帧**。Python 可以调用 `send_batch(frames)`，也可以先用 `stage_batch(frames)` 预写数据，再用 `send_staged_batch(batch)` 提交。

| GDS 变量 | 含义 |
| --- | --- |
| `CanBatchReady`、`CanBatchBusy` | 批量接口是否就绪、是否正在处理 |
| `CanBatchPayload` | 报文数组，类型为 `ARRAY[0..831] OF DWORD` |
| `CanBatchCount` | 本批帧数 |
| `CanBatchSubmitSequence` | Python 在数据和帧数写入成功后单独提交的请求序号 |
| `CanBatchAcceptedSequence` | PLC 已处理的提交序号 |
| `CanBatchHandoffCount` | 已交给 CAN 模块的帧数 |
| `CanBatchResultSequence`、`CanBatchResult` | 已完成的批次序号及结果码 |

每帧占 4 个连续 DWORD。第 1 个字的位 0–28 为 CAN ID，位 29 为扩展帧标志，位 30 为远程帧标志，位 31 保留为 0。第 2 个字为 DLC，范围 0–8。第 3、4 个字分别存放数据字节 0–3、4–7，每组首字节在最低 8 位。

### 4.3 如何判断发送成功

| 结果码 | PLC 返回的含义 | 上层处理 |
| --- | --- | --- |
| 1 | 已交给 CAN 模块发送 FIFO | 批量任务还要核对交接帧数。需要业务确认的命令继续等待对端应答 |
| 2 | 报文 ID、DLC 或批量参数无效 | 检查报文格式和帧数 |
| 3 | 接口未就绪或发送故障已锁定 | 检查就绪状态及故障标志 |
| 4 | 交接超时或总线故障，交付结果不确定 | 停止发送，核对已交接帧数和对端状态，避免重复执行 |

**模块接收报文、总线实际发出报文、BCMU 执行成功是三个不同的确认点。** 例如，参数下载应等待 BCMU 写完成和空闲应答，再回读比较。若连接中断或回读超时，应先查询实际值，再决定是否重写。

## 5. Python 调用示例

在 PLC 上使用现有运行环境时，`PYTHONPATH` 需要包含对应版本的 `python/` 目录和依赖目录。工具的 [device_job.py](../customer-upgrade/device_job.py) 会为任务设置这些路径。

以下脚本只订阅当前工程公开的接收数据，不主动发送 CAN 指令。按 Ctrl+C 退出后，PLC 底层收发任务继续运行。

```python
import logging

from canloader.plc_gds import PlcGdsCan

can = PlcGdsCan(logging.getLogger("can-monitor"))
try:
    can.start()
    while True:
        frame = can.wait_for_frame(timeout=1.0)
        if frame is None:
            continue
        print(f"ID={frame.can_id:08X} DATA={frame.data.hex(' ').upper()}")
except KeyboardInterrupt:
    pass
finally:
    can.close()
```

| Python 方法或属性 | 用途 |
| --- | --- |
| `start()` / `close()` | 建立订阅或释放当前 Python 实例的连接 |
| `wait_for_frame(timeout)` | 取一帧，超时返回 `None` |
| `drain_frames()` | 一次取出当前 Python 队列中的全部报文 |
| `status` | 读取接口缓存的状态和诊断信息 |
| `send(frame)` | 提交单帧并等待 PLC 返回结果 |
| `send_batch(frames)` | 提交一批报文 |
| `stage_batch(frames)` / `send_staged_batch(batch)` | 将预写数据和提交批次分开执行 |
| `read_batch_status()` | 查询批量发送进度、序号和结果 |

## 6. 上层业务与源码

| 功能 | 入口 | CAN 接口 |
| --- | --- | --- |
| 实时数据查看 | [telemetry.py](../python/canloader/telemetry.py)、[live_data.py](../customer-upgrade/live_data.py) | PLC 端汇总接收数据，PC 端按 Excel 模板解码 |
| ADSC、CVOW 主动查询 | [device_job.py](../customer-upgrade/device_job.py) | 发送查询指令，读取返回数据 |
| 参数配置 | [params.py](../python/canloader/params.py) | 单帧请求、状态确认、分帧读写和回读校验 |
| 控制指令 | [work_state.py](../python/canloader/work_state.py)、[device_job.py](../customer-upgrade/device_job.py) | 构造并发送单帧 |
| 固件升级 | [loader.py](../python/canloader/loader.py) | 单帧控制、批量发送、接收应答 |
| 原始报文采集 | [capture.py](../python/canloader/capture.py) | 接收并保存原始帧 |

底层实现见 [PLC 收发逻辑](../plc-can-rx/CanReceive.st)、[PLC 变量定义](../plc-can-rx/CanReceive.var)、[批量数据类型](../plc-can-rx/CanBatch.dt) 和 [PLC 工程说明](../plc-can-rx/README.md)。

## 7. 客户 PMS 已使用 CAN 时如何接入

以上说明对应当前独立 CAN 工程。客户 PMS 是否已公开兼容的 GDS 变量，需要现场核实。**在确认前，不要直接覆盖客户的 PCWE 工程，也不要启动第二个功能块同时控制同一 CAN 模块。**

优先让客户现有 PLC 程序统一管理硬件、接收分发和发送仲裁。双方需要确认以下接口。

- **接收**：能否提供只读历史缓存、连续序号、最新位置、溢出和总线状态。只提供最新值时，无法保证还原每一帧。
- **发送**：是否有独立提交入口、接收确认、完成结果以及与 PMS 的调度规则。升级还要确认可用带宽和批量发送能力。
- **权限与运行条件**：哪些操作允许在线执行，哪些需要进入维护窗口，发生超时后由谁确认设备状态。

若客户已有兼容接口，可在 `plc_gds.py` 中适配，保留上层业务逻辑。若客户不改 PMS 且没有可读取的接口，应先评估独立监听设备。只读订阅已有 GDS 数据与硬件层的 CAN 静默监听是两种不同能力。
