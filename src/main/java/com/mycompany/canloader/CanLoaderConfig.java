package com.mycompany.canloader;

import java.nio.file.Path;
import java.nio.file.Paths;

/**
 * Runtime paths and deployment defaults that differ between the existing
 * gateway host and a PLC installation.
 */
public final class CanLoaderConfig {
    private CanLoaderConfig() {
    }

    public static String storageBaseDir() {
        return setting("canloader.storage.dir", "CANLOADER_STORAGE_DIR", "/ssd/ota/OTA_File");
    }

    public static String firmwareFile() {
        String configured = setting("canloader.firmware.file", "CANLOADER_FIRMWARE_FILE", "");
        if (!configured.isEmpty()) {
            return configured;
        }
        return Paths.get(storageBaseDir(), "otafile", "S3G_BCMU_Release.hex").toString();
    }

    public static Path pipePath() {
        return Paths.get(storageBaseDir()).getParent().resolve("OTA_Process").resolve("ota_pipe");
    }

    private static String setting(String property, String environment, String defaultValue) {
        String value = System.getProperty(property);
        if (value == null || value.trim().isEmpty()) {
            value = System.getenv(environment);
        }
        return value == null || value.trim().isEmpty() ? defaultValue : value;
    }
}
