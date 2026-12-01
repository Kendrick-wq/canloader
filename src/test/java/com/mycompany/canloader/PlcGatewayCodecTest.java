package com.mycompany.canloader;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PlcGatewayCodecTest {
    @Test
    void roundTripsExtendedFrame() {
        CanFrame frame = new CanFrame(
                0x09E6FFFF,
                true,
                false,
                new byte[]{1, 2, 3, 4, 5, 6, 7, 8});

        byte[] encoded = PlcGatewayCodec.encode(PlcGatewayCodec.TYPE_TX, frame);
        PlcGatewayCodec.DecodedFrame decoded = PlcGatewayCodec.decode(encoded);

        assertEquals(PlcGatewayCodec.TYPE_TX, decoded.getType());
        assertEquals(frame.getId(), decoded.getFrame().getId());
        assertTrue(decoded.getFrame().isExtended());
        assertFalse(decoded.getFrame().isRemote());
        assertArrayEquals(frame.copyData(), decoded.getFrame().copyData());
    }

    @Test
    void roundTripsRemoteStandardFrame() {
        CanFrame frame = new CanFrame(0x321, false, true, new byte[0]);

        PlcGatewayCodec.DecodedFrame decoded =
                PlcGatewayCodec.decode(PlcGatewayCodec.encode(PlcGatewayCodec.TYPE_RX, frame));

        assertEquals(0x321, decoded.getFrame().getId());
        assertFalse(decoded.getFrame().isExtended());
        assertTrue(decoded.getFrame().isRemote());
        assertEquals(0, decoded.getFrame().getDlc());
    }
}
