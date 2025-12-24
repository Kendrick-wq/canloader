/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    ConsoleCanLoader.java
 * @author  马维强
 * @date    April 22, 2025
 * @brief   ConsoleCanLoader 类用于管理 CAN 烧录工具的控制台逻辑
 * @version 1.0.0
 *
 * @note    功能说明：
 *          1. 包括设备管理、文件加载、状态更新和 CAN 通信。
 *
 * @history <版本> <日期>    <作者>   <修改说明>
 *          1.0.0 20250422 马维强    创建初始版本
 ******************************************************************************/
package com.mycompany.canloader;

import java.io.File;
import java.util.ArrayList;
import java.util.List;

/**
 * ConsoleCanLoader 类用于管理 CAN 烧录工具的控制台逻辑，包括设备管理、文件加载、状态更新和 CAN 通信。
 */
public class ConsoleCanLoader {
    // Simulated table data structure
    public List<String[]> deviceTableData; // 设备列表，存储设备信息（网络号、ECU地址等）
    private int progressValue; // 烧录进度百分比
    private String statusMessage; // 当前状态消息
    private String canState; // CAN 设备连接状态（Connected/Disconnected）
    private String sectionNumber; // 当前烧录文件的段数
    private CanTaskThread canTaskThread; // CAN 通信线程
    private int lastPrintedProgress; // 上次打印的进度百分比，用于避免重复打印
    private String mode;

    /**
     * 消息常量类，定义烧录过程中的提示信息。
     */
    public static final class Messages {
        static final String FLASH_FAIL = "Flashing failed. Please check the device connection.";
        static final String FLASH_SUCCESS = "Flashing completed successfully.";
        static final String UNKNOWN_ERROR = "Unknown error occurred. Please contact support.";
    }

    /**
     * 构造函数，初始化 ConsoleCanLoader 实例。
     */
    public ConsoleCanLoader(String mode) {
        this.mode = mode;
        initialize(); // 初始化日志和状态
        canTaskThread = new CanTaskThread(this); // 创建 CAN 通信线程
        canTaskThread.start(); // 启动 CAN 线程
        ParamRow defaultParam = new ParamRow(); // 创建默认参数
        OUtils.setCurrentParam(defaultParam); // 设置默认参数
        deviceTableData = new ArrayList<>(); // 初始化设备列表
        progressValue = 0; // 初始化进度为 0
        statusMessage = "Initialization complete"; // 设置初始状态消息
        canState = "Disconnected"; // 设置初始 CAN 状态为未连接
        sectionNumber = "0"; // 初始化段数为 0
        lastPrintedProgress = -1; // 初始化上次打印进度为 -1
    }

    /**
     * 初始化方法，设置日志标题并记录工具版本信息。
     */
    private void initialize() {
        if("net".equalsIgnoreCase(this.mode))
        {
            Log.getInstance().info("SHOW_NET_TITLE:TCP Flashing Tool Version V1.0"); // 记录工具标题和版本
        }
        else if("can".equalsIgnoreCase(this.mode))
        {
            Log.getInstance().info("SHOW_TITLE:CAN Flashing Tool Version V1.2"); // 记录工具标题和版本
        }
        else
        {
            Log.getInstance().info("unknow mode");
        }
        Log.getInstance().info("SHOW_TITLE:CAN Flashing Tool Version V1.3"); // 记录工具标题和版本
    }

