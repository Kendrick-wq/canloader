package com.mycompany.canloader;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class SocketCanLayoutTest {
    @Test
    void nativeStructuresMatchTheSupportedX8664Layout() {
        assertEquals(16, new SocketCan.CanFrame().size());
        assertEquals(24, new SocketCan.SockAddrCan(0).size());
        assertEquals(40, new SocketCan.Ifreq("can0").size());
    }
}
