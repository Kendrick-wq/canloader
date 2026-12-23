"""Read Axioline identity and the existing CAN receive ring over one SSH channel."""

from contextlib import closing
import shlex
import socket
import struct

from h2.connection import H2Connection
from h2.events import DataReceived, StreamEnded, StreamReset, TrailersReceived, ResponseReceived
from mega_read_pb2 import PdiRequest, PdiResponse, ReadRequest, ReadResponse


STATIONS = {str(i): f"192.168.20.{i}" for i in (21, 22, 23)}
SLOT = 5
PORTS = ("CanRxReady", "CanRxCount", "CanRxLastIndex", "CanRxHistory", "CanRxBusOff")
PDI_READ = "/Arp.Io.Axioline.Services.Grpc.IAcyclicCommunicationService/PdiRead"
GDS_READ = "/Arp.Plc.Gds.Services.Grpc.IDataAccessService/Read"

# The ARM controller needs only its system Python. No files or TCP listeners on the PLC.
BRIDGE = """import os, socket, select
with socket.socket(socket.AF_UNIX) as sock:
    sock.connect('/run/plcnext/grpc.sock')
    while True:
        readers, _, _ = select.select([sock, 0], [], [], 20)
        if not readers:
            break
        for source in readers:
            if source == 0:
                data = os.read(0, 65536)
                if not data:
                    raise SystemExit
                sock.sendall(data)
            else:
                data = sock.recv(65536)
                if not data:
                    raise SystemExit
                while data:
                    data = data[os.write(1, data):]
"""


class StationReader:
    def __init__(self, client):
        self.channel = client.get_transport().open_session(timeout=8)
        try:
            self.channel.settimeout(8)
            self.channel.exec_command("python3 -B -c " + shlex.quote(BRIDGE))
            self.start_connection()
        except Exception:
            self.close()
            raise

    @classmethod
    def local(cls):
        reader = cls.__new__(cls)
        reader.channel = socket.socket(socket.AF_UNIX)
        try:
            reader.channel.settimeout(8)
            reader.channel.connect('/run/plcnext/grpc.sock')
            reader.start_connection()
            return reader
        except Exception:
            reader.close()
            raise

    def start_connection(self):
        self.http = H2Connection()
        self.http.initiate_connection()
        self.previous = None

    def close(self):
        self.channel.close()

    def read(self, path, request, response_type, timeout=5):
        if isinstance(self.channel, socket.socket):
            self.channel.settimeout(timeout)
        stream = self.http.get_next_available_stream_id()
        self.http.send_headers(stream, [
            (":method", "POST"), (":scheme", "http"), (":authority", "localhost"),
            (":path", path), ("content-type", "application/grpc"), ("te", "trailers"),
            ("grpc-timeout", f"{max(1, int(timeout * 1000))}m"),
        ])
        data = request.SerializeToString()
        outgoing = memoryview(struct.pack(">BI", 0, len(data)) + data)
        body = bytearray()
        status = None
        while True:
            while outgoing:
                size = min(len(outgoing), self.http.local_flow_control_window(stream),
                           self.http.max_outbound_frame_size)
                if size <= 0:
                    break
                self.http.send_data(stream, bytes(outgoing[:size]), end_stream=size == len(outgoing))
                outgoing = outgoing[size:]
            pending = self.http.data_to_send()
            if pending:
                self.channel.sendall(pending)
            chunk = self.channel.recv(65536)
            if not chunk:
                raise RuntimeError("PLCnext gRPC socket unavailable")
            for event in self.http.receive_data(chunk):
                if isinstance(event, (TrailersReceived, ResponseReceived)):
                    status = dict(event.headers).get(b"grpc-status", status)
                elif isinstance(event, DataReceived):
                    self.http.acknowledge_received_data(event.flow_controlled_length, stream)
                    body.extend(event.data)
                    if len(body) > 1024 * 1024:
                        raise ValueError("GDS reply too large")
                elif isinstance(event, StreamReset):
                    raise RuntimeError("PLCnext closed the read request")
                elif isinstance(event, StreamEnded):
                    if status != b"0" or body[:5] != struct.pack(">BI", 0, max(0, len(body) - 5)):
                        raise RuntimeError("PLCnext read failed (gRPC %s)" % status)
                    return response_type.FromString(bytes(body[5:]))

    def identity(self, index):
        request = PdiRequest(param={"slot": SLOT, "index": index})
        reply = self.read(PDI_READ, request, PdiResponse)
        if not reply.result.done or reply.result.error:
            raise RuntimeError(f"AXL PDI · Slot {SLOT} · 0x{reply.result.error:04X}")
        return bytes(reply.data).split(b"\x00")[0].decode("ascii", errors="replace").strip()

    def snapshot(self):
        request = ReadRequest(port_names=["Arp.Plc.Eclr/main12." + name for name in PORTS])
        items = self.read(GDS_READ, request, ReadResponse).items
        if len(items) != len(PORTS) or any(item.error for item in items):
            raise RuntimeError("GDS main12.CanRxHistory unavailable")
        ready, count, last, ring, bus_off = [item.value for item in items]
        slots = ring.array.elements
        fields = [item.value.WhichOneof("field") for item in items]
        if fields != ["flag", "count", "short_value", "array", "flag"]:
            raise RuntimeError("Incompatible CAN receive interface")
        if not slots or not 0 <= last.short_value < len(slots):
            raise RuntimeError("Invalid CAN receive ring")
        current = count.count
        previous, self.previous = self.previous, current
        frames = []
        online = ready.flag and not bus_off.flag
        if previous is not None and current and online:
            delta = (current - previous) % 0xffffffff
            if delta > len(slots):
                raise RuntimeError("CAN receive ring overrun or PLC restart")
            for offset in reversed(range(delta)):
                frame = slots[(last.short_value - offset) % len(slots)]
                used, ident, dlc, seq, extended, remote, payload = frame.structure.elements
                if not used.flag or seq.count != (current - offset - 1) % 0xffffffff + 1:
                    raise RuntimeError("CAN sequence mismatch")
                if extended.flag and not remote.flag and 0 <= dlc.short_value <= 8:
                    octets = payload.array.elements[:dlc.short_value]
                    if len(octets) != dlc.short_value or any(not b.HasField("byte_value") for b in octets):
                        raise RuntimeError("Invalid CAN payload")
                    data = bytes(b.byte_value for b in octets)
                    frames.append([ident.int_value, data.hex()])
        return {"ready": online, "frames": frames}

    def batches(self, stopped):
        while not stopped.is_set():
            yield self.snapshot()
            stopped.wait(0.2)