    /**
     * 加载并解析烧录文件。
     * 如果文件不存在或格式错误，记录错误并更新状态。
     */
    public void openCanLoaderFile() {
        String path = "/ssd/ota/OTA_File/otafile/S3G_BCMU_Release.hex"; // 烧录文件路径
        File file = new File(path); // 创建文件对象

        if (!file.exists()) { // 检查文件是否存在
            String errMsg = "File does not exist: " + path;
            sectionNumber = "0"; // 重置段数
            statusMessage = errMsg; // 更新状态消息
            Log.getInstance().error(errMsg); // 记录错误日志
            printStatus(); // 打印状态
            return;
        }

        int bufferSize = 1024; // 设置缓冲区大小
        Cost.FLASH_DATA_BUF_SIZE = bufferSize; // 更新全局缓冲区大小
        Cost.FLASH_DATA_BUF_LENGTH = bufferSize; // 更新全局缓冲区长度

        UserExplainFile parser = new UserExplainFile(bufferSize); // 创建文件解析器
        if (parser.ReadFile(path) == 0) { // 解析文件
            int sectionNum = UserExplainFile.Flash_SectionNum; // 获取段数
            sectionNumber = Integer.toString(sectionNum); // 更新段数
            statusMessage = "File parsed successfully: " + path; // 更新状态消息
            Log.getInstance().info(statusMessage); // 记录成功日志
        } else {
            String errMsg = "File parsing failed. Please check the file format: " + path;
            sectionNumber = "0"; // 重置段数
            statusMessage = "File parsing failed: " + path; // 更新状态消息
            Log.getInstance().error(errMsg); // 记录错误日志
        }
        printStatus(); // 打印状态
    }

    /**
     * 更新烧录进度和状态信息。
     * 仅当进度发生变化时打印状态，避免重复日志。
     * @param section 当前烧录的段号
     * @param retries 当前段的重试次数
     * @param time 烧录耗时（秒）
     * @param progress 烧录进度百分比
     */
    public void updateLoadingState(int section, int retries, int time, int progress) {
        progressValue = progress; // 更新进度
        if (progressValue != lastPrintedProgress) { // 检查进度是否变化
            lastPrintedProgress = progressValue; // 更新上次打印进度
            statusMessage = String.format("SHOW_STATUS:load progress: %d | Retries: %d | Time: %d s",
                    progressValue, retries, time); // 格式化状态消息
            printStatus(); // 打印状态
        }
    }

    /**
     * 显示消息提示，根据消息类型记录日志。
     * @param messageKey 消息键，用于选择预定义消息
     * @param type 消息类型（SUCCESS 或 ERROR）
     */
    public static void showMessage(String messageKey, MessageType type) {
        String message;
        switch (messageKey) { // 根据键选择消息
            case "device[6]y7":
                message = Messages.FLASH_FAIL;
                break;
            case "device[6]y8":
                message = Messages.FLASH_SUCCESS;
                break;
            case "device[6]y11":
                message = Messages.UNKNOWN_ERROR;
                break;
            default:
                message = Messages.UNKNOWN_ERROR;
        }
        if (type == MessageType.SUCCESS) { // 根据类型记录日志
            if (Log.getInstance() != null) Log.getInstance().info("SUCCESS: " + message);
        } else {
            if (Log.getInstance() != null) Log.getInstance().error("ERROR: " + message);
        }
    }

    /**
     * 重置设备列表和进度状态。
     */
    private void resetDeviceTable() {
        deviceTableData.clear(); // 清空设备列表
        progressValue = 0; // 重置进度
        statusMessage = "System reset"; // 更新状态消息
        printDeviceTable(); // 打印设备列表
        printStatus(); // 打印状态
    }

    /**
     * 进入转发模式，发送进入转发模式的 CAN 命令。
     * @param net 网络号
     * @param ecu ECU 地址
     */
    public void handleEnterForward(int net, int ecu) {
        if (net < 0 || ecu < 0) { // 验证地址无应用程序转发状态
            Log.getInstance().error("ERROR: Invalid network or ECU number");
            return;
        }

        try {
            UserCanMsgApi.Can_IntoTranSmitCmd(net, ecu); // 发送进入转发模式命令
            Log.getInstance().info("Entered forward mode: net=" + net + ", ECU=" + ecu); // 记录日志
        } catch (Exception ex) {
            Log.getInstance().error("ERROR: Invalid format - " + ex.getMessage()); // 记录错误
        }
    }

