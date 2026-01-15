package com.mycompany.canloader;

import com.sun.jna.*;
// 删除 import com.sun.jna.platform.linux.Errno;
import java.util.Arrays;
import java.util.List;

/**
 * SocketCAN 的 JNA 封装
 * 直接映射 Linux 底层 C 语言结构体和系统调用
 */
public interface SocketCan extends Library {
    SocketCan INSTANCE = Native.load("c", SocketCan.class);

    // --- 常量定义 (Linux /usr/include/linux/can.h & socket.h) ---
    int AF_CAN = 29;
    int PF_CAN = 29;
    int SOCK_RAW = 3;
    int CAN_RAW = 1;
    
    // IOCTL 命令 (SIOCGIFINDEX 获取接口索引)
    int SIOCGIFINDEX = 0x8933;

    // --- 结构体定义 ---

    // 对应 C struct ifreq (用于获取网络接口索引)
    @Structure.FieldOrder({"ifr_name", "ifr_ifindex"})
    class Ifreq extends Structure {
        public byte[] ifr_name = new byte[16]; // IFNAMSIZ
        public int ifr_ifindex;
        
        public Ifreq(String ifName) {
            System.arraycopy(ifName.getBytes(), 0, this.ifr_name, 0, Math.min(ifName.length(), 15));
        }
    }

    // 对应 C struct sockaddr_can (Socket 地址)
    @Structure.FieldOrder({"can_family", "can_ifindex", "can_addr"})
    class SockAddrCan extends Structure {
        public short can_family;
        public int can_ifindex;
        
        // union { struct { canid_t rx_id; canid_t tx_id; } tp; } can_addr;
        // 在 RAW CAN 中通常不关注这个 union 的细节，预留足够的字节即可
        public byte[] can_addr = new byte[8]; 
    }

    // 对应 C struct can_frame (CAN 帧)
    @Structure.FieldOrder({"can_id", "can_dlc", "__pad", "__res0", "__res1", "data"})
    class CanFrame extends Structure {
        public int can_id;      // 32-bit CAN ID + EFF/RTR/ERR flags
        public byte can_dlc;    // 数据长度 (0-8)
        public byte __pad;      // padding
        public byte __res0;     // reserved
        public byte __res1;     // reserved
        public byte[] data = new byte[8]; // 数据 payload

        public CanFrame() {}

        // 设置 ID 和 数据
        public void set(int id, byte[] bytes) {
            this.can_id = id;
            if (bytes != null) {
                this.can_dlc = (byte) Math.min(bytes.length, 8);
                System.arraycopy(bytes, 0, this.data, 0, this.can_dlc);
            } else {
                this.can_dlc = 0;
            }
        }
        
        // JNA 读取内存后同步数据 (用于接收)
        @Override
        public void read() {
            super.read();
        }
    }

    // --- 系统调用函数映射 ---

    int socket(int domain, int type, int protocol);
    int bind(int sockfd, Structure my_addr, int addrlen);
    int ioctl(int fd, int cmd, Structure arg);
    
    // write 和 read 返回 ssize_t，在 64 位系统上是 long，这里用 int 可能截断，但通常返回值不大
    // 严谨做法是用 NativeLong，但为了兼容代码中的 int ret，这里暂用 int 即可
    int write(int fd, Structure buf, int count);
    int read(int fd, Structure buf, int count);
    
    int close(int fd);
    
    // 获取错误描述
    String strerror(int errno);
}