def verify_install_slots(client):
    """Only called after the operator confirms the maintenance window."""
    from mega_read_pb2 import ScanRequest, ScanResponse
    service = "/Arp.Io.Axioline.Services.Grpc.IAxioMasterService/"
    expected = [(4194306, 7449, 2), (8388610, 7448, 2), (2068, 7169, 20),
                (256, 5443589, 0), (131136, 177, 64)]
    with closing(StationReader(client)) as reader:
        for operation in ("CreateConfiguration", "ReadConfiguration"):
            reply = reader.read(service + operation, ScanRequest(frame_reference=1), ScanResponse)
            if not reply.result.done or reply.result.error:
                raise RuntimeError(f"Axioline {operation} failed: 0x{reply.result.error:04X}")
        if [(v.type, v.id, v.length) for v in reply.devices] != expected or reader.identity(10) != "2702668":
            raise RuntimeError("Axioline module order differs from the AXC F 2152 slot 5 project.")


def inspect_station(client, bus):
    with closing(StationReader(client)) as reader:
        try:
            model = reader.identity(7)
            order = reader.identity(10)
        except RuntimeError as exc:
            return dict(platform=f"Mega Power · {bus} · {exc}", ready=False, reason="slot")
        result = dict(platform=f"Mega Power · {bus} · Slot {SLOT} · {model} ({order})",
                      ready=False, reason="module")
        if order != "2702668" or model != "AXL F IF CAN 1H":
            return result
        try:
            online = reader.snapshot()["ready"]
        except RuntimeError as error:
            result.update(reason="interface", detail=str(error))
        else:
            result.update(ready=online, reason="ready" if online else "offline")
        return result
