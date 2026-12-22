"""Unary PLCnext gRPC calls over the AXC F 2152 Unix socket."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from functools import lru_cache
from threading import Lock
from types import SimpleNamespace

import ArpTypes_pb2
from google.protobuf import message_factory
from google.protobuf.internal.decoder import _DecodeVarint
from google.protobuf.internal.encoder import _VarintBytes
from Plc.Gds import IDataAccessService_pb2, ISubscriptionService_pb2


class RpcError(RuntimeError):
    pass


class Channel:
    def __init__(self, target):
        if target != "unix:/run/plcnext/grpc.sock":
            raise ValueError("Expected the local PLCnext socket")
        self.reader = None
        self.lock = Lock()
        self.executor = ThreadPoolExecutor(max_workers=1)

    def call(self, path, response, request, timeout):
        with self.lock:
            try:
                if self.reader is None:
                    from mega_power import StationReader
                    self.reader = StationReader.local()
                return self.reader.read(path, request, response, timeout=timeout)
            except Exception as exc:
                if self.reader is not None:
                    self.reader.close()
                    self.reader = None
                raise RpcError(f"{path}: {exc}") from exc

    def close(self):
        self.executor.shutdown(wait=True)
        with self.lock:
            if self.reader is not None:
                self.reader.close()
                self.reader = None


class UnaryCall:
    def __init__(self, channel, service, method):
        self.channel = channel
        self.path = f"/{service.full_name}/{method.name}"
        self.response = message_factory.GetMessageClass(method.output_type)

    def __call__(self, request, timeout=3):
        return self.channel.call(self.path, self.response, request, timeout)

    def future(self, request, timeout=3):
        return self.channel.executor.submit(self, request, timeout)


def service_stub(channel, descriptor, name):
    service = descriptor.services_by_name[name]
    stub = type("ServiceStub", (), {})()
    for method in service.methods:
        setattr(stub, method.name, UnaryCall(channel, service, method))
    return stub


insecure_channel = Channel


class EncodedRequest:
    def __init__(self, data):
        self.data = data

    def SerializeToString(self):
        return self.data


def length_field(tag, value):
    return tag + _VarintBytes(len(value)) + value


def scalar_value(type_code, tag, value):
    # GDS expects TypeCode and the selected oneof field, including zero values.
    return b"\x08" + _VarintBytes(type_code) + tag + _VarintBytes(value)


@lru_cache(maxsize=256)
def port_field(name):
    return length_field(b"\x0a", name.encode())


def write_item(name, value):
    return length_field(b"\x0a", port_field(name) + length_field(b"\x12", value))


def array_value(elements):
    return b"\x08" + _VarintBytes(ArpTypes_pb2.CT_Array) + length_field(b"\x82\x01", elements)


@lru_cache(maxsize=2048)
def array_element(type_code, tag, value):
    return length_field(b"\x0a", scalar_value(type_code, tag, value))


def frame_write_request(prefix, frame):
    base = prefix + "CanTxFrame."
    payload = frame.data.ljust(8, b"\x00")
    return EncodedRequest(b"".join((
        write_item(base + "diID", scalar_value(ArpTypes_pb2.CT_Int32, b"\x40", frame.can_id << 1)),
        write_item(base + "iDLC", scalar_value(ArpTypes_pb2.CT_Int16, b"\x30", frame.dlc << 1)),
        write_item(base + "xFrameFormat", scalar_value(ArpTypes_pb2.CT_Boolean, b"\x10", frame.extended)),
        write_item(base + "xFrameType", scalar_value(ArpTypes_pb2.CT_Boolean, b"\x10", frame.remote)),
        write_item(base + "arrData[1:8]", array_value(b"".join(
            array_element(ArpTypes_pb2.CT_Uint8, b"\x28", byte) for byte in payload
        ))),
    )))


def batch_write_request(prefix, words, count):
    payload = array_value(b"".join(array_element(ArpTypes_pb2.CT_Uint32, b"\x48", word) for word in words))
    return EncodedRequest(
        write_item(prefix + "CanBatchPayload", payload)
        + write_item(prefix + "CanBatchCount", scalar_value(ArpTypes_pb2.CT_Int16, b"\x30", count << 1))
    )


def sequence_write_request(name, sequence):
    return EncodedRequest(write_item(name, scalar_value(ArpTypes_pb2.CT_Uint32, b"\x48", sequence)))


def wire_fields(data):
    offset = 0
    while offset < len(data):
        # Most GDS tags, lengths and CAN bytes fit in one byte.
        tag = data[offset]
        if tag < 128:
            offset += 1
        else:
            tag, offset = _DecodeVarint(data, offset)
        if offset >= len(data):
            raise ValueError("Missing GDS field value")
        value = data[offset]
        if value < 128:
            offset += 1
        else:
            value, offset = _DecodeVarint(data, offset)
        wire = tag & 7
        if wire == 2:
            end = offset + value
            if end > len(data):
                raise ValueError("Truncated GDS field")
            value, offset = data[offset:end], end
        elif wire != 0:
            raise ValueError("Unsupported GDS wire field")
        yield tag >> 3, value


def history_entries(data):
    return [value for field, value in wire_fields(data) if field == 1]


def decode_history_slot(entry):
    raw = dict(wire_fields(entry)).get(15, b"")
    fields = [dict(wire_fields(value)) for number, value in wire_fields(raw) if number == 1]
    if len(fields) == 7:
        used, ident, dlc, sequence, extended, remote, payload = fields
        can_id = ident.get(8, 0)
        size = dlc.get(6, 0)
        octets = [SimpleNamespace(Uint8Value=dict(wire_fields(value)).get(5, 0))
                  for number, value in wire_fields(payload.get(16, b"")) if number == 1]
        fields = [
            SimpleNamespace(BoolValue=bool(used.get(2))),
            SimpleNamespace(Int32Value=(can_id >> 1) ^ -(can_id & 1)),
            SimpleNamespace(Int16Value=(size >> 1) ^ -(size & 1)),
            SimpleNamespace(Uint32Value=sequence.get(9, 0)),
            SimpleNamespace(BoolValue=bool(extended.get(2))),
            SimpleNamespace(BoolValue=bool(remote.get(2))),
            SimpleNamespace(ArrayValue=SimpleNamespace(ArrayElements=octets)),
        ]
    return SimpleNamespace(StructValue=SimpleNamespace(StructElements=fields))


class ReadReply:
    @staticmethod
    def FromString(payload):
        items = []
        for field, item in wire_fields(payload):
            if field != 1:
                continue
            fields = dict(wire_fields(item))
            data = fields.get(2, b"")
            scalar = dict(wire_fields(data))
            value = SimpleNamespace(
                BoolValue=bool(scalar.get(2, 0)),
                Uint8Value=scalar.get(5, 0),
                Int16Value=(scalar.get(6, 0) >> 1) ^ -(scalar.get(6, 0) & 1),
                Uint16Value=scalar.get(7, 0),
                Uint32Value=scalar.get(9, 0),
                Struct=scalar.get(15),
                Array=scalar.get(16),
            )
            items.append(SimpleNamespace(Error=fields.get(1, 0), Value=value))
        return items


def read_ports(channel, names, timeout):
    request = EncodedRequest(b"".join(port_field(name) for name in names))
    return channel.call("/Arp.Plc.Gds.Services.Grpc.IDataAccessService/Read",
                        ReadReply, request, timeout)


def IDataAccessServiceStub(channel):
    return service_stub(channel, IDataAccessService_pb2.DESCRIPTOR, "IDataAccessService")


def ISubscriptionServiceStub(channel):
    return service_stub(channel, ISubscriptionService_pb2.DESCRIPTOR, "ISubscriptionService")