    /**
     * 退出转发模式，发送退出转发模式的 CAN 命令。
     */
    public void handleExitForward() {
        if (!CanTaskThread.IsWorking()) { // 检查 CAN 设备是否开启
            Log.getInstance().error("ERROR: CAN device not open. Please open CAN device first.");
            return;
        }

        if (UserLoadFlash.PCWorkState == 1) { // 检查是否正在烧录
            Log.getInstance().error("ERROR: Flashing in progress, cannot exit forward mode!");
            return;
        }

        removeAllDevice(); // 清空设备列表
        UserCanMsgApi.Can_OutOfTranSmitCmd(0xff, 0xff); // 发送退出转发模式命令
        Log.getInstance().info("Exited forward mode"); // 记录日志
    }

    /**
     * 进入烧录模式，验证设备状态并发送进入烧录模式的 CAN 命令。
     * @param net 网络号
     * @param ecu ECU 地址
     */
    public void handleEnterLoadMode(int net, int ecu) {
        if (net < 0 || ecu < 0) { // 验证网络号和 ECU 地址
            Log.getInstance().error("ERROR: Invalid network or ECU number");
            return;
        }

        UserLoadFlash.UpdataLoadNet(net, ecu); // 更新烧录网络号和 ECU 地址
        boolean isExist = false;

        for (String[] device : deviceTableData) { // 检查设备是否存在
            int curNet = Integer.parseInt(device[1]);
            int curEcu = Integer.parseInt(device[2]);
            if ((net == curNet && ecu == curEcu) || (net == curNet && ecu == 255)) {
                isExist = true;
                break;
            }
        }

        if (!isExist) { // 如果设备不存在，记录错误
            Log.getInstance().error("ERROR: Device not found. Please connect or refresh device list.");
            return;
        }

        if (!CanTaskThread.IsWorking()) { // 检查 CAN 设备是否开启
            Log.getInstance().error("ERROR: CAN device not open. Please open CAN device first.");
            return;
        }

        if (UserMsgRecord.IsAllInTrasmitModel(1, net, ecu) == -1) { // 检查设备是否在转发模式
            Log.getInstance().error("ERROR: Some devices are not in forward mode");
            return;
        }

        if (UserExplainFile.IsHasFile() == -1) { // 检查是否已加载烧录文件
            openCanLoaderFile(); // 自动加载文件
        }

        int sectionNum = UserExplainFile.Flash_SectionNum; // 获取文件段数
        if (UserExplainFile.IsHasFile() == -1 || sectionNum <= 0) { // 验证文件有效性
            Log.getInstance().error("ERROR: No flashing data found. Please load a valid file.");
            return;
        }

        UserCanMsgApi.Can_IntoUpdataCmd(net, ecu, sectionNum); // 发送进入烧录模式命令
        Log.getInstance().info("Entered flashing mode: net=" + net + ", ECU=" + ecu); // 记录日志
    }

    /**
     * 退出烧录模式，发送退出烧录模式的 CAN 命令。
     */
    public void handleExitLoad() {
        int net = UserLoadFlash.LoadNet; // 获取当前网络号
        int ecu = UserLoadFlash.LoadEcu; // 获取当前 ECU 地址

        if (!CanTaskThread.IsWorking()) { // 检查 CAN 设备是否开启
            Log.getInstance().error("ERROR: CAN device not open. Please open CAN device first.");
            return;
        }

        UserLoadFlash.PCWorkState = 0; // 重置烧录状态
        UserCanMsgApi.Can_OutOfUpdataCmd(net, ecu); // 发送退出烧录模式命令
        Log.getInstance().info("Exited flashing mode"); // 记录日志
    }

