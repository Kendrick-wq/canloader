/******************************************************************************
 * Copyright(c) 2025 欣旺达能源科技有限公司
 *              储能研究院 BMS开发部
 *
 * @file    Log.java
 * @author  马维强
 * @date    August 01, 2025
 * @brief   日志管理
 * @version 1.0.0
 *
 * @note    功能说明：
 *          1. 日志管理（支持懒加载单例模式）
 *
 * @history <版本> <日期>    <作者>   <修改说明>
 *          1.0.0 20250107 马维强    创建初始版本
 ******************************************************************************/
package com.mycompany.canloader;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.nio.file.*;
import java.text.SimpleDateFormat;
import java.util.Date;

/**
 * 日志记录组件（线程安全，单例懒加载）
 */
public class Log {
    private static volatile Log instance;
    private final Path logFilePath;
    private final Path pipePath;  // 命名管道路径
    private final SimpleDateFormat dateFormat = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS");

    private Log(String baseDir) throws IOException {
        Path basePath = Paths.get(baseDir);
        Path logDir = basePath.resolve("../OTA_File").normalize();
        Files.createDirectories(logDir);  // 确保目录存在
        this.logFilePath = logDir.resolve("canloader.log");

        // 设置命名管道路径
        this.pipePath = basePath.resolve("../OTA_Process/ota_pipe").normalize();
    }

    /** 初始化日志系统 */
    public static void init(String baseDir) throws IOException {
        if (instance == null) {
            synchronized (Log.class) {
                if (instance == null) {
                    instance = new Log(baseDir);
                }
            }
        }
    }

    /** 获取日志单例 */
    public static Log getInstance() {
        if (instance == null) {
            throw new IllegalStateException("Log 未初始化，请先调用 Log.init(path)");
        }
        return instance;
    }

    /** 写入INFO日志 */
    public void info(String message) {
        log("INFO", message);
//        System.out.println("[II] " + message);
    }

    /** 写入ERROR日志 */
    public void error(String message) {
        log("ERROR", message);
        //System.err.println("[EE] " + message);
    }

    /** 写入包含异常的ERROR日志 */
    public void error_e(String message, Exception e) {
        String fullMessage = String.format("%s\n异常类型: %s\n异常信息: %s",
            message, e.getClass().getName(), e.getMessage());
        log("ERROR", fullMessage);
        //System.err.println("[EE] " + fullMessage);
    }

    /** 写入WARN日志 */
    public void warn(String message) {
        log("WARN", message);
    }

    /** 连接事件日志 */
    public void logConnectionEvent(String event, String remoteAddress) {
        info(event + " - " + remoteAddress);
    }

    /** 同步写入日志文件与命名管道 */
    private synchronized void log(String level, String message) {
        String timestamp = dateFormat.format(new Date());
        String logEntry = String.format("%s,%s,%s", timestamp, level, message.replaceAll("\n", " | "));
        
        // 打印到终端
        //System.out.println(logEntry);
        
        // 写入日志文件
        try (BufferedWriter writer = Files.newBufferedWriter(
                logFilePath,
                StandardOpenOption.CREATE,
                StandardOpenOption.APPEND)) {
            writer.write(logEntry);
            writer.newLine();
        } catch (IOException e) {
            System.err.println("[EE] 写入日志文件失败: " + e.getMessage());
        }

        // 写入命名管道
        try {
            if (Files.exists(pipePath) && Files.isWritable(pipePath)) {
                try (BufferedWriter pipeWriter = new BufferedWriter(new OutputStreamWriter(
                        Files.newOutputStream(pipePath, StandardOpenOption.WRITE)))) {
                    pipeWriter.write(logEntry);
                    pipeWriter.newLine();
                    pipeWriter.flush();
                }
            }
        } catch (IOException pipeException) {
            System.err.println("[EE] 写入命名管道失败: " + pipeException.getMessage());
        }
    }
}
