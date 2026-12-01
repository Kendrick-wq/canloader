package com.mycompany.canloader;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/**
 * Compact fixed-width protocol between Canloader and a PLC-side CAN gateway.
 */
public final class PlcGatewayCodec {
    public static final int MAGIC = 0x434C4757; // "CLGW"
    public static final int VERSION = 1;
    public static final int FRAME_SIZE = 20;
    public static final byte TYPE_RX = 1;
    public static final byte TYPE_TX = 2;

    private static final int FLAG_EXTENDED = 1;
    private static final int FLAG_REMOTE = 2;

    private PlcGatewayCodec() {
    }

    public static byte[] encode(byte type, CanFrame frame) {
        byte[] bytes = new byte[FRAME_SIZE];
        ByteBuffer buffer = ByteBuffer.wrap(bytes).order(ByteOrder.BIG_ENDIAN);
        buffer.putInt(MAGIC);
        buffer.put((byte) VERSION);
        buffer.put(type);
        buffer.put((byte) frame.getDlc());
        buffer.put((byte) ((frame.isExtended() ? FLAG_EXTENDED : 0)
                | (frame.isRemote() ? FLAG_REMOTE : 0)));
        buffer.putInt(frame.getId());

        byte[] data = frame.copyData();
        buffer.put(data);
        return bytes;
    }

    public static DecodedFrame decode(byte[] bytes) {
        if (bytes == null || bytes.length != FRAME_SIZE) {
            throw new IllegalArgumentException("Invalid CAN gateway frame length");
        }

        ByteBuffer buffer = ByteBuffer.wrap(bytes).order(ByteOrder.BIG_ENDIAN);
        if (buffer.getInt() != MAGIC) {
            throw new IllegalArgumentException("Invalid CAN gateway magic");
        }
        int version = buffer.get() & 0xFF;
        if (version != VERSION) {
            throw new IllegalArgumentException("Unsupported CAN gateway version: " + version);
        }

        byte type = buffer.get();
        int dlc = buffer.get() & 0xFF;
        int flags = buffer.get() & 0xFF;
        int id = buffer.getInt();
        if (type != TYPE_RX && type != TYPE_TX) {
            throw new IllegalArgumentException("Invalid CAN gateway frame type");
        }
        if (dlc > CanFrame.MAX_DATA_LENGTH) {
            throw new IllegalArgumentException("Invalid CAN gateway DLC: " + dlc);
        }

        byte[] data = new byte[dlc];
        buffer.get(data);
        CanFrame frame = new CanFrame(
                id,
                (flags & FLAG_EXTENDED) != 0,
                (flags & FLAG_REMOTE) != 0,
                data);
        return new DecodedFrame(type, frame);
    }

    public static final class DecodedFrame {
        private final byte type;
        private final CanFrame frame;

        DecodedFrame(byte type, CanFrame frame) {
            this.type = type;
            this.frame = frame;
        }

        public byte getType() {
            return type;
        }

        public CanFrame getFrame() {
            return frame;
        }
    }
}
