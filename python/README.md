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

On the PLC, keep one `.hex`, `.s19`, or `.glo` firmware file in
`/opt/canloader`, alongside the `canloader` entry script and its `python/`
directory. The launcher picks the firmware from the working directory and
stops if it finds zero or multiple candidates.

```sh
cd /opt/canloader
python3 canloader --check
python3 canloader --dry-run
python3 canloader
```

The first command with `--check` checks PLC CAN readiness. `--dry-run`
parses the local firmware. The command without a flag starts the upgrade.
All modes print to the console. Diagnostic modes append to `canloader.log`.
The working directory retains logs for the two most recent upgrade attempts,
named `upgrade-YYYY-MM-DD_HH-MM-SS.log` using the PLC local start time.
Upgrade logs include the
firmware name, device addresses and versions reported over CAN, and progress
with cumulative retries and elapsed time. Per-section addresses and lengths
are printed only by `--dry-run`.

The repository wrapper also accepts explicit loader options.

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

Control frames use the single-frame handshake. Section data uses the PLC's
batch interface. The loader stages up to 208 frames in `CanBatchPayload` and
`CanBatchCount`, commits with `CanBatchSubmitSequence`, and checks the completed
sequence and module handoff count. An uncertain batch blocks further sending
in that invocation. See the [PLC interface](../plc-can-rx/README.md).

Received frames are read from the task-consistent `CanRxHistory` snapshot.
The loader follows `CanRxCount` and `CanRxLastIndex` and validates every
snapshot sequence.

## Tests

```sh
PYTHONPATH=python python3 -m unittest discover -s python/tests -v
```
