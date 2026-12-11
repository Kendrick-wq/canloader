# PLC BMS 数据监控工具

本机使用时双击 `customer-upgrade/PLC-BMS-Data-Console.exe`，网页会自动打开。后续本机更新覆盖同一路径的 EXE。

## 功能与页面规划

连接 PLC 后默认进入数据查看，通过顶部标签切换功能。数据查看和参数配置共用一份 Excel 模板，页面为全宽工作区，不显示左侧设备列表；软件升级保持「左侧升级设置 + 右侧状态/设备表」布局，上传进度只保留 HEX 固件。进入软件升级后底栏只保留 SSH 连接和操作按钮，隐藏模板、数据采集和刷新状态。

| 标签 | 功能 | 进度 |
| --- | --- | --- |
| 数据查看 | 导入明文 `.xls` 或 `.xlsx`，按「当前状态」的主索引、子索引显示实时 CAN 值 | 已接入实时 CAN 数据，趋势图待接入 |
| 参数配置 | 加载模板「配置参数」工作表的全部参数，展示地址、参数名、实际值、回读值和一致性结果 | 界面已完成，读写逻辑待接入 |
| 软件升级 | 查询 BCMU（Net 0）和 BMU（Net 1），选择 HEX 升级，查看进度和日志 | 已可使用，无需 Excel |
| 报文采集 | 在 PLC 上采集 1–60 秒原始 CAN 报文，完成后下载只包含 `frames.csv` 的压缩包 | 已接入 PLC 脚本和页面，需先完成运行环境部署 |

### 数据查看页面

主内容采用全宽布局，左右只保留很小的边距；顶部不再重复显示连接状态。底部固定状态栏显示连接、当前簇、模板、采集状态和刷新周期，右侧提供「断开连接」和「选择模板」按钮，并带阴影分隔。

加载模板后，数据查看分为三个标签：

- **状态概览**：默认首页。左侧电池图标显示 SOC，电池旁边显示带图标的电池簇总压、电流、功率、软件版本、剩余电能和总容量；下方是采集控制、接触器/开关状态和当前告警。右侧不再分页，系统信息、单体特征、主控箱信息、能量信息四类全部展开，右侧区域支持独立滚动；模板中不存在的字段自动隐藏。电池簇选择放在「状态概览 / 详细状态 / 指令下发」标签行右侧，三个页面共用。充放电状态和工作状态直接解析成文字放在图标中，告警只显示当前发生的告警/故障。
- **详细状态**：左侧只列出只读主索引；点击某个主索引，右侧显示它的全部子索引、变量、实时值、类型和说明。单体电压、单体温度、连接器温度等带范围的数组会按 1、2、3… 全部展开成编号值格。类别筛选和搜索只影响左侧列表。
- **指令下发**：列出模板中属性包含 W（可写）的主索引；详细状态只保留只读主索引。

连接窗口提供「免登录进入」，不连接 PLC 也可以加载 Excel 模板查看数据结构和告警定义；实时值需要连接 PLC 并查询设备。

### 报文采集

顶部「报文采集」标签在 PLC 上启动原始 CAN 报文采集。采集时长 1–60 秒，完成后下载压缩包，包内只有 `frames.csv`，列为 `timestamp_s,can_id,extended,remote,dlc,data`。采集会暂停实时解析数据流；升级或查询进行中不能开始采集。

### 本地数据存储

状态概览左侧提供一个「开始存储 / 停止存储」切换按钮，和查询设备同一行，不需要选择列，默认记录模板中的全部数据项；数组项会自动展开成多列。每行第一列是记录时间，其余列是各数据项当前值。开始存储后按刷新周期直接写入工程目录下的 `data/<时间>_第N簇/` 文件夹，每个模板页面一个 CSV，例如 `簇数据.csv`、`单体电压.csv`、`单体温度.csv`、`能量数据.csv`。CSV 的单位写在表头中，例如 `单体电压值 [0] (V)`，数据格只保留数值。停止存储只关闭文件，不再下载或手动导出 CSV；数据不会写入 PLC。

### 运行环境检测

连接 PLC 后，网页自动调用 `/environment` 检查 PLC 上是否已有当前版本的 CAN 运行库和 Python 依赖。检查通过才进入正常功能；缺少依赖时弹出「运行环境检测」窗口，点击「下载依赖并部署」调用 `/environment/deploy`，由 PLC 端完成依赖上传、校验和部署。部署成功后自动重新检测并关闭窗口。部署过程复用现有发现流程，因此也会完成设备查询；若返回 CAN 驱动未安装，需要按提示安装驱动后重新检测。

### 主索引 51 开关量

详细状态和状态概览的接触器/开关状态区域都会把输出开关量按位展开：

- bit0：负极接触器状态
- bit1：主接触器状态
- bit2：预充接触器状态
- bit8：硬接点 1 状态
- bit9：硬接点 2 状态

每位显示「闭合」或「断开」，同时保留原始位域值。协议没有定义隔离开关状态位；主索引 71 子索引 5 是 MCCB 隔离开关脱扣控制命令，不是状态反馈。输入开关量的协议描述未给出各位定义，因此暂不解析。

