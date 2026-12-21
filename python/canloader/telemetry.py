"""Read BCMU telemetry from the PLC CAN history and stream batches over SSH."""

import json
import logging
import os
import time

from .models import CanFrame
from .telemetry_cache import DeltaStream, telemetry_key


FIRST_ADDRESS = 0x50
LAST_ADDRESS = 0x58
ADSC_BANK_SIZE = 252
ADSC_INDICES = (160, 161)
CELL_CONFIGURATION_INDEX = 100
CELL_LAYOUT_SUBINDEX = 9
CELL_LAYOUT_LENGTH = 3


def query_frame(main, start, length, address):
    can_id = (8 << 25) | (0xFF << 16) | (address << 8) | main
    return CanFrame(can_id, bytes((0, start, length)), extended=True)


def adsc_query_length(main, start, requested, cell_count):
    first_cell = 0 if main == 160 else ADSC_BANK_SIZE
    length = min(requested, ADSC_BANK_SIZE - start, cell_count - first_cell - start)
    if length <= 0:
        raise ValueError(f"BCMU 配置了 {cell_count} 节电芯，主索引 {main} 的所选范围没有电芯。")
    return length


def read_configured_cell_layout(can, address):
    can.drain_frames()
    can.send(query_frame(CELL_CONFIGURATION_INDEX, CELL_LAYOUT_SUBINDEX, CELL_LAYOUT_LENGTH, address), timeout=3)
    reply = (address, CELL_CONFIGURATION_INDEX, CELL_LAYOUT_SUBINDEX, CELL_LAYOUT_LENGTH)
    deadline = time.monotonic() + 3
    while (remaining := deadline - time.monotonic()) > 0:
        frame = can.wait_for_frame(remaining)
        if frame is None:
            break
        if (frame.extended and not frame.remote and (frame.can_id >> 25) & 0xF == 9
                and len(frame.data) == 8 and telemetry_key(frame.can_id, frame.data) == reply):
            cells_per_bmu = int.from_bytes(frame.data[2:4], "little")
            total_cells = int.from_bytes(frame.data[6:8], "little")
            return cells_per_bmu, total_cells
    raise TimeoutError("BCMU 未返回电芯配置（主索引 100，子索引 9–11）。")


def main():
    from .plc_gds import PlcGdsCan, PlcGdsError

    can = PlcGdsCan(logging.getLogger(__name__),
                    socket_path=os.environ.get("CANLOADER_GDS_SOCKET", "/run/plcnext/grpc.sock"),
                    prefix=os.environ.get("CANLOADER_PLC_PREFIX", "Arp.Plc.Eclr/main12."))
    stream = DeltaStream()
    try:
        can.start()
        while stream.tick(can.status.rx_ready and not can.status.rx_bus_off):
            frame = can.wait_for_frame(0.2)
            if frame and frame.extended and not frame.remote:
                stream.put(frame.can_id, frame.data)
    except BrokenPipeError:
        pass
    except PlcGdsError as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
    finally:
        can.close()


if __name__ == "__main__":
    main()
