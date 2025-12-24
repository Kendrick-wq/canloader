/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    UserUpdataFlashTask.java
 * @author  马维强
 * @date    April 22, 2025
 * @brief   烧录管理
 * @version 1.0.0
 *
 * @note    功能说明：
 *          1. 执行整个烧录流程
 *
 * @history <版本> <日期>    <作者>   <修改说明>
 *          1.0.0 20250422 马维强    创建初始版本
 ******************************************************************************/
package com.mycompany.canloader;

/**
 * UserUpdataFlashTask 类用于执行单个设备的固件烧录任务，继承自 Thread 实现多线程执行。
 */
public class UserUpdataFlashTask extends Thread {
    public int step = 0; // 当前烧录流程的步骤索引
    public int gLoadingSection = 0; // 当前烧录的段编号
    public int gLoadingIndex = 0; // 当前段内发送的数据索引
    public int LoadNet = 0; // 网络号，用于构造 CAN ID
    public int LoadEcu = 0; // ECU 设备地址
    public int ReSendtime = 0; // 当前段的重发次数
    public long StartTime = 0; // 烧录任务开始的时间戳

    private final ConsoleCanLoader consoleLoader; // 控制台加载器引用，用于状态更新

    public UserFileData flashdata = new UserFileData(Cost.FLASH_DATA_BUF_LENGTH); // 当前处理的段数据缓冲

    /**
     * 构造函数，初始化烧录任务。
     * @param net 网络号
     * @param ecu ECU 设备号
     * @param consoleLoader 控制台加载器引用
     */
    public UserUpdataFlashTask(int net, int ecu, ConsoleCanLoader consoleLoader) {
        step = 0;
        gLoadingSection = 0;
        gLoadingIndex = 0;
        LoadNet = net;
        LoadEcu = ecu;
        this.consoleLoader = consoleLoader; // 保存控制台加载器引用
        StartTime = System.currentTimeMillis(); // 记录任务开始时间
    }