### 主动查询

详细状态右上角每个主索引都有「主动查询」按钮。点击后先清空该主索引当前显示的数据；对于需要主动查询的索引（参数异常信息 72、调试数据 75、单体温度/电压功能信息 96/97、单体 ADSC 160/161），再通过 PLC 向 BCMU 发送查询请求，等待回复帧更新；其他索引只清空当前数据，不发送查询。查询请求使用扩展帧功能码 8，目标地址为当前簇地址。

## 语言

底部状态栏提供语言选择，支持中文和 English，选择会保存在本机浏览器。界面标签、按钮、状态和提示会切换语言；Excel 中的协议变量名、告警名称和说明属于原始协议内容，保持模板原文。

## 实时数据方案

数据查看只使用 CAN ID 中的簇地址和主索引，不使用升级时的 Net 号：

- `0x0C50FF59`：`0x50` 是设备地址（第 1 簇，范围 `0x50`–`0x58`，最多 9 簇），最后一个字节 `0x59` 是主索引 89；中间 `0xFF` 为数据报文标识。
- 数据第一个字节的低 3 位是数据项数（`data[0] & 0x07`），第二个字节是起始子索引。
- 每个数据项长度由 Excel 数据类型决定：`U8/S8` 1 字节，`U16/S16` 2 字节，`U32/S32` 4 字节，按小端解析。
- 显示格式来自 Excel：`10` 十进制、`16` 十六进制、`2` 位域；比例和单位优先读取 Excel，缺失时从说明里的「单位:0.1V」等文字提取。
- 例如 `0x0C50FF59` 的 `43 00 02 00 00 00 19 00`：数据项数 `0x43 & 7 = 3`，起始子索引 0，得到子索引 0=0.2 V、1=0.0 V、2=25 ℃。
- `0x0C50FF54` 的 `01 02 00 04 00 00`：子索引 2 的一项 U32，小端 `0x00000400` = 1024 kΩ。

连接 PLC 后，在数据查看页加载 Excel 并点击「查询设备」准备采集，再选择第 1–9 簇。PLC 通过现有 SSH 会话的独立通道每秒批量上报，电脑按 Excel 定义解码。页面默认每 2 秒刷新，值超过 12 秒未更新时标记过期。开始升级时停止采集。

### 参数配置

参数配置页加载 Excel「配置参数」工作表的全部参数，表格列为段号、地址、参数名、实际参数值、回读参数值和结果；段号相同的行使用相同浅色底纹，不同段交替区分。实际参数值可以直接编辑；结果小图标灰色表示还没有回读值，绿色表示实际值与回读值一致，红色表示不一致。参数表上方提供「进入参数配置」和「退出参数配置」，只有在 BCMU 确认进入参数配置模式后，单段/全部下载和查询按钮才会启用。点击参数行选中后可以执行单段下载或单段查询；顶部还提供全部下载和全部查询。操作时前端生成 JSON 任务，上传到 PLC 后由 canloader/params.py 执行写入/回读，结果回传后更新回读值和一致性图标。真实 PLC 参数协议还需要实机验证，尤其是参数段写入和回读时序。

当前只完成界面，参数下发、JSON 下发 PLC 和回读逻辑待接入；实际值编辑和一致性图标已经预留。

## 使用软件升级

交付时发给客户 `dist/PLC-BMS-Data-Console.zip` 和要升级的 `.hex` 固件。客户在可访问 PLC 的 64 位 Windows 电脑上完整解压 ZIP，保留 `PLC-BMS-Data-Console.exe` 和同目录的 `_internal`，再双击 EXE。网页会弹出连接窗口。输入 PLC IPv4 地址和 `admin` 的 SSH 密码后点击「连接 PLC」。连接成功后点击「查询设备」，确认目标设备在线，在「升级目标」中选择 BCMU（Net 0）或 BMU（Net 1），再选择该类型对应的 `.hex` 文件并点击「开始升级」。任务结束后可以继续使用该连接，也可以在页面顶部点击「断开连接」。

如果 EXE 无法打开，双击解压后的 `Diagnose.cmd`，将自动打开的 `PLC-BMS-Data-Console-Diagnostics-*.txt` 发给技术支持。诊断会尝试检查本机启动、收集对应的 Windows 事件，并记录文件和权限信息。它不会连接 PLC 或更改 Windows 安全设置。程序本身的启动日志位于 `%LOCALAPPDATA%\PLC-BMS-Data-Console\startup.log`。

已有获准使用的 Windows x64 Python 3.12 时，可发放不含 EXE 的 `dist/PLC-BMS-Data-Console-Python.zip`。完整解压后双击 `Start-PLC-Upgrader.cmd`。启动脚本会离线安装包内缺少的 SSH 依赖，随后自动打开网页。此分发包包含可读的应用源文件。

软件升级标签页的「下载升级日志」会弹出 PLC 上最近两次升级的记录。点击对应记录旁的「下载」即可保存原始日志文件。刚完成升级时可点击「刷新」获取最新列表。

