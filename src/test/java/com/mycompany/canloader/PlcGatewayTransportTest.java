package com.mycompany.canloader;

import org.junit.jupiter.api.Test;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

class PlcGatewayTransportTest {
    @Test
    void exchangesFramesWithGateway() throws Exception {
        assumeTrue(loopbackBindAvailable(), "Loopback sockets are disabled in this environment");

        final ServerSocket server = new ServerSocket(0, 1, InetAddress.getLoopbackAddress());
        final CountDownLatch receivedByGateway = new CountDownLatch(1);
        final CountDownLatch receivedByLoader = new CountDownLatch(1);
        final CountDownLatch allowGatewayClose = new CountDownLatch(1);
        final AtomicReference<Throwable> serverFailure = new AtomicReference<>();
        final AtomicReference<CanFrame> txFrame = new AtomicReference<>();
        final AtomicReference<CanFrame> rxFrame = new AtomicReference<>();

        Thread gateway = new Thread(() -> {
            try (Socket socket = server.accept()) {
                socket.setSoTimeout(3000);
                DataInputStream input = new DataInputStream(socket.getInputStream());
                DataOutputStream output = new DataOutputStream(socket.getOutputStream());

                byte[] payload = new byte[PlcGatewayCodec.FRAME_SIZE];
                input.readFully(payload);
                PlcGatewayCodec.DecodedFrame decoded = PlcGatewayCodec.decode(payload);
                txFrame.set(decoded.getFrame());
                receivedByGateway.countDown();

                CanFrame response = new CanFrame(
                        0x09E6FFFF,
                        true,
                        false,
                        new byte[]{8, 7, 6, 5, 4, 3, 2, 1});
                output.write(PlcGatewayCodec.encode(PlcGatewayCodec.TYPE_RX, response));
                output.flush();
                allowGatewayClose.await(3, TimeUnit.SECONDS);
            } catch (Throwable throwable) {
                serverFailure.set(throwable);
            }
        }, "plc-gateway-test-server");
        gateway.start();

        PlcGatewayTransport transport = new PlcGatewayTransport(
                InetAddress.getLoopbackAddress().getHostAddress(),
                server.getLocalPort(),
                3000);
        try {
            transport.start(new CanTransport.FrameListener() {
                @Override
                public void onFrame(CanFrame frame) {
                    rxFrame.set(frame);
                    receivedByLoader.countDown();
                }

                @Override
                public void onError(String message, Throwable cause) {
                    serverFailure.compareAndSet(null, cause == null
                            ? new AssertionError(message)
                            : cause);
                }
            });

            transport.send(new CanFrame(0x123, false, false, new byte[]{1, 2, 3, 4}));

            assertTrue(receivedByGateway.await(3, TimeUnit.SECONDS));
            assertTrue(receivedByLoader.await(3, TimeUnit.SECONDS));
            assertEquals(null, serverFailure.get());

            assertEquals(0x123, txFrame.get().getId());
            assertArrayEquals(new byte[]{1, 2, 3, 4}, txFrame.get().copyData());
            assertEquals(0x09E6FFFF, rxFrame.get().getId());
            assertArrayEquals(
                    new byte[]{8, 7, 6, 5, 4, 3, 2, 1},
                    rxFrame.get().copyData());
        } finally {
            allowGatewayClose.countDown();
            transport.close();
            server.close();
            gateway.join(1000);
        }
    }

    private static boolean loopbackBindAvailable() {
        try (ServerSocket ignored = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            return true;
        } catch (Exception exception) {
            return false;
        }
    }
}