    /**
     * 线程的主逻辑，执行整个烧录流程。
     */
    public void run() {
        int ThreadSleeptime = 5; // 每步之间的默认等待时间
        int offset = 5; // 每次发送的数据帧数量

        CanTaskThread.class.getName(); // 触发类加载（可能为了解决类未加载的问题）

        Log.getInstance().info("Start firmware burning process");

        while (true) {
            long Curtime = System.currentTimeMillis();
            int time = (int) (Curtime - StartTime)/1000; // 当前耗时

            // 检查是否有段需要烧录
            if (UserExplainFile.Flash_SectionNum == 0) {
                Log.getInstance().error("Flash_SectionNum is 0, section info is not initialized properly!");
                showError("Firmware file not loaded correctly or format error");
                UserLoadFlash.PCWorkState = 0;
                return;
            }

            // 更新烧录进度
            int pro = (gLoadingSection + 1) * 100 / UserExplainFile.Flash_SectionNum;
            consoleLoader.updateLoadingState(gLoadingSection + 1, ReSendtime, time, pro);

            // 检查烧录状态
            if (UserLoadFlash.PCWorkState == 0) {
                consoleLoader.resetSystem();
                return;
            }

            // 烧录流程状态机
            switch (step) {
                case 0: // 发送段头信息
                    flashdata = UserExplainFile.GetSectionData(gLoadingSection);
                    if (flashdata == null) {
                        logError("Failed to get section data, section number = " + gLoadingSection);
                        showError("Section data is null, possibly due to file loading error");
                        consoleLoader.resetSystem();
                        return;
                    }

                    UserCanMsgApi.Can_SendSectionMsg(LoadNet, LoadEcu,
                            flashdata.StartAddress, flashdata.SectionDataNum, flashdata.CRC);
                    gLoadingIndex = 0;
                    step = 1;
                    ThreadSleeptime = Math.max(2, OUtils.getCurrentParam().getSendPartSleepTime()); // 最小 2ms
                    break;

                case 1: // 广播查询设备
                    UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
                    step = 2;
                    ThreadSleeptime = OUtils.getCurrentParam().getSendBroadcastSleepTime();
                    break;

                case 2: // 检测是否收到段头信息
                    if (UserMsgRecord.IsRecSectionMsg(LoadNet, LoadEcu) == 0) {
                        step = 3; // 继续发送数据
                    } else {
                        ReSendtime++;
                        step = 0;
                    }
                    ThreadSleeptime = OUtils.getCurrentParam().getCheckDeviceStateSleepTime();
                    break;

                case 3: // 分段发送段内数据
                    if (flashdata.SectionDataNum >= gLoadingIndex + offset) {
                        UserCanMsgApi.Can_SendSectionData(LoadNet, LoadEcu, offset, gLoadingIndex, flashdata.data);
                        gLoadingIndex += offset;
                    } else {
                        int left = flashdata.SectionDataNum - gLoadingIndex;
                        if (left > 0) {
                            UserCanMsgApi.Can_SendSectionData(LoadNet, LoadEcu, left, gLoadingIndex, flashdata.data);
                        }
                        gLoadingIndex = 0;
                        step = 4;
                    }
                    ThreadSleeptime = OUtils.getCurrentParam().getSendUpdateDataSleepTime();
                    break;

                case 4: // 判断是否是最后一段
                    if (gLoadingSection + 1 >= UserExplainFile.Flash_SectionNum) {
                        // 最后一段，发送 CRC 校验结束码
                        UserCanMsgApi.Can_SendCRCMsg(LoadNet, LoadEcu, 0xff, flashdata.CRC);
                        try {
                            sleep(20000); // 等待设备备份完成
                        } catch (InterruptedException e) {
                            e.printStackTrace();
                        }

                        consoleLoader.removeAllDevice();
                    } else {
                        // 不是最后一段
                        UserCanMsgApi.Can_SendCRCMsg(LoadNet, LoadEcu, 0x01, flashdata.CRC);
                    }
                    step = 5;
                    ThreadSleeptime = (LoadNet == 1 || LoadNet == 3) ? 20 : OUtils.getCurrentParam().getSendCrcSleepTime();
                    break;

                case 5: // 再次广播查询设备状态
                    UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
                    step = 6;
                    ThreadSleeptime = OUtils.getCurrentParam().getSendBroadcastSleepTime2();
                    break;

                case 6: // 检查设备是否完成传输
                    int result = UserMsgRecord.IsCanTransmitOk(LoadNet, LoadEcu);
                    if (result == 0) {
                        gLoadingSection++;
                        gLoadingIndex = 0;
                        step = 0;
                    } else if (result == 1) {
                        step = 7; // 烧录完成
                    } else {
                        switch (result) {
                            case -1:
                                ReSendtime++;
                                Log.getInstance().warn("Failed Transmission failed, retrying...");
                                gLoadingIndex = 0;
                                step = 3;
                                break;
                            case -2:
                                Log.getInstance().error("STAT:Error:Failed Burning failed, need to reflash firmware");
                                step = 8;
                            case -3:
                                Log.getInstance().info("Transmitting...");
                                step = 4;
                                break;
                            case -4:
                                step = 5;
                                break;
                            default:
                                UserLoadFlash.PCWorkState = 0;
                                step = 8;
                                return;
                        }
                    }
                    ThreadSleeptime = OUtils.getCurrentParam().getCheckPartSleepTime();
                    break;

                case 7: // 烧录成功
                    Log.getInstance().info("STAT:Info:Upgrade succeeded");
                    step = 8; // 切换至退出流程
                    break;

                case 8: // 退出烧录
                    int maxRetry = 20; // 最多尝试 20 次退出检测
                    int retryCount = 0;

                    while (retryCount < maxRetry) {
                        UserCanMsgApi.Can_OutOfUpdataCmd(0xff, 0xff); // 发送退出命令
                        try {
                            sleep(200); // 等待设备处理
                        } catch (InterruptedException e) {
                            Log.getInstance().warn("Exit command sleep interrupted: " + e.getMessage());
                        }

                        UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff); // 发送广播查询
                        try {
                            sleep(200); // 等待设备响应
                        } catch (InterruptedException e) {
                            Log.getInstance().warn("Broadcast query sleep interrupted: " + e.getMessage());
                        }

                        if (UserMsgRecord.IsAllInTrasmitModel(2, 255, 255) != -1) {
                            UserCanMsgApi.Can_ResetCmd(0xff, 0xff); // 发送复位设备
                            try {
                                Thread.sleep(3000); // 等待 3 秒设备复位上线
                            } catch (InterruptedException e) {
                               Log.getInstance().warn("Device reset sleep interrupted: " + e.getMessage());
                            }

                            // 再次发送广播查询
                            consoleLoader.removeAllDevice();
                            UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
                            try {
                                Thread.sleep(5000); // 等待 10秒设备复位上线
                            } catch (InterruptedException e) {
                               Log.getInstance().warn("Device Broadcast sleep interrupted: " + e.getMessage());
                            }
                            return;
                        }

                        retryCount++;
                       Log.getInstance().warn("Attempt " + retryCount + " to exit burning failed");
                    }

                    // 超过最大重试次数，判定退出失败
                    Log.getInstance().error("Exit burning failed, device may not have responded to exit command");
                    return;
            }

            try {
                sleep(ThreadSleeptime); // 每步之间等待设定时间
            } catch (InterruptedException e) {
                 Log.getInstance().warn("Task sleep interrupted: " + e.getMessage());
            }
        }
    }

    // 统一错误处理
    private void showError(String message) {
          Log.getInstance().error("STAT:Error:Burning failed: " + message);
    }

    // 异步日志
    private void logError(String message) {
         Log.getInstance().error(message);
    }
}