/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    CanTaskThread.java
 * @brief   Transport-independent CAN communication task
 ******************************************************************************/
package com.mycompany.canloader;

import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Owns the configured CAN transport and serializes outgoing frames.
 */
public class CanTaskThread extends Thread {
    private static final int SEND_QUEUE_CAPACITY = 512;
    private static final BlockingQueue<CanFrame> SEND_QUEUE =
            new ArrayBlockingQueue<>(SEND_QUEUE_CAPACITY);
    private static final AtomicBoolean CAN_OPENED = new AtomicBoolean(false);

    private final ConsoleCanLoader consoleLoader;
    private volatile boolean isRunning = true;
    private static volatile CanTransport transport;

    public static int CanSendNum = 0;
    public static int CanRecNum = 0;
    public static int CanRecSpeed = 0;
    public static int CanSendSpeed = 0;

    public CanTaskThread(ConsoleCanLoader consoleLoader) {
        this.consoleLoader = consoleLoader;
        setName("canloader-sender");
        setDaemon(true);
    }

    public static boolean IsWorking() {
        CanTransport current = transport;
        return CAN_OPENED.get() && current != null && current.isOpen();
    }

    /**
     * Starts the configured transport. The transport itself owns its receive
     * thread, so there is no candump subprocess to manage here.
     */
    public static synchronized int StartCan(ConsoleCanLoader consoleLoader) {
        if (IsWorking()) {
            consoleLoader.setCanDeviceState(1);
            return 0;
        }

        try {
            CanTransport newTransport = CanTransportFactory.create();
            newTransport.start(new CanTaskThread.FrameBridge(consoleLoader));
            transport = newTransport;
            CAN_OPENED.set(true);
            consoleLoader.setCanDeviceState(1);
            Log.getInstance().info("CAN transport opened: " + newTransport.name());
            return 0;
        } catch (Exception exception) {
            CAN_OPENED.set(false);
            closeTransport();
            consoleLoader.setCanDeviceState(0);
            Log.getInstance().error_e("Failed to open CAN transport", exception);
            return -1;
        }
    }

    public static synchronized int StopCan(ConsoleCanLoader consoleLoader) {
        CAN_OPENED.set(false);
        closeTransport();
        consoleLoader.setCanDeviceState(0);
        Log.getInstance().info("CAN transport closed");
        return 0;
    }

    /**
     * Enqueues an 8-byte loader frame without blocking the protocol caller.
     */
    public static int CanSendMessage(int id, byte length, byte[] data) {
        if (data == null || length < 0 || length > CanFrame.MAX_DATA_LENGTH || data.length != length) {
            return -1;
        }
        if (!CAN_OPENED.get()) {
            return -1;
        }

        try {
            boolean queued = SEND_QUEUE.offer(CanFrame.data(id, data));
            return queued ? 0 : -1;
        } catch (IllegalArgumentException exception) {
            Log.getInstance().error("Invalid CAN frame: " + exception.getMessage());
            return -1;
        }
    }

    @Override
    public void run() {
        Log.getInstance().info("[CanTaskThread] Sender started");
        try {
            while (isRunning) {
                CanFrame frame = SEND_QUEUE.poll(250, TimeUnit.MILLISECONDS);
                if (frame == null) {
                    continue;
                }

                CanTransport current = transport;
                if (!CAN_OPENED.get() || current == null || !current.isOpen()) {
                    continue;
                }

                try {
                    current.send(frame);
                    CanSendNum++;
                } catch (Exception exception) {
                    Log.getInstance().error_e("Send failed", exception);
                }
            }
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
        } finally {
            Log.getInstance().info("[CanTaskThread] Sender stopped");
        }
    }

    public void stopThread() {
        isRunning = false;
        interrupt();
    }

    private static void closeTransport() {
        CanTransport current = transport;
        transport = null;
        if (current != null) {
            current.close();
        }
        SEND_QUEUE.clear();
    }

    /**
     * Adapts transport callbacks to the existing device parser.
     */
    private static final class FrameBridge implements CanTransport.FrameListener {
        private final ConsoleCanLoader loader;

        private FrameBridge(ConsoleCanLoader loader) {
            this.loader = loader;
        }

        @Override
        public void onFrame(CanFrame frame) {
            CanRecNum++;
            parseCanMessage(frame, loader);
        }

        @Override
        public void onError(String message, Throwable cause) {
            CAN_OPENED.set(false);
            if (cause == null) {
                Log.getInstance().error(message);
            } else {
                Log.getInstance().error(message + ": " + cause.getMessage());
            }
            loader.setCanDeviceState(0);
        }
    }

    private static void parseCanMessage(CanFrame frame, ConsoleCanLoader consoleLoader) {
        try {
            int id = frame.getId();
            byte[] data = frame.copyData();

            int net = (id >> 8) & 0xFF;
            int ecu = id & 0xFF;
            int type = (id >> 16) & 0xFF;

            if (type == 0xE6) {
                if (data.length < 8) {
                    Log.getInstance().warn("Ignoring truncated device status frame");
                    return;
                }

                int bootVersion = (data[4] & 0xFF) | ((data[5] & 0xFF) << 8);
                int programVersion = (data[6] & 0xFF) | ((data[7] & 0xFF) << 8);
                int runModel = data[2];
                int runState = data[3];
                int ecuType = data[0];
                int canNum = data[1];

                consoleLoader.updateDeviceTable(
                        net, ecu, bootVersion, programVersion,
                        runModel, runState, ecuType, canNum);

                UserDeviceMsg message = new UserDeviceMsg();
                message.BootVersion = bootVersion;
                message.ProgrameVersion = programVersion;
                message.Net = net;
                message.Ecu = ecu;
                message.RunModel = runModel;
                message.RunState = runState;
                UserMsgRecord.Updata(message);
            }
        } catch (RuntimeException exception) {
            Log.getInstance().error_e("Failed to parse CAN message", exception);
        }
    }
}
