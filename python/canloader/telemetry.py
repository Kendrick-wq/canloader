"""Read BCMU telemetry from the PLC CAN history and stream batches over SSH."""

import json
import logging
import os
import time

from .models import CanFrame
from .telemetry_cache import DeltaStream, OVERVIEW_MAINS, TELEMETRY_STALE_SECONDS, telemetry_key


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


def collect_adsc_reply(can, address, total_cells):
    """Collect both ADSC banks in one bounded query, alongside incidental CVOW."""
    if not 0 < total_cells <= 2 * ADSC_BANK_SIZE:
        raise ValueError(f"BCMU 电芯总数 {total_cells} 超出 ADSC 两个索引可查询的范围。")
    expected = {160: set(range(min(total_cells, ADSC_BANK_SIZE))),
                161: set(range(max(0, total_cells - ADSC_BANK_SIZE)))}
    received = {index: set() for index in expected}
    attempts_by_index = dict.fromkeys(expected, 0)
    frames = {}
    deadline = time.monotonic() + 50
    attempts = 0
    can.drain_frames()

    while attempts < 5 and time.monotonic() < deadline:
        pending = [index for index in expected if expected[index] - received[index]]
        if not pending:
            break
        main = min(pending, key=attempts_by_index.get)
        missing = expected[main] - received[main]
        first_missing = min(missing)
        length = max(missing) - first_missing + 1
        if attempts_by_index[main]:
            length = min(length, 126)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        attempts += 1
        attempts_by_index[main] += 1
        can.send(query_frame(main, first_missing, length, address), timeout=min(3, remaining))
        idle_until = time.monotonic() + 8
        while (remaining := min(deadline, idle_until) - time.monotonic()) > 0:
            frame = can.wait_for_frame(remaining)
            if frame is None:
                break
            key = telemetry_key(frame.can_id, frame.data) if frame.extended and not frame.remote else None
            if not key or key[0] != address or key[1] not in (160, 161, 162):
                continue
            _, index, first, count = key
            if len(frame.data) < 2 + 2 * count:
                continue
            if index in expected:
                indices = expected[index].intersection(range(first, first + count))
                if not indices:
                    continue
                received[index].update(indices)
            frames.pop(key, None)
            frames[key] = [frame.can_id, frame.data.hex()]
            if index == main:
                idle_until = time.monotonic() + (1 if received[main] == expected[main] else 5)
            elif index == 162 and received[main] == expected[main]:
                idle_until = time.monotonic() + 1

    missing_by_main = {index: sorted(expected[index] - received[index]) for index in expected}
    missing = [sub + (index - 160) * ADSC_BANK_SIZE
               for index, subs in missing_by_main.items() for sub in subs]
    return {
        "frames": [frame for key, frame in frames.items() if not missing or key[1] == 162],
        "missing": missing,
        "banks": {index: {"expected": len(expected[index]), "received": len(received[index])} for index in expected},
        "cvowFrames": sum(key[1] == 162 for key in frames),
        "attempts": attempts,
    }


def main():
    from .plc_gds import CLUSTER_VIEW, OVERVIEW_VIEW, PlcGdsCan, PlcGdsError

    can = PlcGdsCan(logging.getLogger(__name__),
                    socket_path=os.environ.get("CANLOADER_GDS_SOCKET", "/run/plcnext/grpc.sock"),
                    prefix=os.environ.get("CANLOADER_PLC_PREFIX", "Arp.Plc.Eclr/main12."))
    stream = DeltaStream()
    address = int(os.environ["CANLOADER_VIEW_CLUSTER"]) if CLUSTER_VIEW and "CANLOADER_VIEW_CLUSTER" in os.environ else None
    started = time.monotonic()
    first = True
    overview_deadline = started
    def select_cluster(cluster):
        before = can.receive_diagnostics()
        can.begin_param_filter(cluster, live=True)
        confirmed = time.monotonic()
        can.drain_frames()
        print(json.dumps({"ready": True, "frames": [], "filter": {
            "cluster": cluster, "confirmed_ms": round((confirmed - started) * 1000),
            "before": before, "confirmed": can.receive_diagnostics(),
        }}), flush=True)

    try:
        can.start()
        if address is not None:
            stream.view_cluster = address
            select_cluster(address)
        while stream.tick(can.status.rx_ready and not can.status.rx_bus_off):
            if OVERVIEW_VIEW and address is not None and stream.view_cluster != address:
                address = stream.view_cluster
                started = time.monotonic()
                can.end_param_filter()
                # Preserve warm overview values but discard details from the old cluster.
                for key in list(stream.cache):
                    if key[1] not in OVERVIEW_MAINS:
                        del stream.cache[key]
                select_cluster(address)
                first = True
            can.renew_param_filter()
            now = time.monotonic()
            if OVERVIEW_VIEW and address is not None and now >= overview_deadline:
                # Republish fresh overview frames even when their values stay constant.
                overview = [[can_id, data.hex(), max(0, now - seen)] for key, ((can_id, data), _, seen) in stream.cache.items()
                            if key[1] in OVERVIEW_MAINS and now - seen < TELEMETRY_STALE_SECONDS]
                print(json.dumps({"ready": True, "frames": [], "overview": overview}), flush=True)
                overview_deadline = now + 1
            frame = can.wait_for_frame(0.1 if OVERVIEW_VIEW else 0.2)
            if frame and frame.extended and not frame.remote:
                if address is not None:
                    key = telemetry_key(frame.can_id, frame.data)
                    if key is None or (key[0] != address and not (OVERVIEW_VIEW and key[1] in OVERVIEW_MAINS)):
                        continue
                stream.put(frame.can_id, frame.data)
                if address is not None and first and (address == 0 or key[0] == address):
                    first = False
                    now = time.monotonic()
                    batch = stream.batch(now, True)
                    batch["first_frame"] = {"cluster": address, "ms": round((now - started) * 1000),
                                            "rx": can.receive_diagnostics()}
                    print(json.dumps(batch), flush=True)
                    stream.deadline = now + stream.interval
    except BrokenPipeError:
        pass
    except PlcGdsError as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
    finally:
        try:
            can.end_param_filter()
        finally:
            can.close()


if __name__ == "__main__":
    main()
