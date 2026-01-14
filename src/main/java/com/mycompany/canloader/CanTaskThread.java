/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 * 储能研究院 BMS开发部
 *
 * @file    CanTaskThread.java
 * @author  马维强
 * @date    April 22, 2025
 * @brief   CAN 通信任务线程 (JNA Native SocketCAN版 - 融合修复版)
 * @version 1.0.2
 *
 * @note    功能说明：
 * 1. 交互以更新设备状态 (UI)
 * 2. 提供 UDS 数据队列供 UdsUpgradeTask 使用 (核心修复点)
 * 3. 使用 JNA 直接调用 SocketCAN
 ******************************************************************************/
package com.mycompany.canloader; // 确保包名正确

import com.sun.jna.Native;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;

public class CanTaskThread extends Thread {

    private static final String CAN_INTERFACE = "can1"; 
    // 发送队列
    private static final Queue<CanMessage> sendQueue = new ConcurrentLinkedQueue<>();
    
    // ================= [核心修复 1: 恢复 UDS 数据队列] =================
    // 供 UdsUpgradeTask 读取的阻塞队列
    public static final BlockingQueue<CanMessage> udsQueue = new LinkedBlockingQueue<>();
    // 需要过滤监听的 ID 集合 (如 0x4D8, 0x?...)
    private static final Set<Integer> targetRxIds = new CopyOnWriteArraySet<>();

    /**
     * 添加需要监听的 ID (UdsUpgradeTask 会调用)
     */
    public static void addTargetRxId(int id) {
        targetRxIds.add(id);
    }
    
    /**
     * 清空监听 ID 和队列 (每次任务开始前调用)
     */
    public static void clearTargetRxIds() {
        targetRxIds.clear();
        udsQueue.clear();
    }
    // ===================================================================

    private volatile boolean isRunning = true;
    private static volatile boolean canOpened = false;
    private final ConsoleCanLoader consoleLoader; 
    
    private int socketFd = -1;
    private Thread rxThread; 

    public CanTaskThread(ConsoleCanLoader consoleLoader) {
        this.consoleLoader = consoleLoader;
        this.isRunning = true; 
    }

    public static int CanSendNum = 0;
    public static int CanRecNum = 0;
    public static int CanRecSpeed = 0;
    public static int CanSendSpeed = 0;

    public static boolean IsWorking() {
        return canOpened;
    }

    public static int StartCan(ConsoleCanLoader consoleLoader) {
        try {
            ensureInterfaceUp();
            CanTaskThread instance = consoleLoader.getCanTaskThread();
            if (instance.openSocketCan(CAN_INTERFACE)) {
                canOpened = true;
                consoleLoader.setCanDeviceState(1);
                instance.startRxThread();
                return 0;
            } else {
                Log.getInstance().error("Failed to open JNA SocketCAN");
                return -1;
            }
        } catch (Exception e) {
            e.printStackTrace();
            return -1;
        }
    }
    
