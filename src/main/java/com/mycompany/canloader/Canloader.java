/*******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    CanTaskThread.java
 * @author  马维强
 * @date    April 22, 2025
 * @brief   CAN Canloader
 * @version 1.0.0
 *
 * @note    功能说明：
 *          1. 升级后端服务
 *
 * @history <版本> <日期>    <作者>   <修改说明>
 *          1.0.0 20250422 马维强    创建初始版本
 ******************************************************************************/
package com.mycompany.canloader;

import java.io.IOException;
import com.mycompany.UDPClient.TcpLoader;
import com.mycompany.UDPClient.TcpDevInfo;
import com.mycompany.UDPClient.DevCfgRead;
import com.mycompany.UDPClient.DeviceInfoParser;
import com.mycompany.UDPClient.PipeManager;

import java.util.concurrent.BlockingQueue;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.LinkedBlockingQueue;

/**
 *
 * @author sunwoda
 */

public class Canloader {
    public static void main(String[] args) {
        try {
            // 初始化日志系统
            Log.init(CanLoaderConfig.storageBaseDir());
            Log.getInstance().info("Log system started");
            
            String mode = "can"; // 默认can升级
            
            if (args.length >= 2 && args[0].equals("-m")) 
            {
                // 标准情况：-m 和 net 是两个参数，如：java -jar xxx.jar -m net
                mode = args[1].trim().toLowerCase();
            } 
            else if (args.length >= 1 && args[0].startsWith("-m")) 
            {
                // 兼容情况：-mnet（没有空格），如：java -jar xxx.jar -mnet
                String arg = args[0];
                if (arg.length() > 2) 
                {
                    mode = arg.substring(2).trim().toLowerCase();
                }
            }
            
            Log.getInstance().info("升级模式: " + mode);
            
            if("can".equals(mode))
            {
                System.out.println("[Main] 启动CAN设备升级. ");
                
                ConsoleCanLoader loader = new ConsoleCanLoader(mode);
                Log.getInstance().info("Starting one-click upgrade task...");
                OneClickUpgrade task = new OneClickUpgrade(loader);

                // 启动升级线程，并等待其完成
                Thread upgradeThread = new Thread(task);
                upgradeThread.start();
                upgradeThread.join();  // 等待线程执行完成

                Log.getInstance().info("One-click upgrade task completed, exiting program");
                System.exit(0); // 正常退出
            }
            else if ("net".equals(mode))
            {
                System.out.println("[Main] 启动网口设备升级. ");
                
                DevCfgRead reader = new DevCfgRead();
                reader.readDeviceConfig(); // 执行解析和打印

                //1. 创建一个阻塞队列，用于存放待升级的设备
                BlockingQueue<TcpDevInfo> deviceQueue = new LinkedBlockingQueue<>();

                //2. (可选)如果你有静态配置的设备，也可以手动加入队列
                //deviceQueue.add(new TcpDevInfo("198.120.1.110", 502));
                
                //3. 文件解析
                ConsoleCanLoader loader = new ConsoleCanLoader(mode);
                if(UserExplainFile.IsHasFile() == -1)
                {
                    loader.openCanLoaderFile();
                }

                //4. 验证文件可靠性
                if (UserExplainFile.Flash_SectionNum <= 0) 
                {
                    return;
                }
                
                //5. 启动管道监听器
                startPipeMonitor(deviceQueue);

                //6. 启动消费者线程:从队列取设备并提交升级任务
                startConsumerThread(deviceQueue,loader);
            }
            else
            {
                System.err.println("unknow type of load...");
            }
        } 
        catch (IOException e) 
        {
            System.err.println("Log initialization failed: " + e.getMessage());
            e.printStackTrace();
            System.exit(1); // 日志初始化失败退出码
        } 
        catch (Exception ex) 
        {
            System.err.println("An error occurred during execution: " + ex.getMessage());
            ex.printStackTrace();
            System.exit(2); // 其他异常退出码
        }
    }
    
    /**
     * 启动消费者线程:从队列中不断获取设备并提交升级任务到线程池
     */
    private static void startConsumerThread(BlockingQueue<TcpDevInfo> deviceQueue,ConsoleCanLoader loader) {
        ExecutorService executor = Executors.newFixedThreadPool(16); // 最多 16 个并发升级

        Thread consumerThread = new Thread(() -> {
            System.out.println("[Consumer] 启动设备升级消费者线程");
            try {
                while (!Thread.currentThread().isInterrupted()) {
                    // 阻塞直到获取到一个设备
                    TcpDevInfo device = deviceQueue.take();
                    System.out.println("[Consumer] 从队列获取设备 -> 提交升级任务: " + device);

                    // 提交升级任务到线程池
                    executor.execute(new TcpLoader(loader,device.getServerIp(), device.getPort()));
                }
            } catch (InterruptedException e) {
                System.out.println("[Consumer] 消费者线程被中断，退出.");
            }
        });

        consumerThread.setDaemon(false);
        consumerThread.start();
    }
    
    // 用于设备去重
    private static final java.util.Set<TcpDevInfo> processedDevices = new java.util.HashSet<>();
    
    /**
     * 启动管道监听器:使用 PipeManager 监听命名管道并解析设备信息
     */
    private static void startPipeMonitor(BlockingQueue<TcpDevInfo> deviceQueue) {
        String pipePath = CanLoaderConfig.pipePath().toString();

        try {
            PipeManager pipeManager = new PipeManager(pipePath, deviceQueue, processedDevices);
            pipeManager.start();
            System.out.println("[Main] 已启动管道监听，路径: " + pipePath);
        } catch (Exception e) {
            System.err.println("[Main] 启动管道监听失败: " + e.getMessage());
            e.printStackTrace();
        }
    }
}
