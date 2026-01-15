/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    CanTaskThread.java
 * @author  马维强
 * @date    April 22, 2025
 * @brief   CAN 通信任务线程
 * @version 1.0.0
 *
 * @note    功能说明：
 *          1. 交互以更新设备状态
 *
 * @history <版本> <日期>    <作者>   <修改说明>
 *          1.0.0 20250422 马维强    创建初始版本
 ******************************************************************************/
package com.mycompany.canloader;

import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;

/**
 * CAN 通信任务线程，负责发送和接收 CAN 消息，并与 ConsoleCanLoader 交互以更新设备状态。
 */
public class CanTaskThread extends Thread {

    private static final String CAN_INTERFACE = "can1"; // Linux下的CAN接口名
    private static final Queue<CanMessage> sendQueue = new ConcurrentLinkedQueue<>();
    private volatile boolean isRunning = true;
    private static volatile boolean canOpened = false;
    private final ConsoleCanLoader consoleLoader; // 控制台加载器引用
    private Process candumpProcess;
    private Thread candumpReaderThread;

    public CanTaskThread(ConsoleCanLoader consoleLoader) {
        this.consoleLoader = consoleLoader;
        this.isRunning = true; // 显式初始化
    }

    public static int CanSendNum = 0;
    public static int CanRecNum = 0;
    public static int CanRecSpeed = 0;
    public static int CanSendSpeed = 0;

    /**
     * 检查 CAN 接口是否正在工作。
     */
    public static boolean IsWorking() {
        return canOpened;
    }

    /**
     * 启动 CAN 接口。
     * @param consoleLoader 控制台加载器实例
     * @return 0 表示成功，-1 表示失败
     */
    public static int StartCan(ConsoleCanLoader consoleLoader) {
        try {
            // 判断 can1 是否已 UP
            Process checkState = new ProcessBuilder("bash", "-c", "ip link show " + CAN_INTERFACE).start();
            BufferedReader reader = new BufferedReader(new InputStreamReader(checkState.getInputStream()));
            String line;
            boolean alreadyUp = false;
            while ((line = reader.readLine()) != null) {
                if (line.contains("state UP")) {
                    alreadyUp = true;
                    break;
                }
            }

            if (!alreadyUp) {
                // 没启动就设置启动
                ProcessBuilder pb = new ProcessBuilder("bash", "-c",
                        "sudo ip link set " + CAN_INTERFACE + " up type can bitrate 500000");
                Process proc = pb.start();

                // 打印错误输出
                BufferedReader errorReader = new BufferedReader(new InputStreamReader(proc.getErrorStream()));
                while ((line = errorReader.readLine()) != null) {
                    Log.getInstance().error("CAN startup error output: " + line);
                }

                int exitCode = proc.waitFor();
                if (exitCode != 0) {
                    Log.getInstance().error("Failed to start CAN interface, exit code: " + exitCode);
                    return -1;
                }
            } else {
                Log.getInstance().info(CAN_INTERFACE + " is already UP, skipping start.");
            }

            canOpened = true;
            consoleLoader.setCanDeviceState(1);

            CanTaskThread instance = consoleLoader.getCanTaskThread();
            instance.startCandumpReceiver();

            return 0;
        } catch (Exception e) {
            e.printStackTrace();
            return -1;
        }
    }

    /**
     * 启动 candump 接收进程，监听 CAN 消息。
     */
    private void startCandumpReceiver() {
        try {
            ProcessBuilder pb = new ProcessBuilder("bash", "-c", "candump -L " + CAN_INTERFACE);
            candumpProcess = pb.start();

            candumpReaderThread = new Thread(() -> {
                try (BufferedReader reader = new BufferedReader(new InputStreamReader(candumpProcess.getInputStream()))) {
                    String line;
                    while ((line = reader.readLine()) != null && isRunning && canOpened) {
                        CanRecNum++;
                        parseCanMessage(line);
                    }
                } catch (IOException e) {
                    System.err.println("candump 读取失败: " + e.getMessage());
                }
            });

            candumpReaderThread.setDaemon(true);
            candumpReaderThread.start();
        } catch (IOException e) {
            e.printStackTrace();
        }
    }

    /**
     * 停止 CAN 接口。
     * @param consoleLoader 控制台加载器实例
     * @return 0 表示成功，-1 表示失败
     */
    public static int StopCan(ConsoleCanLoader consoleLoader) {
        try {
            if (consoleLoader.getCanTaskThread().candumpProcess != null) {
                consoleLoader.getCanTaskThread().candumpProcess.destroy();
            }

            ProcessBuilder pb = new ProcessBuilder("bash", "-c", "sudo ip link set " + CAN_INTERFACE + " down");
            pb.inheritIO().start().waitFor();

            canOpened = false;
            consoleLoader.setCanDeviceState(0);

            return 0;
        } catch (Exception e) {
            e.printStackTrace();
            return -1;
        }
    }