    private static void ensureInterfaceUp() throws IOException, InterruptedException {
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
            Log.getInstance().info("Interface " + CAN_INTERFACE + " is down, trying to bring it up...");
            ProcessBuilder pb = new ProcessBuilder("bash", "-c",
                    "sudo ip link set " + CAN_INTERFACE + " up type can bitrate 500000");
            Process proc = pb.start();
            BufferedReader errorReader = new BufferedReader(new InputStreamReader(proc.getErrorStream()));
            while ((line = errorReader.readLine()) != null) {
                Log.getInstance().error("CAN startup error: " + line);
            }
            if (proc.waitFor() != 0) {
                throw new IOException("Failed to bring up " + CAN_INTERFACE);
            }
        }
    }

    private boolean openSocketCan(String ifName) {
        socketFd = SocketCan.INSTANCE.socket(SocketCan.PF_CAN, SocketCan.SOCK_RAW, SocketCan.CAN_RAW);
        if (socketFd < 0) {
            Log.getInstance().error("Socket creation failed: " + Native.getLastError());
            return false;
        }

        SocketCan.Ifreq ifr = new SocketCan.Ifreq(ifName);
        if (SocketCan.INSTANCE.ioctl(socketFd, SocketCan.SIOCGIFINDEX, ifr) < 0) {
            Log.getInstance().error("Get interface index failed: " + ifName);
            SocketCan.INSTANCE.close(socketFd);
            return false;
        }

        SocketCan.SockAddrCan addr = new SocketCan.SockAddrCan();
        addr.can_family = (short) SocketCan.AF_CAN;
        addr.can_ifindex = ifr.ifr_ifindex;
        
        if (SocketCan.INSTANCE.bind(socketFd, addr, addr.size()) < 0) {
            Log.getInstance().error("Socket bind failed: " + Native.getLastError());
            SocketCan.INSTANCE.close(socketFd);
            return false;
        }
        
        // 可选：设置接收缓冲区大小 (防止数据量大时丢包)
        // int rcvbuf = 1024 * 1024; // 1MB
        // SocketCan.INSTANCE.setsockopt(socketFd, SocketCan.SOL_SOCKET, SocketCan.SO_RCVBUF, ...);
        
        Log.getInstance().info("Native SocketCAN opened on " + ifName);
        return true;
    }

    private void startRxThread() {
        if (rxThread == null || !rxThread.isAlive()) {
            rxThread = new Thread(this::rxLoop);
            rxThread.setName("JNA-CAN-Rx");
            rxThread.setDaemon(true);
            rxThread.start();
        }
    }
    
    private void rxLoop() {
        SocketCan.CanFrame rxFrame = new SocketCan.CanFrame();
        Log.getInstance().info("Rx Thread Started");
        
        while (isRunning && canOpened && socketFd >= 0) {
            int bytesRead = SocketCan.INSTANCE.read(socketFd, rxFrame, rxFrame.size());
            if (bytesRead >= rxFrame.size()) {
                rxFrame.read(); 
                CanRecNum++;
                
                int id = rxFrame.can_id & 0x1FFFFFFF;
                byte[] data = Arrays.copyOfRange(rxFrame.data, 0, rxFrame.can_dlc);
                
                // ================= [核心修复 2: 双路分发] =================
                
                // 1. 路径 A: 发送给 UDS 刷写任务 (如果 ID 匹配)
                if (targetRxIds.contains(id)) {
                    udsQueue.offer(new CanMessage(id, (byte)rxFrame.can_dlc, data));
                }
                
                // 2. 路径 B: 发送给 UI 界面更新 (保持原有逻辑)
                processReceivedDataForUI(id, data);
                
                // ==========================================================
                
            } else if (bytesRead < 0) {
                try { Thread.sleep(10); } catch (Exception e) {}
            }
        }
    }

    public static int StopCan(ConsoleCanLoader consoleLoader) {
        try {
            CanTaskThread instance = consoleLoader.getCanTaskThread();
            instance.closeSocket();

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
    
    private void closeSocket() {
        if (socketFd >= 0) {
            SocketCan.INSTANCE.close(socketFd);
            socketFd = -1;
        }
    }

    public static int CanSendMessage(int id, byte length, byte[] data) {
        if (data == null || data.length > 8) return -1;
        sendQueue.offer(new CanMessage(id, length, data));
        return 0;
    }

    @Override
    public void run() {
        Log.getInstance().info("[CanTaskThread] Tx Thread started");
        SocketCan.CanFrame txFrame = new SocketCan.CanFrame();
        
        try {
            while (isRunning) {
                if (canOpened && socketFd >= 0) {
                    CanMessage msg = sendQueue.poll();
                    if (msg != null) {
                        txFrame.set(msg.id, msg.data);
                        int ret = SocketCan.INSTANCE.write(socketFd, txFrame, txFrame.size());
                        if (ret < 0) {
                            Log.getInstance().error("JNA write failed: " + Native.getLastError());
                        } else {
                            CanSendNum++;
                        }
                    } else {
                        Thread.sleep(1); 
                    }
                } else {
                    Thread.sleep(500);
                }
            }
        } catch (Exception e) {
            Log.getInstance().error("Exception in Tx thread: " + e.getMessage());
        } finally {
            closeSocket();
            Log.getInstance().info("[CanTaskThread] Thread ended");
        }
    }

    /**
     * UI 界面更新逻辑 (保持不变)
     */
    private void processReceivedDataForUI(int id, byte[] data) {
        try {
            int net = (id >> 8) & 0xff;
            int ecu = id & 0xff;
            int type = (id >> 16) & 0xff;

            // 协议匹配: 0xE6 为设备状态广播
            if (type == 0xE6 && data.length >= 8) {
                int bootVersion = (data[4] & 0xff) | ((data[5] & 0xff) << 8);
                int programVersion = (data[6] & 0xff) | ((data[7] & 0xff) << 8);
                int runModel = data[2] & 0xff;
                int runState = data[3] & 0xff;
                int ecutype = data[0] & 0xff;
                int canNum = data[1] & 0xff;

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
            // 避免日志刷屏
        }
    }

    public void stopThread() {
        isRunning = false;
        closeSocket();
    }

    public static class CanMessage {
        public int id;
        public byte length;
        public byte[] data;

        public CanMessage(int id, byte length, byte[] data) {
            this.id = id;
            this.length = length;
            this.data = data;
        }
    }
}