"""Read BCMU telemetry from the PLC CAN history and stream batches over SSH."""

import json
import logging
import os
import time


FIRST_ADDRESS = 0x50
LAST_ADDRESS = 0x58


def telemetry_key(can_id, payload):
    address = (can_id >> 16) & 0xFF
    if not FIRST_ADDRESS <= address <= LAST_ADDRESS or (can_id >> 8) & 0xFF != 0xFF:
        return None
    if not 3 <= len(payload) <= 8:
        return None
    count = payload[0] & 7
    if not 0 < count <= len(payload) - 2:
        return None
    return address, can_id & 0xFF, payload[1], count


def main():
    from .plc_gds import PlcGdsCan, PlcGdsError

    can = PlcGdsCan(logging.getLogger(__name__),
                    socket_path=os.environ.get("CANLOADER_GDS_SOCKET", "/run/plcnext/grpc.sock"),
                    prefix=os.environ.get("CANLOADER_PLC_PREFIX", "Arp.Plc.Eclr/main12."))
    pending = {}
    try:
        can.start()
        deadline = time.monotonic() + 1
        while True:
            frame = can.wait_for_frame(max(0, deadline - time.monotonic()))
            if frame and frame.extended and not frame.remote:
                key = telemetry_key(frame.can_id, frame.data)
                if key is not None:
                    pending.pop(key, None)
                    pending[key] = [frame.can_id, frame.data.hex()]
            if time.monotonic() >= deadline:
                print(json.dumps({"frames": list(pending.values()),
                                  "ready": can.status.rx_ready and not can.status.rx_bus_off},
                                 separators=(",", ":")), flush=True)
                pending.clear()
                deadline = time.monotonic() + 1
    except BrokenPipeError:
        pass
    except PlcGdsError as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
    finally:
        can.close()


if __name__ == "__main__":
    main()
