# PLCnext CAN Integration

## Native Python path

The supported PLCnext deployment is the standalone Python loader under
`python/canloader`. It calls PLCnext GDS directly over
`/run/plcnext/grpc.sock`; no JVM and no TCP gateway are required.

```sh
./scripts/run-canloader-python.sh --check
./scripts/run-canloader-python.sh \
  --firmware /opt/plcnext/data/canloader/otafile/S3G_BCMU_Release.hex
```

The Python transport follows `CanRxHistory`, `CanRxCount` and
`CanRxLastIndex` for receive. Control frames use the single-frame handshake.
Firmware section data uses the PLC-owned batch interface. See
[the PLC interface](../plc-can-rx/README.md).

## Runtime configuration

| Variable | Default |
| --- | --- |
| `CANLOADER_STORAGE_DIR` | `/opt/plcnext/data/canloader` |
| `CANLOADER_GDS_SOCKET` | `/run/plcnext/grpc.sock` |
| `CANLOADER_PLC_PREFIX` | `Arp.Plc.Eclr/main12.` |
| `CANLOADER_DEPS` | `/opt/plcnext/canlog/deps` |

The Python program has no Java or Maven dependency. It reads firmware from
`--firmware` and writes `canloader.log` under `--storage-dir`.

## PLC-side contract

The PLC task must expose:

- receive status and history through `CanRxReady`, `CanRxDiag`,
  `CanRxCount`, `CanRxLastIndex`, `CanRxHistory`, `CanRxOverrun` and
  `CanRxBusOff`;
- transmit handshake through `CanTxFrame`, `CanTxSubmitSequence`,
  `CanTxReady`, `CanTxAcceptedSequence`, `CanTxResultSequence`,
  `CanTxResult` and `CanTxFault`;
- batch input and result through `CanBatchPayload`, `CanBatchCount`,
  `CanBatchSubmitSequence`, `CanBatchReady`, `CanBatchBusy`,
  `CanBatchAcceptedSequence`, `CanBatchResultSequence`, `CanBatchResult`
  and `CanBatchHandoffCount`.

The PLC implementation is included in `plc-can-rx/CanReceive.st`.
