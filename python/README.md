# Python CAN Loader

This is the PLCnext-native replacement for the Java CAN path. It talks to
`Arp.Plc.Eclr/main12` directly through the local PLCnext GDS socket, so the
controller does not need a Java runtime or a separate TCP gateway.

## Runtime

- Python 3.10 or newer
- `grpcio==1.71.2`
- `protobuf==5.29.5`
- PLCnext Python gRPC stubs

On the current AXCF 3152 these dependencies are already available in
`/opt/plcnext/canlog/deps`.

Run firmware upgrades only in the approved maintenance window and on the
intended 500 kbps BMS bus. `--check` and `--dry-run` are non-transmitting
diagnostic modes.

## Usage

```sh
./scripts/run-canloader-python.sh --check

./scripts/run-canloader-python.sh \
  --firmware /opt/plcnext/data/canloader/otafile/S3G_BCMU_Release.hex \
  --net 0
```

Parse a firmware file without accessing the PLC:

```sh
./scripts/run-canloader-python.sh \
  --firmware /path/to/S3G_BCMU_Release.hex \
  --dry-run
```

The implementation follows the PLC transaction contract:

1. Wait for `CanTxReady`.
2. Write all `CanTxFrame` fields.
3. Submit the next sequence through `CanTxSubmitSequence`.
4. Keep the frame unchanged until `CanTxResultSequence` confirms it.
5. Never replay an uncertain frame automatically.

Received frames are read from the task-consistent `CanRxHistory` snapshot.
The loader follows `CanRxCount` and `CanRxLastIndex` and validates every
snapshot sequence.

## Tests

```sh
PYTHONPATH=python python3 -m unittest discover -s python/tests -v
```