    /**
     * 启动烧录任务，验证状态并创建烧录线程。
     */
    public void handleStartLoad() {
        int net = UserLoadFlash.LoadNet; // 获取当前网络号
        int ecu = UserLoadFlash.LoadEcu; // 获取当前 ECU 地址

        if (!CanTaskThread.IsWorking()) { // 检查 CAN 设备是否开启
            Log.getInstance().error("ERROR: CAN device not open. Please open CAN device first.");
            return;
        }

        if (UserExplainFile.IsHasFile() == -1) { // 检查是否已加载烧录文件
            openCanLoaderFile(); // 自动加载文件
        }

        if (UserExplainFile.IsHasFile() == -1 || UserExplainFile.Flash_SectionNum <= 0) { // 验证文件有效性
            Log.getInstance().error("ERROR: No flashing data found. Please load a valid file.");
            return;
        }

        if (UserMsgRecord.IsCanLoadReadyState(net, ecu) != 0) { // 检查设备是否准备就绪
            Log.getInstance().error("ERROR: Target device is not ready to flash");
            return;
        }

        if (UserLoadFlash.PCWorkState == 0) { // 检查是否已在烧录
            UserLoadFlash.PCWorkState = 1; // 设置烧录状态
            new UserUpdataFlashTask(net, ecu, this).start(); // 启动烧录线程
            Log.getInstance().info("Started flashing: net=" + net + ", ECU=" + ecu); // 记录日志
        } else {
            Log.getInstance().error("ERROR: Flashing already in progress..."); // 记录错误
        }
    }

    /**
     * 设置 CAN 设备连接状态并更新状态信息。
     * @param state 状态值（>0 表示连接，<=0 表示断开）
     */
    public void setCanDeviceState(int state) {
        canState = state > 0 ? "Connected" : "Disconnected"; // 更新 CAN 状态
        printStatus(); // 打印状态
    }

    /**
     * 重置系统，清空设备列表和状态。
     */
    public void resetSystem() {
        resetDeviceTable(); // 重置设备列表
        progressValue = 0; // 重置进度
        statusMessage = "System reset"; // 更新状态消息
        printStatus(); // 打印状态
    }

