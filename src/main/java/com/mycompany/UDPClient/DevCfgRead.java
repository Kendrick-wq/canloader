package com.mycompany.UDPClient;

import com.google.gson.Gson;
import com.mycompany.canloader.Log;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.List;

/**
 * 该类用于读取 /ssd/bms/config/dyn_configs.json 文件，
 * 并提取其中的 bsmu 设备的 IP 和端口信息。
 */
public class DevCfgRead {

    // ======================
    // 第一部分：定义 JSON 对应的数据结构
    // ======================

    /**
     * 用于映射 JSON 最外层对象（包含 "DeviceConfig" 字段）
     */
    public static class FullConfig {
        private DevCfg DeviceConfig; // 对应 JSON 中的 "DeviceConfig": { ... }

        public DevCfg getDeviceConfig() {
            return DeviceConfig;
        }

        public void setDeviceConfig(DevCfg deviceConfig) {
            this.DeviceConfig = deviceConfig;
        }
    }

    /**
     * 用于映射 JSON 中的 "DeviceConfig" -> "bsmu": [ ... ]
     */
    public static class DevCfg {
        private List<BsmuDevice> bsmu;

        public List<BsmuDevice> getBsmu() {
            return bsmu;
        }

        public void setBsmu(List<BsmuDevice> bsmu) {
            this.bsmu = bsmu;
        }

        /**
         * 表示单个 bsmu 设备
         */
        public static class BsmuDevice {
            private String name;
            private Mbtcp mbtcp;

            public String getName() {
                return name;
            }

            public Mbtcp getMbtcp() {
                return mbtcp;
            }

            /**
             * 表示 bsmu 的 mbtcp 通信参数
             */
            public static class Mbtcp {
                private String ip;
                private int port;

                public String getIp() {
                    return ip;
                }

                public int getPort() {
                    return port;
                }
            }
        }
    }

    // ======================
    // 第二部分：读取 JSON 并提取 bsmu 的 IP 和端口
    // ======================

    /**
     * 读取 /ssd/bms/config/dyn_configs.json 文件并打印所有 bsmu 设备的 IP 和端口
     */
    public void readDeviceConfig() {
        String jsonFilePath = "/ssd/bms/config/dyn_configs.json";
        
        Log.getInstance().info("开始读取JSON文件: " + jsonFilePath);

        try (
            FileInputStream fis = new FileInputStream(jsonFilePath);
            InputStreamReader reader = new InputStreamReader(fis, StandardCharsets.UTF_8)
        ) {
            Gson gson = new Gson();

            FullConfig fullConfig = gson.fromJson(reader, FullConfig.class);
            
            if (fullConfig != null) {
                DevCfg deviceConfig = fullConfig.getDeviceConfig();

                if (deviceConfig != null) {
                    List<DevCfg.BsmuDevice> bsmuDevices = deviceConfig.getBsmu();

                    if (bsmuDevices == null || bsmuDevices.isEmpty()) {
                        showMessage("未找到任何 bsmu 设备.");
                        return;
                    }

                    Log.getInstance().info("SHOW_NET_DEVICE_START");
                    Log.getInstance().info("BSMU网口配置信息: ");
                    for (DevCfg.BsmuDevice device : bsmuDevices) {
                        String name = device.getName();
                        DevCfg.BsmuDevice.Mbtcp mbtcp = device.getMbtcp();
                        if (mbtcp != null) {
                            String ip = mbtcp.getIp();
                            int port = mbtcp.getPort();
                            Log.getInstance().info(String.format("设备名称: %s, IP地址: %s, 端口: %d", name, ip, port));
                        } else {
                            Log.getInstance().info(String.format("设备 %s 没有 mbtcp 通信信息", name));
                        }
                    }
                    Log.getInstance().info("SHOW_NET_DEVICE_END");
                } else {
                    // DeviceConfig 为 null
                    showMessage("JSON中存在DeviceConfig字段,但内容为空或未正确映射.");
                }
            } else {
                // FullConfig 为 null
                showMessage("JSON文件解析失败,未获取到FullConfig对象.");
            }
        } catch (Exception e) {
            Log.getInstance().error("读取或解析JSON文件时发生错误:");
            e.printStackTrace();
        }
    }
    
    private void showMessage(String msg) 
    {
        Log.getInstance().warn("Device Config Read: " + msg); // 记录警告日志
    }
}

