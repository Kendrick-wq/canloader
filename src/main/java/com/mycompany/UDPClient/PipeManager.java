package com.mycompany.UDPClient;

import com.mycompany.canloader.Log;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.atomic.AtomicBoolean;

public class PipeManager {

    private final String pipePath;
    private final BlockingQueue<TcpDevInfo> deviceQueue;
    private final AtomicBoolean isRunning = new AtomicBoolean(true);
    private Thread monitorThread;
    
    private final java.util.Set<TcpDevInfo> processedDevices;

    public PipeManager(String pipePath, BlockingQueue<TcpDevInfo> deviceQueue, java.util.Set<TcpDevInfo> processedDevices) {
        this.pipePath = pipePath;
        this.deviceQueue = deviceQueue;
        this.processedDevices = processedDevices;
    }

    public void start() {
        if (monitorThread != null && monitorThread.isAlive()) {
            Log.getInstance().info("Pipe monitor is already running.");
            return;
        }
        isRunning.set(true);
        monitorThread = new Thread(this::monitorPipe, "PipeMonitorThread");
        monitorThread.start();
        Log.getInstance().info("Started monitoring pipe: " + pipePath);
    }

    public void stop() {
        isRunning.set(false);
        if (monitorThread != null) {
            monitorThread.interrupt(); // 中断 sleep
        }
        Log.getInstance().info("Requested to stop pipe monitoring.");
    }

    private void monitorPipe() {
        File pipeFile = new File(pipePath);
        boolean started = false;  // 是否已收到 START 标志
        boolean ended = false;    // 是否已收到 END 标志

        try (FileInputStream fis = new FileInputStream(pipeFile)) {
            Log.getInstance().info("Pipe opened for reading: " + pipePath);

            byte[] buffer = new byte[1024];
            StringBuilder lineBuilder = new StringBuilder();

            while (isRunning.get()) {
                try {
                    int bytesRead = fis.read(buffer);
                    if (bytesRead > 0) {
                        String chunk = new String(buffer, 0, bytesRead, StandardCharsets.UTF_8);
                        lineBuilder.append(chunk);

                        int newlineIndex;
                        while ((newlineIndex = lineBuilder.indexOf("\n")) >= 0) {
                            String line = lineBuilder.substring(0, newlineIndex).trim();
                            if (!line.isEmpty()) {
                                if (line.equals("SHOW_NET_DEVICE_START")) {
                                    Log.getInstance().info("read device start flag info ok.");
                                    started = true;
                                } 
                                else if (line.equals("SHOW_NET_DEVICE_END")) {
                                    Log.getInstance().info("read device end flag info ok.");
                                    ended = true;
                                    stop(); // 停止监听
                                    break; // 跳出当前行处理循环
                                }
                                else if (started && !ended) {
                                    // 只有在 START 之后、END 之前，才尝试解析设备信息
                                    TcpDevInfo dev = DeviceInfoParser.parseDeviceInfoLine(line);
                                    if (dev != null) {
                                        synchronized (processedDevices) {
                                            if (!processedDevices.contains(dev)) {
                                                deviceQueue.add(dev);
                                                processedDevices.add(dev);
                                                Log.getInstance().info("解析到新设备并加入队列: " + dev);
                                            } else {
                                                Log.getInstance().info("忽略重复设备: " + dev);
                                            }
                                        }
                                    }
                                }
                            }
                            lineBuilder.delete(0, newlineIndex + 1);
                        }

                        if (ended) {
                            break; // 确保彻底退出外层循环
                        }

                    } else if (bytesRead < 0) {
                        Log.getInstance().info("管道无数据或已关闭，等待...");
                        Thread.sleep(1000);
                    } else {
                        Thread.sleep(50); // 避免忙等
                    }
                } catch (InterruptedException e) {
                    Log.getInstance().info("监控线程被中断，停止监听");
                    break;
                } catch (IOException e) {
                    Log.getInstance().info("管道 IO 错误: " + e.getMessage());
                    handlePipeError(e);
                    break;
                }
            }
        } catch (FileNotFoundException e) {
            Log.getInstance().info("管道文件未找到: " + pipePath);
            handlePipeError(e);
        } catch (Exception e) {
            Log.getInstance().info("管道监听异常: " + e.getMessage());
            e.printStackTrace();
        } finally {
            isRunning.set(false);
            Log.getInstance().info("管道监听已停止");
        }
    }

    private void handlePipeError(Exception e) {
        Log.getInstance().info("Pipe error occurred: " + e.getMessage());
    }
}