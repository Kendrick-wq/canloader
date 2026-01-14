/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    CanTaskThread.java
 * @author  马维强
 * @date    April 22, 2025
 * @brief   实现一键升级功能
 * @version 1.0.0
 *
 * @note    功能说明：
 *          1.通过控制台与 ConsoleCanLoader 交互。提供自动化的设备检测、文件加载和烧录流程。
 *
 * @history <版本> <日期>    <作者>   <修改说明>
 *          1.0.0 20250422 马维强    创建初始版本
 ******************************************************************************/
package com.mycompany.canloader;

/**
 * OneClickUpgrade 类实现一键升级功能，通过控制台与 ConsoleCanLoader 交互。
 * 提供自动化的设备检测、文件加载和烧录流程。
 */
public class OneClickUpgrade implements Runnable {
    private final ConsoleCanLoader consoleLoader; // 控制台加载器实例，用于与控制台交互
    private int step = -1; // 当前步骤索引，-1 表示初始状态
    private int timeoutCount = 0; // 超时重试计数器
    private boolean hasTryExitLoadMode = false; // 是否已尝试退出烧录模式，防止重复退出

    /**
     * 构造函数，初始化一键升级任务。
     * @param consoleLoader 控制台加载器实例，用于访问设备列表和状态
     */
    public OneClickUpgrade(ConsoleCanLoader consoleLoader) {
        this.consoleLoader = consoleLoader; // 保存控制台加载器引用
    }