    /**
     * 发送 CAN 消息。
     * @param id 消息ID
     * @param length 数据长度
     * @param data 数据内容
     * @return 0 表示成功，-1 表示失败
     */
    public static int CanSendMessage(int id, byte length, byte[] data) {
        if (data.length != length) return -1;
        sendQueue.offer(new CanMessage(id, length, data));
        return 0;
    }

    /**
     * 线程主循环，处理 CAN 消息发送。
     */
    @Override
    public void run() {
        Log.getInstance().info("[CanTaskThread] Thread started");
        try (DatagramSocket canSocket = new DatagramSocket()) {
            while (isRunning) {
                if (canOpened) {
                    sendFromQueue();
                    Thread.sleep(5);
                } else {
                    Thread.sleep(500);
                }
            }
        } catch (Exception e) {
            Log.getInstance().error("Exception in thread run: " + e.getMessage());
        } finally {
            Log.getInstance().info("[CanTaskThread] Thread run() ended");
        }
    }

    private void sendFromQueue() {
        CanMessage msg;
        while ((msg = sendQueue.poll()) != null) {
            try {
                String hexData = bytesToHex(msg.data);

                // [优化逻辑] 自动判断帧类型
                // 标准帧 ID 范围: 0x000 ~ 0x7FF
                // 扩展帧 ID 范围: 0x00000000 ~ 0x1FFFFFFF
                String idFormat;

                // 如果 ID 小于等于 0x7FF，使用 3位格式 (标准帧)
                // 否则使用 8位格式 (扩展帧)
                if (msg.id <= 0x7FF) {
                    idFormat = "%03X"; 
                } else {
                    idFormat = "%08X";
                }

                // 动态构建命令
                String cmd = String.format("cansend %s " + idFormat + "#%s", 
                                         CAN_INTERFACE, msg.id, hexData);

                Process p = Runtime.getRuntime().exec(cmd);
                p.waitFor(); // 确保命令执行完成
                CanSendNum++;
            } catch (Exception e) {
                Log.getInstance().error("Send failed: " + e.getMessage());
            }
        }
    }

    /**
     * 解析接收到的 CAN 消息并更新设备状态。
     * @param line 接收到的 candump 输出行
     */
    private void parseCanMessage(String line) {
        try {
            // 示例："(1745229232.868578)  can1  09E6FFFF#0000000000000000"
            line = line.trim();

            int hashIndex = line.indexOf('#');
            if (hashIndex == -1) {
                Log.getInstance().warn("Invalid CAN data format: " + line);
                return;
            }

            // 提取 ID 和 数据段
            String idHex = line.substring(line.lastIndexOf(' ', hashIndex) + 1, hashIndex);
            String dataHex = line.substring(hashIndex + 1);

            int id = Integer.parseInt(idHex, 16);

            int len = dataHex.length() / 2;
            byte[] data = new byte[len];
            for (int i = 0; i < len; i++) {
                data[i] = (byte) Integer.parseInt(dataHex.substring(i * 2, i * 2 + 2), 16);
            }

            int net = (id >> 8) & 0xff;
            int ecu = id & 0xff;
            int type = (id >> 16) & 0xff;

            if (type == 0xE6) {
                int bootVersion = (data[4] & 0xff) | ((data[5] & 0xff) << 8);
                int programVersion = (data[6] & 0xff) | ((data[7] & 0xff) << 8);
                int runModel = data[2];
                int runState = data[3];
                int ecutype = data[0];
                int canNum = data[1];

                consoleLoader.updateDeviceTable(net, ecu, bootVersion, programVersion, runModel, runState, ecutype, canNum);

                UserDeviceMsg msg = new UserDeviceMsg();
                msg.BootVersion = bootVersion;
                msg.ProgrameVersion = programVersion;
                msg.Net = net;
                msg.Ecu = ecu;
                msg.RunModel = runModel;
                msg.RunState = runState;

                UserMsgRecord.Updata(msg);
            }

        } catch (Exception e) {
            Log.getInstance().error("Failed to parse CAN message: " + e.getMessage());
        }
    }

    /**
     * 停止线程。
     */
    public void stopThread() {
        isRunning = false;
    }

    /**
     * 内部类，代表 CAN 消息。
     */
    static class CanMessage {
        int id;
        byte length;
        byte[] data;

        CanMessage(int id, byte length, byte[] data) {
            this.id = id;
            this.length = length;
            this.data = data;
        }
    }

    /**
     * 将字节数组转换为十六进制字符串。
     * @param bytes 输入字节数组
     * @return 十六进制字符串
     */
    private static String bytesToHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder();
        for (byte b : bytes) {
            sb.append(String.format("%02X", b));
        }
        return sb.toString();
    }
}