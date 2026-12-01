package com.mycompany.canloader;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketException;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * TCP transport backed by a PLC-side bridge that owns AXL_CAN_COMM.
 */
public final class PlcGatewayTransport implements CanTransport {
    private final String host;
    private final int port;
    private final int connectTimeoutMillis;
    private final AtomicBoolean running = new AtomicBoolean(false);
    private final Object writeLock = new Object();

    private volatile Socket socket;
    private volatile DataOutputStream output;
    private volatile FrameListener listener;
    private Thread receiveThread;

    public PlcGatewayTransport(String host, int port, int connectTimeoutMillis) {
        if (host == null || host.trim().isEmpty()) {
            throw new IllegalArgumentException("PLC gateway host must not be empty");
        }
        if (port <= 0 || port > 65535) {
            throw new IllegalArgumentException("PLC gateway port is invalid");
        }
        if (connectTimeoutMillis <= 0) {
            throw new IllegalArgumentException("PLC gateway timeout must be positive");
        }
        this.host = host.trim();
        this.port = port;
        this.connectTimeoutMillis = connectTimeoutMillis;
    }

    @Override
    public void start(FrameListener frameListener) throws IOException {
        if (!running.compareAndSet(false, true)) {
            return;
        }
        this.listener = frameListener;

        Socket newSocket = new Socket();
        try {
            newSocket.connect(new InetSocketAddress(host, port), connectTimeoutMillis);
            newSocket.setTcpNoDelay(true);
            socket = newSocket;
            output = new DataOutputStream(newSocket.getOutputStream());

            receiveThread = new Thread(this::receiveLoop, "plc-can-gateway-receiver");
            receiveThread.setDaemon(true);
            receiveThread.start();
        } catch (IOException exception) {
            running.set(false);
            closeSocket();
            throw new IOException("Unable to connect to PLC CAN gateway "
                    + host + ":" + port, exception);
        }
    }

    @Override
    public void send(CanFrame frame) throws IOException {
        if (!running.get() || socket == null) {
            throw new IOException("PLC CAN gateway is not connected");
        }

        byte[] payload = PlcGatewayCodec.encode(PlcGatewayCodec.TYPE_TX, frame);
        synchronized (writeLock) {
            try {
                output.write(payload);
                output.flush();
            } catch (IOException exception) {
                failConnection("PLC CAN gateway write failed", exception);
                throw exception;
            }
        }
    }

    @Override
    public boolean isOpen() {
        Socket current = socket;
        return running.get() && current != null && current.isConnected() && !current.isClosed();
    }

    @Override
    public String name() {
        return "plc-gateway:" + host + ":" + port;
    }

    @Override
    public void close() {
        running.set(false);
        closeSocket();

        Thread receiver = receiveThread;
        if (receiver != null && receiver != Thread.currentThread()) {
            try {
                receiver.join(500);
            } catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private void receiveLoop() {
        FrameListener currentListener = listener;
        byte[] payload = new byte[PlcGatewayCodec.FRAME_SIZE];

        try (DataInputStream input = new DataInputStream(socket.getInputStream())) {
            while (running.get()) {
                input.readFully(payload);
                PlcGatewayCodec.DecodedFrame decoded = PlcGatewayCodec.decode(payload);
                if (decoded.getType() == PlcGatewayCodec.TYPE_RX) {
                    currentListener.onFrame(decoded.getFrame());
                }
            }
        } catch (EOFException exception) {
            failConnection("PLC CAN gateway closed the connection", exception);
        } catch (SocketException exception) {
            if (running.get()) {
                failConnection("PLC CAN gateway socket failed", exception);
            }
        } catch (IOException | RuntimeException exception) {
            if (running.get()) {
                failConnection("PLC CAN gateway receive failed", exception);
            }
        }
    }

    private void failConnection(String message, Throwable cause) {
        running.set(false);
        closeSocket();
        FrameListener currentListener = listener;
        if (currentListener != null) {
            currentListener.onError(message, cause);
        }
    }

    private void closeSocket() {
        Socket current = socket;
        socket = null;
        output = null;
        if (current != null) {
            try {
                current.close();
            } catch (IOException ignored) {
                // Closing is best effort.
            }
        }
    }
}