    /**
     * 线程的主逻辑，执行一键升级流程。
     * 通过状态机（step）控制升级的各个阶段，包括 CAN 打开、设备检测、模式切换和烧录。
     */
    @Override
    public void run() {
        try {
            while (step < 5) { // 循环直到完成（step=5）或失败
                switch (step) {
                    case -1: // 打开 CAN 设备
                        // 尝试打开 CAN 设备并初始化通信
                        boolean openSuccess = consoleLoader.tryOpenCan();
                        if (openSuccess) {
                            // =================== [新增] Step 0 前置: 通知总线停发 ===================
                            Log.getInstance().info("Step 0 Pre: 通知总线上的其他设备停止发送报文");
                            sendBcmuStateControl((byte) 0x01); // 0x01 = Stop
                            // ======================================================================
                            
                            step = 0; // 进入下一步
                        } else {
                            showMessage("Failed to open CAN. Please check device connection.");
                            step = 5; // 失败，退出流程
                        }
                        Thread.sleep(1000); // 等待 1 秒，确保 CAN 初始化完成
                        break;

                    case 0: // 检查设备状态并进入转发模式
                        // 检查是否存在设备
                        if (UserMsgRecord.IsExistDevice() == -1) {
                            showMessage("No device detected.");
                            step = 5; // 无设备，退出
                            break;
                        }
                        // 检查 CAN 通道是否开启
                        if (!CanTaskThread.IsWorking()) {
                            showMessage("Please open the CAN channel first.");
                            step = 5; // CAN 未开启，退出
                            break;
                        }
                        // 检查是否已在转发或烧录状态
                        if (UserLoadFlash.PCWorkState == 1) {
                            showMessage("Currently in forwarding mode. Please exit forwarding.");
                            step = 5; // 正在转发，退出
                            break;
                        }

                        // 检查设备列表是否为空
                        if (!consoleLoader.deviceTableData.isEmpty()) {
                            String[] device = consoleLoader.deviceTableData.get(0); // 获取第一个设备
                            int net = Integer.parseInt(device[1].trim()); // 网络号
                            int ecu = Integer.parseInt(device[2].trim()); // ECU 地址
                            // 验证网络号和 ECU 地址是否合法
                            if (net < 0 || net > 0xff || ecu < 0 || ecu > 0xff) {
                                showMessage("Invalid network number or ECU address.");
                                step = 5; // 地址非法，退出
                                break;
                            }

                            UserLoadFlash.LoadNet = net; // 设置全局网络号
                            UserLoadFlash.LoadEcu = ecu; // 设置全局 ECU 地址

                            // 发送进入转发模式的 CAN 命令
                            UserCanMsgApi.Can_IntoTranSmitCmd(0, 255);
                            Log.getInstance().info("Step 0: Entered transmit");
                            step = 1; // 进入下一步
                        } else {
                            showMessage("Device list is empty.");
                            step = 5; // 设备列表为空，退出
                        }
                        Thread.sleep(1000); // 等待 1 秒，确保设备响应
                        break;

                    case 1: // 清空设备列表
                        // 检查是否正在烧录
                        if (UserLoadFlash.PCWorkState == 1) {
                            showMessage("Flashing not completed. Cannot clear device list.");
                            step = 5; // 正在烧录，退出
                            break;
                        }
                        UserMsgRecord.RemoveAll(); // 清空消息记录
                        Log.getInstance().info("Step 1: Cleared device list");
                        step = 2; // 进入下一步
                        Thread.sleep(2000); // 等待 2 秒，确保清空完成
                        break;

                    case 2: // 扫描设备并更新配置
                        // 检查设备列表是否为空
                        if (consoleLoader.deviceTableData.isEmpty()) {
                            showMessage("No device detected.");
                            step = 5; // 无设备，退出
                            break;
                        }
                        String[] device = consoleLoader.deviceTableData.get(0); // 获取第一个设备
                        int net = Integer.parseInt(device[1].trim()); // 网络号
                        int ecu = 255; // 默认 ECU 地址为广播地址

                        // 验证地址是否合法
                        if (net < 0 || net > 0xff || ecu < 0 || ecu > 0xff) {
                            showMessage("Invalid device address.");
                            step = 5; // 地址非法，退出
                            break;
                        }

                        consoleLoader.removeAllDevice(); // 清空设备列表
                        UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff); // 发送设备扫描命令
                        UserLoadFlash.UpdataLoadNet(net, ecu); // 更新烧录网络号和 ECU 地址
                        step = 3; // 进入下一步
                        Thread.sleep(2000); // 等待 2 秒，确保设备扫描完成
                        break;

                    case 3: // 验证设备状态并加载文件
                        // 检查设备列表是否为空
                        if (consoleLoader.deviceTableData.isEmpty()) {
                            showMessage("No device detected.");
                            step = 5; // 无设备，退出
                            break;
                        }

                        net = UserLoadFlash.LoadNet; // 获取当前网络号
                        ecu = UserLoadFlash.LoadEcu; // 获取当前 ECU 地址
                        boolean found = false;

                        // 验证设备是否存在
                        for (String[] dev : consoleLoader.deviceTableData) {
                            int curNet = Integer.parseInt(dev[1].trim());
                            int curEcu = Integer.parseInt(dev[2].trim());
                            if ((net == curNet && ecu == curEcu) || (net == curNet && ecu == 255)) {
                                found = true;
                                break;
                            }
                        }

                        if (!found) {
                            showMessage("Device not found.");
                            step = 5; // 设备不存在，退出
                            break;
                        }

                        // 检查 CAN 通道是否开启
                        if (!CanTaskThread.IsWorking()) {
                            showMessage("CAN is not open.");
                            step = 5; // CAN 未开启，退出
                            break;
                        }

                        // 检查设备是否在烧录模式，若是则尝试退出
                        String state_status = consoleLoader.deviceTableData.get(0)[6];
                        if (UserMsgRecord.IsAllInCanLoading() != -1 && !hasTryExitLoadMode && !state_status.equals("Ready4Flash")) {
                            showMessage("Device is in flashing mode. Attempting to exit flashing mode.");
                            UserCanMsgApi.Can_OutOfUpdataCmd(0xff, 0xff); // 发送退出烧录模式命令
                            Thread.sleep(1000); // 等待 1 秒
                            consoleLoader.removeAllDevice(); // 清空设备列表
                            UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff); // 重新扫描设备
                            Thread.sleep(1000); // 等待 1 秒
                            hasTryExitLoadMode = true; // 标记已尝试退出烧录模式
                            Log.getInstance().info("Step 3: Attempted to exit flashing mode");
                            break; // 重新执行本步骤
                        }

                        // 检查设备是否在转发模式
                        String status = consoleLoader.deviceTableData.get(0)[5];
                        if (UserMsgRecord.IsAllInTrasmitModel(2, 0, 255) == -1 && !status.equals("Flashing")) {
                            if (timeoutCount++ <= 3) {
                                Log.getInstance().warn("Step 3: Device not in flashing mode, retrying (" + timeoutCount + "/3)");
                                step = 0; // 重试
                            } else {
                                Log.getInstance().error("STAT:Error:Device failed to enter flashing mode.");
                                
                                // =================== [新增] 异常退出前恢复总线 ===================
                                sendBcmuStateControl((byte) 0x02);
                                // ===============================================================
                                
                                System.exit(3);
                            }
                            break;
                        }

                        // 检查是否已加载烧录文件
                        if (UserExplainFile.IsHasFile() == -1) {
                            consoleLoader.openCanLoaderFile(); // 自动加载文件
                        }

                        // 验证文件有效性
                        int sectionNum = UserExplainFile.Flash_SectionNum;
                        if (UserExplainFile.IsHasFile() == -1 || sectionNum <= 0) {
                            showMessage("Invalid upgrade file.");
                            step = 5; // 文件无效，退出
                            break;
                        }

                        // 发送进入烧录模式的 CAN 命令
                        UserCanMsgApi.Can_IntoUpdataCmd(net, ecu, sectionNum);
                        Log.getInstance().info("Step 3: Entered flashing mode, net=" + net + ", ecu=" + ecu);
                        step = 4; // 进入下一步
                        Thread.sleep(3000); // 等待 3 秒，确保设备进入烧录模式
                        break;

                    case 4: // 启动烧录任务
                        net = UserLoadFlash.LoadNet; // 获取当前网络号
                        ecu = UserLoadFlash.LoadEcu; // 获取当前 ECU 地址

                        // 检查 CAN 通道是否开启
                        if (!CanTaskThread.IsWorking()) {
                            showMessage("CAN is not open.");
                            step = 5; // CAN 未开启，退出
                            break;
                        }

                        // 验证文件有效性
                        if (UserExplainFile.IsHasFile() == -1 || UserExplainFile.Flash_SectionNum <= 0) {
                            showMessage("Upgrade file not loaded or invalid.");
                            step = 5; // 文件无效，退出
                            break;
                        }

                        // 检查设备是否准备就绪
                        if (UserMsgRecord.IsCanLoadReadyState(net, ecu) != 0) {
                            if (timeoutCount++ <= 3) {
                                Log.getInstance().warn("Step 4: Device not ready, retrying (" + timeoutCount + "/3)");
                                step = 0; // 重试
                            } else {
                                showMessage("Device is not ready.");
                                step = 5; // 重试超限，退出
                            }
                            break;
                        }

                        // 检查是否已在烧录
                        if (UserLoadFlash.PCWorkState == 0) {
                            UserLoadFlash.PCWorkState = 1; // 设置烧录状态
                            UserUpdataFlashTask flashTask = new UserUpdataFlashTask(net, ecu, consoleLoader); // 创建烧录任务
                            flashTask.start(); // 启动烧录线程
                            try {
                                flashTask.join(); // 等待烧录任务完成
                                Log.getInstance().info("Step 4: Flashing task completed");
                            } catch (InterruptedException e) {
                                Log.getInstance().error_e("Failed to wait for flashing thread", e); // 记录中断异常
                            }

                            Log.getInstance().info("One-click upgrade task completed. Program will now exit.");
                            
                            // =================== [新增] 正常退出前恢复总线 ===================
                            sendBcmuStateControl((byte) 0x02); // 恢复总线
                            // ===============================================================
                            
                            System.exit(0); // 烧录完成，退出程序
                            step = 5; // 标记完成
                        } else {
                            showMessage("Flashing already in progress.");
                            step = 5; // 已在烧录，退出
                        }
                        break;
                }
            }
        } catch (Exception ex) {
            ex.printStackTrace(); // 打印异常堆栈
            showMessage("Exception occurred during one-click upgrade."); // 显示异常提示
            Log.getInstance().error_e("One-click upgrade failed", ex); // 记录异常日志
        } finally {
            // =================== [新增] Finally 块恢复总线 ===================
            // 用于处理 step=5 (break 退出循环) 或 发生异常 (catch 后) 的情况
            // 注意：System.exit() 调用的情况不会执行这里，所以上面 case 3/4 需要单独加
            if (CanTaskThread.IsWorking()) {
                 Log.getInstance().info("Finalizing task, restoring bus...");
                 sendBcmuStateControl((byte) 0x02);
            }
            // ===============================================================
        }
    }
    
    /**
     * [新增] 封装 BCMU 控制报文发送逻辑
     * @param state 0x01: 停止发送 (Stop), 0x02: 恢复发送 (Restore/Enable)
     */
    private void sendBcmuStateControl(byte state) {
        // String actionType = (state == 0x01) ? "停止(Stop)" : "恢复(Restore)";
        // Log.getInstance().info(String.format(">>> 发送 BCMU %s 报文 (3次, 间隔500ms) <<<", actionType));

        // // 1. 构造数据
        // byte[] data = new byte[8];
        // data[0] = (byte) 0xC3;
        // data[1] = (byte) 0x00;
        // data[2] = (byte) 0xFF; // Group Low
        // data[3] = (byte) 0x00; // Group High
        // data[4] = (byte) 0x20; // Switch Low (32)
        // data[5] = (byte) 0x00; // Switch High
        // data[6] = state;       // State: 0x01=Stop, 0x02=Restore
        // data[7] = (byte) 0x00; // State High

        // // 2. 计算 CAN ID
        // // (((u32)2 & 0x0f) << 25) | ... -> 0x046EFF5F
        // int canId = (2 << 25) | (0x6E << 16) | 0xFF5F;
        
        // // 加上 EFF (Extended Frame Format) 标志位 (Bit 31)
        // // 注意：根据 JNA/SocketCAN 的实现，可能需要 bit 31 为 1 表示扩展帧
        // // 如果您的 CanTaskThread.CanSendMessage 内部处理了 EFF 标志，请确认
        // canId |= 0x80000000;

        // // 3. 循环发送 3 次
        // for (int i = 0; i < 3; i++) {
        //     CanTaskThread.CanSendMessage(canId, (byte) 8, data);
        //     try { Thread.sleep(500); } catch (Exception e) {}
        // }
    }

    /**
     * 在控制台显示消息并记录警告日志。
     * @param msg 要显示的消息内容
     */
    private void showMessage(String msg) {
        Log.getInstance().warn("One-click upgrade: " + msg); // 记录警告日志
    }
}