「清除日志和状态」确认后会删除当前 PLC 保存的升级日志，并将网页上的进度、设备表和终端输出恢复到初始状态。升级期间无法清除。

查询和升级使用 PLC 上同一条物理 CAN 通道，通过 CAN 报文中的 Net 字段区分 BCMU 和 BMU。软件升级标签页按「发现设备 → 配置 → 升级」三步组织：左侧升级设置中查询设备，下方「已发现设备」表按 Net 分组显示地址、Boot/App 版本和当前阶段；升级目标在左侧「升级目标」中选择。烧录、退出和复位命令使用选定的 Net，复位后的版本回报会更新同一设备。详细终端日志不再占用主页面，改为左侧「终端」抽屉，点击后展开、可随时关闭；窄屏下可从「PLC 工具」中的「打开终端日志」打开。点击「取消升级」会向 PLC 发出中断请求，收到 PLC 的退出结果后，网页才会显示「已取消」。

开始升级时只上传 HEX 固件，并在升级状态区域显示 HEX 上传进度；CAN 运行库和 Python 依赖已由连接后的运行环境检测提前部署，不再随每次升级上传。

交付包针对 AXC F 3152、PLCnext Runtime 26.0.5.107、AXL F IF CAN 1H 和 500 kbps 的测试配置。客户电脑需要能访问目标设备的 SSH 端口，PLC 侧还需要可用的 `admin` 账户。首次连接时记录设备的 SSH 主机密钥，后续连接会检查密钥是否一致。

工具在 `/opt/canloader` 下建立独立任务目录，使用运行环境检测已部署的 CAN 运行文件和 Python 依赖；查询仅发送设备发现报文，升级开始时只上传 HEX。如果 PLC 缺少驱动，运行环境检测会提示先在软件升级页安装驱动、重启 PLC Runtime，然后重新检测。检测到不同的 PCWE 工程会停止，需要工程人员先确认客户 PMS 与升级接口的集成方式。

升级任务由 PLC 的 systemd 用户服务执行。短暂断连时网页会尝试重新读取原任务。升级期间请保持 Windows 工具运行。PLC 上的任务输出在 `/opt/canloader/jobs/<任务目录>/output.log`。历史升级日志仍按 Canloader 的规则保留最近两次。

## 从源码构建

准备与目标设备匹配、已验证的编译后 `PCWE` 运行目录和现有 PLCnext gRPC 依赖目录。gRPC 依赖目录包含生成的 `stubs`、x86_64 Linux Python 3.12 的 `grpcio` wheel 和 `protobuf` wheel。在仓库根目录执行以下命令，将路径换成实际目录。

完成下面的 PLC 运行文件和 `$data` 准备步骤后，本机更新使用 `python -m PyInstaller --noconfirm --onefile --name PLC-BMS-Data-Console --paths python --hidden-import xlrd --hidden-import openpyxl --hidden-import et_xmlfile @data --distpath customer-upgrade --workpath build/customer-web-bundle --specpath build/customer-web-bundle customer-upgrade/launcher.py`。

需要给客户分发时再构建 `dist/PLC-BMS-Data-Console.zip`。便携包含启动程序和运行库，客户无需安装 Python 或 PLCnext Engineer。当前构建未签名，受管电脑可能需要 IT 批准。

```powershell
python -m pip install -r customer-upgrade/requirements.txt pyinstaller==6.22.3
python customer-upgrade/build_release.py --driver build/customer-web-assets/PCWE --grpc-assets build/plc-can-rx/grpc --output build/customer-web-assets/release.tar.gz
$data = @(foreach ($file in @('customer-upgrade/index.html', 'customer-upgrade/device_job.py', 'build/customer-web-assets/release.tar.gz', 'build/customer-web-assets/dependencies.tar.gz', 'build/customer-web-assets/dependencies.json')) {
    '--add-data'
    "$((Resolve-Path $file).Path):."
})
python -m PyInstaller --noconfirm --onedir --name PLC-BMS-Data-Console --paths python --hidden-import xlrd --hidden-import openpyxl --hidden-import et_xmlfile @data --distpath build/customer-web-portable --workpath build/customer-web-bundle --specpath build/customer-web-bundle customer-upgrade/launcher.py
if ($LASTEXITCODE -ne 0) { throw 'Could not build PLC BMS Data Console.' }
Copy-Item -LiteralPath customer-upgrade/Diagnose.cmd -Destination build/customer-web-portable/PLC-BMS-Data-Console
New-Item -ItemType Directory -Path dist -Force | Out-Null
Compress-Archive -Path build/customer-web-portable/PLC-BMS-Data-Console -DestinationPath dist/PLC-BMS-Data-Console.zip -Force
python -m pip download --only-binary=:all: --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 -r customer-upgrade/requirements.txt --dest build/customer-web-portable/python-wheels
python customer-upgrade/build_python_package.py --assets build/customer-web-assets --wheels build/customer-web-portable/python-wheels --output dist/PLC-BMS-Data-Console-Python.zip
```

`index.html` 由同一个 Windows 工具提供。它使用本地 HTTP 服务连接 SSH，单独双击 HTML 文件无法启动升级。
