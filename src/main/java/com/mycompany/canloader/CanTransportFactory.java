package com.mycompany.canloader;

/**
 * Creates the configured CAN backend without leaking transport selection into
 * the loader protocol code.
 */
public final class CanTransportFactory {
    private CanTransportFactory() {
    }

    public static CanTransport create() {
        String backend = setting("canloader.transport", "CANLOADER_TRANSPORT", "socketcan")
                .trim()
                .toLowerCase();

        switch (backend) {
            case "socketcan":
                String interfaceName = setting(
                        "canloader.socketcan.interface", "CANLOADER_CAN_INTERFACE", "can1");
                int bitRate = integerSetting(
                        "canloader.socketcan.bitrate", "CANLOADER_CAN_BITRATE", 500000);
                boolean configure = booleanSetting(
                        "canloader.socketcan.configure", "CANLOADER_CAN_CONFIGURE", true);
                return new LinuxSocketCanTransport(interfaceName, bitRate, configure);
            case "plc":
            case "plc-gateway":
                String host = setting(
                        "canloader.plc.host", "CANLOADER_PLC_HOST", "127.0.0.1");
                int port = integerSetting(
                        "canloader.plc.port", "CANLOADER_PLC_PORT", 40500);
                int timeout = integerSetting(
                        "canloader.plc.timeout.ms", "CANLOADER_PLC_TIMEOUT_MS", 3000);
                return new PlcGatewayTransport(host, port, timeout);
            default:
                throw new IllegalArgumentException("Unknown CAN transport: " + backend);
        }
    }

    static String setting(String property, String environment, String defaultValue) {
        String value = System.getProperty(property);
        if (value == null || value.trim().isEmpty()) {
            value = System.getenv(environment);
        }
        return value == null || value.trim().isEmpty() ? defaultValue : value;
    }

    private static int integerSetting(String property, String environment, int defaultValue) {
        String value = setting(property, environment, Integer.toString(defaultValue));
        try {
            return Integer.parseInt(value);
        } catch (NumberFormatException exception) {
            throw new IllegalArgumentException("Invalid integer setting for " + property + ": " + value);
        }
    }

    private static boolean booleanSetting(
            String property, String environment, boolean defaultValue) {
        String value = setting(property, environment, Boolean.toString(defaultValue));
        return Boolean.parseBoolean(value);
    }
}
