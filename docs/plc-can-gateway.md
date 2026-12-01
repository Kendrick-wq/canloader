# PLC CAN Gateway

This branch separates the Canloader upgrade protocol from the physical CAN
backend. The loader can use either:

- `socketcan`: a local Linux SocketCAN interface such as `can1`.
- `plc-gateway`: a compact TCP stream to a PLC-side bridge that owns
  `AXL_CAN_COMM_4`.

The PLC bridge is required because the AXL F IF CAN 1H module is exposed
through PLC process data, not as a Linux `can0`/`can1` network interface.

## Runtime configuration

Configuration can be supplied with Java system properties or environment
variables:

| Java property | Environment variable | Default |
| --- | --- | --- |
| `canloader.transport` | `CANLOADER_TRANSPORT` | `socketcan` |
| `canloader.socketcan.interface` | `CANLOADER_CAN_INTERFACE` | `can1` |
| `canloader.socketcan.bitrate` | `CANLOADER_CAN_BITRATE` | `500000` |
| `canloader.socketcan.configure` | `CANLOADER_CAN_CONFIGURE` | `true` |
| `canloader.plc.host` | `CANLOADER_PLC_HOST` | `127.0.0.1` |
| `canloader.plc.port` | `CANLOADER_PLC_PORT` | `40500` |
| `canloader.plc.timeout.ms` | `CANLOADER_PLC_TIMEOUT_MS` | `3000` |
| `canloader.storage.dir` | `CANLOADER_STORAGE_DIR` | `/ssd/ota/OTA_File` |
| `canloader.firmware.file` | `CANLOADER_FIRMWARE_FILE` | `<storage>/otafile/S3G_BCMU_Release.hex` |

PLC deployment example:

```sh
export CANLOADER_TRANSPORT=plc-gateway
export CANLOADER_PLC_HOST=127.0.0.1
export CANLOADER_PLC_PORT=40500
export CANLOADER_STORAGE_DIR=/opt/plcnext/data/canloader
export CANLOADER_FIRMWARE_FILE=/opt/plcnext/data/canloader/otafile/firmware.hex
java -Xms8m -Xmx64m -XX:+UseSerialGC -jar Canloader-1.5-SNAPSHOT.jar -m can
```

## Gateway protocol

All integers are big-endian. Every frame is exactly 20 bytes:

| Offset | Size | Meaning |
| ---: | ---: | --- |
| 0 | 4 | Magic `CLGW` (`0x434C4757`) |
| 4 | 1 | Protocol version, currently `1` |
| 5 | 1 | Type: `1` PLC-to-loader RX, `2` loader-to-PLC TX |
| 6 | 1 | CAN data length, `0..8` |
| 7 | 1 | Flags: bit 0 extended ID, bit 1 remote frame |
| 8 | 4 | Raw CAN arbitration ID |
| 12 | 8 | Payload, zero-padded when DLC is less than 8 |

The loader reconnects only when `tryOpenCan()` is called again. A gateway
should close the TCP connection on a fatal CAN initialization failure so the
loader can surface a transport error.

## PLC-side responsibilities

The PLC bridge must:

1. Configure the AXL F IF CAN 1H module and match the bus bitrate.
2. Activate `AXL_CAN_COMM_4` and wait for `xActive`, `xError = FALSE`, and
   `wDiagCode = 16#8000`.
3. Enable `xReceive` and forward every unread `arrMessagesReceive` item as
   protocol type `1`.
4. Accept protocol type `2` and place each frame into `arrMessagesSend`.
5. Use fixed-size ring buffers. Do not allocate one object per CAN frame.
6. Keep the bridge on loopback when it runs on the same PLC.

Using loopback avoids exposing an additional CAN-control attack surface. If
the gateway runs on another machine, firewall the port and authenticate the
network link at the PLC edge.
