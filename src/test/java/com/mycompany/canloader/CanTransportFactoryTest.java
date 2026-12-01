package com.mycompany.canloader;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class CanTransportFactoryTest {
    @AfterEach
    void clearProperties() {
        System.clearProperty("canloader.transport");
        System.clearProperty("canloader.plc.host");
        System.clearProperty("canloader.plc.port");
        System.clearProperty("canloader.plc.timeout.ms");
    }

    @Test
    void createsPlcGatewayFromSystemProperties() {
        System.setProperty("canloader.transport", "plc-gateway");
        System.setProperty("canloader.plc.host", "127.0.0.1");
        System.setProperty("canloader.plc.port", "40500");
        System.setProperty("canloader.plc.timeout.ms", "1500");

        CanTransport transport = CanTransportFactory.create();

        assertEquals("plc-gateway:127.0.0.1:40500", transport.name());
        assertTrue(!transport.isOpen());
    }
}
