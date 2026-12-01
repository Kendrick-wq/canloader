package com.mycompany.canloader;

import java.io.IOException;

/**
 * Transport boundary between the loader protocol and the physical CAN adapter.
 */
public interface CanTransport extends AutoCloseable {
    void start(FrameListener listener) throws IOException;

    void send(CanFrame frame) throws IOException;

    boolean isOpen();

    String name();

    @Override
    void close();

    interface FrameListener {
        void onFrame(CanFrame frame);

        void onError(String message, Throwable cause);
    }
}
