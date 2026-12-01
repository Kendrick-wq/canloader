package com.mycompany.canloader;

import com.sun.jna.LastErrorException;
import com.sun.jna.Library;
import com.sun.jna.Native;
import com.sun.jna.Structure;

import java.nio.charset.StandardCharsets;

/**
 * Minimal JNA mapping for the Linux classical SocketCAN API.
 */
public interface SocketCan extends Library {
    SocketCan INSTANCE = Native.load("c", SocketCan.class);

    int AF_CAN = 29;
    int SOCK_RAW = 3;
    int CAN_RAW = 1;
    int SIOCGIFINDEX = 0x8933;

    int CAN_EFF_FLAG = 0x80000000;
    int CAN_RTR_FLAG = 0x40000000;

    /**
     * Linux {@code struct ifreq} is 40 bytes on the supported x86_64 target.
     */
    @Structure.FieldOrder({"ifr_name", "ifr_ifindex", "padding"})
    class Ifreq extends Structure {
        public byte[] ifr_name = new byte[16];
        public int ifr_ifindex;
        public byte[] padding = new byte[20];

        public Ifreq(String interfaceName) {
            byte[] encoded = interfaceName.getBytes(StandardCharsets.US_ASCII);
            System.arraycopy(encoded, 0, ifr_name, 0, Math.min(encoded.length, ifr_name.length - 1));
        }
    }

    /**
     * Linux {@code struct sockaddr_can} is 24 bytes on the supported target.
     */
    @Structure.FieldOrder({"can_family", "padding", "can_ifindex", "can_addr"})
    class SockAddrCan extends Structure {
        public short can_family = AF_CAN;
        public short padding;
        public int can_ifindex;
        public byte[] can_addr = new byte[16];

        public SockAddrCan(int interfaceIndex) {
            this.can_ifindex = interfaceIndex;
        }
    }

    /**
     * Linux classical CAN frame ({@code struct can_frame}), 16 bytes.
     */
    @Structure.FieldOrder({"can_id", "can_dlc", "__pad", "__res0", "__res1", "data"})
    class CanFrame extends Structure {
        public int can_id;
        public byte can_dlc;
        public byte __pad;
        public byte __res0;
        public byte __res1;
        public byte[] data = new byte[8];

        public CanFrame() {
        }

        public void set(int wireId, byte[] payload) {
            can_id = wireId;
            can_dlc = (byte) Math.min(payload.length, data.length);
            System.arraycopy(payload, 0, data, 0, can_dlc);
        }

        @Override
        public void read() {
            super.read();
        }
    }

    int socket(int domain, int type, int protocol) throws LastErrorException;

    int bind(int socketFd, Structure address, int addressLength) throws LastErrorException;

    int ioctl(int socketFd, int request, Structure argument) throws LastErrorException;

    int read(int socketFd, Structure buffer, int count) throws LastErrorException;

    int write(int socketFd, Structure buffer, int count) throws LastErrorException;

    int close(int socketFd) throws LastErrorException;
}
