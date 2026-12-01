package com.mycompany.canloader;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class CanFrameTest {
    @Test
    void infersExtendedFramesFromTheIdentifier() {
        CanFrame standard = CanFrame.data(0x7FF, new byte[8]);
        CanFrame extended = CanFrame.data(0x09E6FFFF, new byte[8]);

        assertEquals(false, standard.isExtended());
        assertTrue(extended.isExtended());
    }

    @Test
    void copiesPayloadToKeepFramesImmutable() {
        byte[] source = new byte[]{1, 2, 3, 4, 5, 6, 7, 8};
        CanFrame frame = CanFrame.data(0x123, source);
        source[0] = 99;

        assertArrayEquals(new byte[]{1, 2, 3, 4, 5, 6, 7, 8}, frame.copyData());
    }

    @Test
    void rejectsInvalidIdentifiersAndPayloadSizes() {
        assertThrows(IllegalArgumentException.class,
                () -> new CanFrame(0x800, false, false, new byte[1]));
        assertThrows(IllegalArgumentException.class,
                () -> CanFrame.data(0x123, new byte[9]));
    }
}
