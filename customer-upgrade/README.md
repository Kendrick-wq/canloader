# PLC 升级 BCMU / BMU

本机使用时双击 `customer-upgrade/PLC升级BCMU.exe`，网页会自动打开。后续本机更新覆盖同一路径的 EXE。

交付时发给客户 `dist/PLC-BCMU-Upgrader.zip` 和要升级的 `.hex` 固件。客户在可访问 PLC 的 64 位 Windows 电脑上完整解压 ZIP，保留 `PLC-BCMU-Upgrader.exe` 和同目录的 `_internal`，再双击 EXE。网页会弹出连接窗口。输入 PLC IPv4 地址和 `admin` 的 SSH 密码后点击「Connect to PLC」。连接成功后点击「Query devices」，确认目标设备在线，在「Upgrade target」中选择 BCMU（Net 0）或 BMU（Net 1），再选择该类型对应的 `.hex` 文件并点击「Start upgrade」。任务结束后可以继续使用该连接，也可以在页面顶部点击「Disconnect」。

如果 EXE 无法打开，双击解压后的 `Diagnose.cmd`，将自动打开的 `PLC-BCMU-Upgrader-Diagnostics-*.txt` 发给技术支持。诊断会尝试检查本机启动、收集对应的 Windows 事件，并记录文件和权限信息。它不会连接 PLC 或更改 Windows 安全设置。程序本身的启动日志位于 `%LOCALAPPDATA%\PLC-CAN-Upgrader\startup.log`。

已有获准使用的 Windows x64 Python 3.12 时，可发放不含 EXE 的 `dist/PLC-BCMU-Upgrader-Python.zip`。完整解压后双击 `Start-PLC-Upgrader.cmd`。启动脚本会离线安装包内缺少的 SSH 依赖，随后自动打开网页。此分发包包含可读的应用源文件。

升级页的「Download upgrade logs」会弹出 PLC 上最近两次升级的记录。点击对应记录旁的「Download」即可保存原始日志文件。刚完成升级时可点击「Refresh」获取最新列表。

「Clear logs and status」确认后会删除当前 PLC 保存的升级日志，并将网页上的进度、设备列表和终端输出恢复到初始状态。升级期间无法清除。

查询和升级使用 PLC 上同一条物理 CAN 通道，通过 CAN 报文中的 Net 字段区分 BCMU 和 BMU。页面按「Discover → Configure → Upgrade」三步组织：设备列表按 Net 分组，用紧凑表格显示地址、Boot/App 版本和当前阶段，一屏可查看更多设备；选中的升级 Net 会高亮并标记为 Target。烧录、退出和复位命令使用选定的 Net，复位后的版本回报会更新同一设备。详细终端日志不再占用主页面，改为左侧「TERMINAL」抽屉，点击后展开、可随时关闭；窄屏下可从「PLC tools」中的「Open terminal log」打开。点击「Cancel upgrade」会向 PLC 发出中断请求，收到 PLC 的退出结果后，网页才会显示「Cancelled」。

下发区域显示驱动和脚本、Python 依赖、HEX 固件的上传进度和传输大小。依赖包和固件采用压缩传输。工具会先按文件 SHA-256 校验 PLC 已有依赖，整套匹配时直接复用。

交付包针对 AXC F 3152、PLCnext Runtime 26.0.5.107、AXL F IF CAN 1H 和 500 kbps 的测试配置。客户电脑需要能访问目标设备的 SSH 端口，PLC 侧还需要可用的 `admin` 账户。首次连接时记录设备的 SSH 主机密钥，后续连接会检查密钥是否一致。

工具在 `/opt/canloader` 下建立独立任务目录，准备 CAN 运行文件、Canloader 和依赖。查询仅发送设备发现报文，并在升级开始时才上传 HEX。如果 PLC 缺少驱动，点击「Install CAN driver and query」并确认后会安装驱动、重启 PLC Runtime，然后查询。检测到不同的 PCWE 工程会停止，需要工程人员先确认客户 PMS 与升级接口的集成方式。

升级任务由 PLC 的 systemd 用户服务执行。短暂断连时网页会尝试重新读取原任务。升级期间请保持 Windows 工具运行。PLC 上的任务输出在 `/opt/canloader/jobs/<任务目录>/output.log`。历史升级日志仍按 Canloader 的规则保留最近两次。

## 从源码构建

准备与目标设备匹配、已验证的编译后 `PCWE` 运行目录和现有 PLCnext gRPC 依赖目录。gRPC 依赖目录包含生成的 `stubs`、x86_64 Linux Python 3.12 的 `grpcio` wheel 和 `protobuf` wheel。在仓库根目录执行以下命令，将路径换成实际目录。

完成下面的 PLC 运行文件和 `$data` 准备步骤后，本机更新使用 `python -m PyInstaller --noconfirm --onefile --name PLC升级BCMU --paths python @data --distpath customer-upgrade --workpath build/customer-web-bundle --specpath build/customer-web-bundle customer-upgrade/launcher.py`。

需要给客户分发时再构建 `dist/PLC-BCMU-Upgrader.zip`。便携包含启动程序和运行库，客户无需安装 Python 或 PLCnext Engineer。当前构建未签名，受管电脑可能需要 IT 批准。

```powershell
python -m pip install paramiko==5.1.0 pyinstaller==6.22.3
python customer-upgrade/build_release.py --driver build/customer-web-assets/PCWE --grpc-assets build/plc-can-rx/grpc --output build/customer-web-assets/release.tar.gz
$data = @(foreach ($file in @('customer-upgrade/index.html', 'customer-upgrade/device_job.py', 'build/customer-web-assets/release.tar.gz', 'build/customer-web-assets/dependencies.tar.gz', 'build/customer-web-assets/dependencies.json')) {
    '--add-data'
    "$((Resolve-Path $file).Path):."
})
python -m PyInstaller --noconfirm --onedir --name PLC-BCMU-Upgrader --paths python @data --distpath build/customer-web-portable --workpath build/customer-web-bundle --specpath build/customer-web-bundle customer-upgrade/launcher.py
if ($LASTEXITCODE -ne 0) { throw 'Could not build PLC BCMU Upgrader.' }
Copy-Item -LiteralPath customer-upgrade/Diagnose.cmd -Destination build/customer-web-portable/PLC-BCMU-Upgrader
New-Item -ItemType Directory -Path dist -Force | Out-Null
Compress-Archive -Path build/customer-web-portable/PLC-BCMU-Upgrader -DestinationPath dist/PLC-BCMU-Upgrader.zip -Force
python -m pip download --only-binary=:all: --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 -r customer-upgrade/requirements.txt --dest build/customer-web-portable/python-wheels
python customer-upgrade/build_python_package.py --assets build/customer-web-assets --wheels build/customer-web-portable/python-wheels --output dist/PLC-BCMU-Upgrader-Python.zip
```

`index.html` 由同一个 Windows 工具提供。它使用本地 HTTP 服务连接 SSH，单独双击 HTML 文件无法启动升级。