    /**
     * 清空所有设备信息并发送设备扫描命令。
     */
    public void removeAllDevice() {
        UserMsgRecord.RemoveAll(); // 清空消息记录
        deviceTableData.clear(); // 清空设备列表
        UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff); // 发送设备扫描命令
        printDeviceTable(); // 打印设备列表
    }

    /**
     * 尝试打开 CAN 设备并启动通信。
     * @return 是否成功打开 CAN
     */
    public boolean tryOpenCan() {
        if (CanTaskThread.IsWorking()) { // 检查 CAN 是否已开启
            Log.getInstance().info("CAN already opened");
            UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff); // 发送设备扫描命令
            return true;
        }

        if (canTaskThread == null) { // 检查 CAN 线程是否为空
            canTaskThread = new CanTaskThread(this); // 创建新线程
            canTaskThread.start(); // 启动线程
        }

        int result = CanTaskThread.StartCan(this); // 尝试开启 CAN
        if (-1 != result) { // 检查开启结果
            setCanDeviceState(1); // 设置连接状态
            Log.getInstance().info("CAN opened successfully"); // 记录日志
            UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff); // 发送设备扫描命令
            return true;
        } else {
            setCanDeviceState(0); // 设置断开状态
            Log.getInstance().error("Failed to open CAN"); // 记录错误
            return false;
        }
    }

    /**
     * 更新设备列表，添加或更新设备信息。
     * @param net 网络号
     * @param ecu ECU 地址
     * @param bootVersion 启动版本号
     * @param programVersion 程序版本号
     * @param runModel 运行模式（0:转发, 1:烧录, 2:应用）
     * @param runState 运行状态（0-10，详见代码）
     * @param ecutype ECU 类型（0-2，详见代码）
     * @param cannum CAN 通道号
     */
    public void updateDeviceTable(int net, int ecu, int bootVersion, int programVersion, int runModel,
                                 int runState, int ecutype, int cannum) {
        if ((net == 255) || (0 != net)) { // 忽略无效网络号
            return;
        }

        String[] device = new String[9]; // 创建设备信息数组
        device[0] = Integer.toString(deviceTableData.size() + 1); // 设备编号
        device[1] = Integer.toString(net); // 网络号
        device[2] = Integer.toString(ecu); // ECU 地址
        device[3] = "v" + ((bootVersion >> 8) & 0xff) + "." + (bootVersion & 0xff); // 启动版本
        device[4] = "v" + ((programVersion >> 8) & 0xff) + "." + (programVersion & 0xff); // 程序版本

        // 设置运行模式
        switch (runModel) {
            case 0:
                device[5] = "Forward"; // 转发模式
                break;
            case 1:
                device[5] = "Flashing"; // 烧录模式
                break;
            case 2:
                device[5] = "Application"; // 应用程序运行模式
                break;
            default:
                device[5] = "Unknown"; // 未知模式
                break;
        }

        // 设置运行状态
        switch (runState) {
            case 0:
                device[6] = "NoAppFw"; // 无应用程序转发状态
                break;
            case 1:
                device[6] = "AppFw"; // 应用程序转发状态
                break;
            case 2:
                device[6] = "Ready4Flash"; // 烧录准备
                break;
            case 3:
                device[6] = "FlashPrepFail"; // 烧录准备失败
                break;
            case 4:
                device[6] = "FlashReady"; // 烧录就绪
                break;
            case 5:
                device[6] = "Flashing"; // 正在传输
                break;
            case 6:
                device[6] = "FlashFail"; // 传输失败
                break;
            case 7:
                device[6] = "FlashDone"; // 传输成功
                break;
            case 8:
                device[6] = "FlashError"; // 烧录失败
                break;
            case 9:
            case 10:
                device[6] = "FlashOK"; // 烧录成功
                break;
            default:
                device[6] = "AppRunning"; // 应用程序运行状态
                break;
        }

        // 设置 ECU 类型
        switch (ecutype) {
            case 0:
                device[7] = "MC9S08DZ60";
                break;
            case 1:
                device[7] = "MC9S12XEQ512";
                break;
            case 2:
                device[7] = "TM4C129ENDPT";
                break;
            default:
                device[7] = "unknow";
                break;
        }

        device[8] = cannum == 0xFF ? "unknow" : "CAN" + cannum; // 设置 CAN 通道

        for (int i = 0; i < deviceTableData.size(); i++) { // 检查是否已存在相同设备
            String[] existing = deviceTableData.get(i);
            if (Integer.parseInt(existing[1]) == net && Integer.parseInt(existing[2]) == ecu) {
                deviceTableData.set(i, device); // 更新现有设备信息
                return;
            }
        }

        deviceTableData.add(device); // 添加新设备
        printDeviceTable(); // 打印设备列表
    }
    
    /**
     * 更新设备列表，添加或更新设备信息。
     * @param ip ip地址
     * @param port 端口号
     * @param bootVersion 启动版本号
     * @param programVersion 程序版本号
     * @param runModel 运行模式（0:转发, 1:烧录, 2:应用）
     * @param runState 运行状态（0-10，详见代码）
     * @param ecutype 芯片类型
     */
    public void updateNetLoadDeviceTable(String ip, int port, int bootVersion, int programVersion, int runModel,
                                 int runState, int ecutype) {

        String[] device = new String[9]; // 创建设备信息数组
        device[0] = Integer.toString(deviceTableData.size() + 1); // 设备编号
        device[1] = ip; // ip地址
        device[2] = Integer.toString(port); // 端口号
        device[3] = "v" + ((bootVersion >> 8) & 0xff) + "." + (bootVersion & 0xff); // 启动版本
        device[4] = "v" + ((programVersion >> 8) & 0xff) + "." + (programVersion & 0xff); // 程序版本

        // 设置运行模式
        switch (runModel) {
            case 0:
                device[5] = "Forward"; // 转发模式
                break;
            case 1:
                device[5] = "Flashing"; // 烧录模式
                break;
            case 2:
                device[5] = "Application"; // 应用程序运行模式
                break;
            default:
                device[5] = "Unknown"; // 未知模式
                break;
        }

        // 设置运行状态
        switch (runState) {
            case 0:
                device[6] = "NoAppFw"; // 无应用程序转发状态
                break;
            case 1:
                device[6] = "AppFw"; // 应用程序转发状态
                break;
            case 2:
                device[6] = "Ready4Flash"; // 烧录准备
                break;
            case 3:
                device[6] = "FlashPrepFail"; // 烧录准备失败
                break;
            case 4:
                device[6] = "FlashReady"; // 烧录就绪
                break;
            case 5:
                device[6] = "Flashing"; // 正在传输
                break;
            case 6:
                device[6] = "FlashFail"; // 传输失败
                break;
            case 7:
                device[6] = "FlashDone"; // 传输成功
                break;
            case 8:
                device[6] = "FlashError"; // 烧录失败
                break;
            case 9:
            case 10:
                device[6] = "FlashOK"; // 烧录成功
                break;
            default:
                device[6] = "AppRunning"; // 应用程序运行状态
                break;
        }

        // 设置 ECU 类型
        switch (ecutype) {
            case 0:
                device[7] = "MC9S08DZ60";
                break;
            case 1:
                device[7] = "MC9S12XEQ512";
                break;
            case 2:
                device[7] = "TM4C129ENDPT";
                break;
            case 3:
                device[7] = "N32G457QE";
                break;
            default:
                device[7] = "unknow";
                break;
        }

        for (int i = 0; i < deviceTableData.size(); i++) { // 检查是否已存在相同设备
            String[] existing = deviceTableData.get(i);
            if (existing[1].equals(ip) && Integer.parseInt(existing[2]) == port) {
                deviceTableData.set(i, device); // 更新现有设备信息
                return;
            }
        }

        deviceTableData.add(device); // 添加新设备
        printNetLoadDeviceTable(); // 打印设备列表
    }

    /**
     * 打印设备列表到日志。
     */
   private void printDeviceTable() {
      if (deviceTableData.isEmpty()) {
        return;
    }
        Log.getInstance().info("SHOW_TABLE_START"); // 开始标记

        for (String[] device : deviceTableData) { // 遍历设备列表
            String msg = String.format(
                    "SHOW_TABLE: net:%-8s dev:%-8s boot:%-12s app:%-12s mode:%-15s status:%-20s",
                    device[1], device[2], device[3], device[4], device[5], device[6]); // 格式化设备信息
            Log.getInstance().info(msg); // 记录日志
        }

        Log.getInstance().info("SHOW_TABLE_END"); // 结束标记
    }
   
    /**
     * 打印设备列表到日志。
     */
    private void printNetLoadDeviceTable() {
       if (deviceTableData.isEmpty()) {
         return;
        }
       
        Log.getInstance().info("SHOW_NET_TABLE_START"); // 开始标记

        for (String[] device : deviceTableData) { // 遍历设备列表
            String msg = String.format(
                    "SHOW_NET_TABLE: ip:%-8s port:%-8s boot:%-12s app:%-12s mode:%-15s status:%-20s",
                    device[1], device[2], device[3], device[4], device[5], device[6]); // 格式化设备信息
            Log.getInstance().info(msg); // 记录日志
        }

        Log.getInstance().info("SHOW_NET_TABLE_END"); // 结束标记
     }


    /**
     * 打印当前状态到日志。
     */
    private void printStatus() {
        Log.getInstance().info(statusMessage); // 记录状态消息
    }

    /**
     * 获取 CAN 通信线程。
     * @return 当前的 CanTaskThread 实例
     */
    public CanTaskThread getCanTaskThread() {
        return canTaskThread;
    }
}