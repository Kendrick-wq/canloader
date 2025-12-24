package com.mycompany.UDPClient;

import com.mycompany.canloader.Log;
import java.util.regex.*;

public class DeviceInfoParser {

    /**
     * 从一行 INFO 设备信息中解析出 TcpDevInfo 对象
     * @param line 如:设备名称: bsmu0, IP地址: 198.120.1.110, 端口: 502
     * @return TcpDevInfo 对象，如果解析失败返回 null
     */
    public static TcpDevInfo parseDeviceInfoLine(String line) {
        if (line == null || line.trim().isEmpty()) {
            Log.getInstance().warn("输入文本为空");
            return null;
        }

        // 正则表达式:匹配 "设备名称: xxx, IP地址: yyy, 端口: zzz"
        Pattern pattern = Pattern.compile(
            "设备名称:\\s*(\\w+),\\s*IP地址:\\s*([0-9.]+),\\s*端口:\\s*(\\d+)"
        );
        Matcher matcher = pattern.matcher(line);

        if (matcher.find()) {
            String ip = matcher.group(2).trim();
            String portStr = matcher.group(3).trim();
            try {
                int port = Integer.parseInt(portStr);
                return new TcpDevInfo(ip, port);
            } catch (NumberFormatException e) {
                Log.getInstance().error("端口不是数字: " + portStr + "，行: " + line);
            }
        }
//        else 
//        {
//            Log.getInstance().warn("未匹配到设备信息格式: " + line);
//        }
        return null;
    }
}