package com.mycompany.canloader;

import com.sun.jna.LastErrorException;
import com.sun.jna.Native;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Pattern;

/**
 * Direct Linux SocketCAN transport.
 *
 * <p>This implementation keeps a raw socket open for the lifetime of the
 * loader. It avoids spawning candump/cansend for every frame.</p>
 */
public final class LinuxSocketCanTransport implements CanTransport {
    private static final Pattern VALID_INTERFACE =
            Pattern.compile("[A-Za-z0-9_.:-]{1,15}");
    private static final int CAN_MTU = 16;

    private final String interfaceName;
    private final int bitRate;
    private final boolean configureInterface;
    private final AtomicBoolean running = new AtomicBoolean(false);

    private volatile int socketFd = -1;
    private volatile FrameListener listener;
    private Thread receiveThread;
    private Thread interfaceStateReader;
    private final Object writeLock = new Object();

    public LinuxSocketCanTransport(String interfaceName, int bitRate, boolean configureInterface) {
        if (interfaceName == null || !VALID_INTERFACE.matcher(interfaceName).matches()) {
            throw new IllegalArgumentException("Invalid SocketCAN interface name");
        }
        if (bitRate <= 0) {
            throw new IllegalArgumentException("CAN bitrate must be positive");
        }
        this.interfaceName = interfaceName;
        this.bitRate = bitRate;
        this.configureInterface = configureInterface;
    }

    @Override
    public void start(FrameListener frameListener) throws IOException {
        if (!running.compareAndSet(false, true)) {
            return;
        }
        this.listener = frameListener;

        try {
            ensureInterfaceUp();
            socketFd = SocketCan.INSTANCE.socket(SocketCan.AF_CAN, SocketCan.SOCK_RAW, SocketCan.CAN_RAW);
            if (socketFd < 0) {
                throw new IOException("Unable to open SocketCAN socket");
            }

            SocketCan.Ifreq request = new SocketCan.Ifreq(interfaceName);
            if (SocketCan.INSTANCE.ioctl(socketFd, SocketCan.SIOCGIFINDEX, request) != 0) {
                throw new IOException("CAN interface does not exist: " + interfaceName);
            }

            SocketCan.SockAddrCan address = new SocketCan.SockAddrCan(request.ifr_ifindex);
            if (SocketCan.INSTANCE.bind(socketFd, address, address.size()) != 0) {
                throw new IOException("Unable to bind SocketCAN interface: " + interfaceName);
            }

            receiveThread = new Thread(this::receiveLoop, "socketcan-receiver");
            receiveThread.setDaemon(true);
            receiveThread.start();
        } catch (IOException | LastErrorException exception) {
            running.set(false);
            closeSocket();
            throw asIOException("Failed to start SocketCAN " + interfaceName, exception);
        }
    }

    @Override
    public void send(CanFrame frame) throws IOException {
        if (!running.get() || socketFd < 0) {
            throw new IOException("SocketCAN transport is not open");
        }

        SocketCan.CanFrame nativeFrame = new SocketCan.CanFrame();
        int wireId = frame.getId() | (frame.isExtended() ? SocketCan.CAN_EFF_FLAG : 0);
        if (frame.isRemote()) {
            wireId |= SocketCan.CAN_RTR_FLAG;
        }
        nativeFrame.set(wireId, frame.copyData());

        synchronized (writeLock) {
            try {
                int written = SocketCan.INSTANCE.write(socketFd, nativeFrame, CAN_MTU);
                if (written != CAN_MTU) {
                    throw new IOException("SocketCAN write returned " + written + " bytes");
                }
            } catch (LastErrorException exception) {
                throw asIOException("SocketCAN write failed", exception);
            }
        }
    }

    @Override
    public boolean isOpen() {
        return running.get() && socketFd >= 0;
    }

    @Override
    public String name() {
        return "socketcan:" + interfaceName;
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
        while (running.get() && socketFd >= 0) {
            SocketCan.CanFrame nativeFrame = new SocketCan.CanFrame();
            try {
                int bytesRead = SocketCan.INSTANCE.read(socketFd, nativeFrame, CAN_MTU);
                if (bytesRead < 0) {
                    if (running.get()) {
                        throw new IOException("SocketCAN read failed");
                    }
                    break;
                }
                if (bytesRead != CAN_MTU) {
                    continue;
                }

                nativeFrame.read();
                int wireId = nativeFrame.can_id;
                boolean extended = (wireId & SocketCan.CAN_EFF_FLAG) != 0;
                boolean remote = (wireId & SocketCan.CAN_RTR_FLAG) != 0;
                int idMask = extended ? CanFrame.EXTENDED_ID_MASK : CanFrame.STANDARD_ID_MASK;
                int id = wireId & idMask;
                int dlc = nativeFrame.can_dlc & 0xFF;
                if (dlc < 0 || dlc > CanFrame.MAX_DATA_LENGTH) {
                    continue;
                }

                byte[] data = Arrays.copyOf(nativeFrame.data, dlc);
                currentListener.onFrame(new CanFrame(id, extended, remote, data));
            } catch (IOException exception) {
                if (running.get() && currentListener != null) {
                    currentListener.onError("SocketCAN receive failed", exception);
                }
                break;
            } catch (LastErrorException exception) {
                if (running.get() && currentListener != null) {
                    currentListener.onError("SocketCAN receive failed", exception);
                }
                break;
            } catch (RuntimeException exception) {
                if (currentListener != null) {
                    currentListener.onError("SocketCAN receive processing failed", exception);
                }
            }
        }

        if (running.getAndSet(false) && currentListener != null) {
            currentListener.onError("SocketCAN receiver stopped unexpectedly", null);
        }
        closeSocket();
    }

    private void ensureInterfaceUp() throws IOException {
        if (!configureInterface) {
            return;
        }

        ProcessBuilder query = new ProcessBuilder("ip", "link", "show", interfaceName);
        Process process = query.start();
        StringBuilder output = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                output.append(line).append('\n');
            }
        }

        int exitCode;
        try {
            exitCode = process.waitFor();
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new IOException("Interrupted while checking CAN interface", exception);
        }

        if (exitCode != 0) {
            throw new IOException("CAN interface does not exist: " + interfaceName);
        }
        if (output.toString().contains("state UP")) {
            return;
        }

        ProcessBuilder configure = new ProcessBuilder(
                "sudo", "-n", "ip", "link", "set", interfaceName,
                "up", "type", "can", "bitrate", Integer.toString(bitRate));
        configure.redirectErrorStream(true);
        Process configureProcess = configure.start();
        StringBuilder configureOutput = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(configureProcess.getInputStream(), StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                configureOutput.append(line).append('\n');
            }
        }

        try {
            exitCode = configureProcess.waitFor();
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new IOException("Interrupted while configuring CAN interface", exception);
        }
        if (exitCode != 0) {
            throw new IOException("Unable to configure CAN interface: " + configureOutput.toString().trim());
        }
    }

    private void closeSocket() {
        int fd = socketFd;
        socketFd = -1;
        if (fd >= 0) {
            try {
                SocketCan.INSTANCE.close(fd);
            } catch (LastErrorException ignored) {
                // The transport is already being closed.
            }
        }
    }

    private static IOException asIOException(String message, Exception cause) {
        if (cause instanceof IOException) {
            return (IOException) cause;
        }
        return new IOException(message + ": " + cause.getMessage(), cause);
    }
}
