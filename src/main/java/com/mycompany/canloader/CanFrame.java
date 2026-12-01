package com.mycompany.canloader;

import java.util.Arrays;

/**
 * Immutable classical CAN frame used by the loader core.
 */
public final class CanFrame {
    public static final int MAX_DATA_LENGTH = 8;
    public static final int STANDARD_ID_MASK = 0x7FF;
    public static final int EXTENDED_ID_MASK = 0x1FFFFFFF;

    private final int id;
    private final boolean extended;
    private final boolean remote;
    private final byte[] data;

    public CanFrame(int id, boolean extended, boolean remote, byte[] sourceData) {
        if (id < 0 || id > (extended ? EXTENDED_ID_MASK : STANDARD_ID_MASK)) {
            throw new IllegalArgumentException("CAN ID is outside the selected frame format");
        }

        byte[] bytes = sourceData == null ? new byte[0] : sourceData;
        if (bytes.length > MAX_DATA_LENGTH) {
            throw new IllegalArgumentException("Classical CAN payload cannot exceed 8 bytes");
        }

        this.id = id;
        this.extended = extended;
        this.remote = remote;
        this.data = Arrays.copyOf(bytes, bytes.length);
    }

    public static CanFrame data(int id, byte[] data) {
        return new CanFrame(id, id > STANDARD_ID_MASK, false, data);
    }

    public int getId() {
        return id;
    }

    public boolean isExtended() {
        return extended;
    }

    public boolean isRemote() {
        return remote;
    }

    public int getDlc() {
        return data.length;
    }

    public byte[] copyData() {
        return Arrays.copyOf(data, data.length);
    }

    public byte getDataByte(int index) {
        return data[index];
    }
}
