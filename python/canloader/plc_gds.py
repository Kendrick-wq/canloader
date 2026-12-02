"""PLCnext GDS CAN backend for the standalone PLC CAN duplex task."""

from __future__ import annotations

from contextlib import contextmanager, suppress
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from queue import Empty, Queue
from threading import Event, Lock, Thread, current_thread
import time
from typing import Callable, Iterator

from .models import CanFrame

try:
    import grpc
    import ArpTypes_pb2 as arp_types
    from Plc.Gds import DataAccessError_pb2 as data_errors
    from Plc.Gds import IDataAccessService_pb2 as data_access
    from Plc.Gds import IDataAccessService_pb2_grpc as data_access_grpc
    from Plc.Gds import ISubscriptionService_pb2 as subscriptions
    from Plc.Gds import ISubscriptionService_pb2_grpc as subscription_grpc
    from Plc.Gds import SubscriptionKind_pb2 as subscription_kinds
    from Plc.Gds import WriteItem_pb2 as write_items
except ImportError as exc:  # pragma: no cover - reported when a real PLC is used
    raise ImportError(
        "PLCnext GDS dependencies are missing. Set PYTHONPATH to the directory "
        "containing grpc and the PLCnext Python stubs, for example "
        "/opt/plcnext/canlog/deps."
    ) from exc


LAST_SEQUENCE = 0xFFFFFFFF
HISTORY_SIZE = 200
DIRECT_SEND_SLOTS = tuple(range(1, 200))
PRELOAD_WRITE_LIMIT = 16
PRELOAD_WORKERS = 8
ACTIVATION_BATCH_SIZE = 199
RX_VARIABLES = (
    "CanRxReady",
    "CanRxCount",
    "CanRxLastIndex",
    "CanRxHistory",
    "CanRxOverrun",
    "CanRxBusOff",
    "CanRxInvalid",
)


class PlcGdsError(RuntimeError):
    """Base error raised by the PLCnext backend."""


class PlcSendError(PlcGdsError):
    """A submitted CAN frame was rejected or its result is uncertain."""


@dataclass(frozen=True, slots=True)
class PlcCanStatus:
    rx_ready: bool
    rx_diag: int
    rx_add_diag: int
    rx_bus_off: bool
    rx_overrun: bool
    rx_invalid: bool
    tx_ready: bool
    tx_fault: bool
    tx_accepted_sequence: int
    tx_result_sequence: int
    tx_result: int
    tx_module_pending: int


class PlcGdsCan:
    """Receives PLC CAN history and submits single CAN frames through GDS."""

    _TX_STATUS_VARIABLES = (
        "CanRxReady",
        "CanRxDiag",
        "CanRxAddDiag",
        "CanRxBusOff",
        "CanRxOverrun",
        "CanRxInvalid",
        "CanTxReady",
        "CanTxFault",
        "CanTxAcceptedSequence",
        "CanTxResultSequence",
        "CanTxResult",
        "CanTxModulePending",
    )

    def __init__(
        self,
        logger,
        socket_path: str = "/run/plcnext/grpc.sock",
        prefix: str = "Arp.Plc.Eclr/main12.",
        timeout: float = 3.0,
        poll_interval: float = 0.001,
    ) -> None:
        self.log = logger
        self.socket_path = socket_path
        self.prefix = prefix
        self.timeout = timeout
        self.poll_interval = poll_interval

        self._channel = None
        self._data_stub = None
        self._send_lock = Lock()
        self._frame_lock = Lock()
        self._frames: Queue[CanFrame] = Queue(maxsize=2048)
        self._stopped = Event()
        self._first_snapshot = Event()
        self._receiver_thread: Thread | None = None
        self._last_rx_count: int | None = None
        self._status = PlcCanStatus(
            False, 0, 0, False, False, False, False, False, 0, 0, 0, 0
        )
        self.sent_frames = 0
        self.received_frames = 0
        self.dropped_frames = 0

    @property
    def status(self) -> PlcCanStatus:
        return self._status

    @property
    def name(self) -> str:
        return f"plcnext-gds:{self.socket_path}"

    def start(self) -> None:
        if self._channel is not None:
            return
        self._channel = grpc.insecure_channel(f"unix:{self.socket_path}")
        self._data_stub = data_access_grpc.IDataAccessServiceStub(self._channel)

        deadline = time.monotonic() + self.timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                status = self._read_tx_status()
                self._status = status
                if status.rx_ready:
                    self._stopped.clear()
                    self._first_snapshot.clear()
                    self._last_rx_count = None
                    self._receiver_thread = Thread(
                        target=self._receive_loop,
                        name="plcnext-can-receiver",
                        daemon=True,
                    )
                    self._receiver_thread.start()
                    self.log.info(
                        f"PLC CAN ready: diag=0x{status.rx_diag:04X} "
                        f"tx_ready={status.tx_ready} result={status.tx_result}"
                    )
                    if self._first_snapshot.wait(self.timeout):
                        return
                    self.close()
                    raise PlcGdsError("PLC CAN receive subscription produced no snapshot")
                last_error = PlcGdsError(
                    f"PLC CAN is not ready: diag=0x{status.rx_diag:04X}, "
                    f"bus_off={status.rx_bus_off}"
                )
            except (grpc.RpcError, PlcGdsError) as exc:
                last_error = exc
            time.sleep(self.poll_interval)
        self.close()
        raise PlcGdsError(f"PLC CAN did not become ready: {last_error}")

    def close(self) -> None:
        self._stopped.set()
        thread = self._receiver_thread
        if thread is not None and thread is not current_thread():
            thread.join(timeout=1.0)
        self._receiver_thread = None
        channel = self._channel
        self._channel = None
        self._data_stub = None
        if channel is not None:
            channel.close()

    def drain_frames(self) -> list[CanFrame]:
        frames: list[CanFrame] = []
        while True:
            try:
                frames.append(self._frames.get_nowait())
            except Empty:
                return frames

    def wait_for_frame(self, timeout: float) -> CanFrame | None:
        try:
            return self._frames.get(timeout=timeout)
        except Empty:
            return None

    def send(self, frame: CanFrame, timeout: float | None = None) -> None:
        with self._send_lock:
            deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
            status = self._wait_for_tx_ready(deadline)
            expected_sequence = (status.tx_result_sequence % LAST_SEQUENCE) + 1

            items = self._frame_write_items(frame)
            self._check_write_result(
                self._data_stub.Write(
                    data_access.IDataAccessServiceWriteRequest(data=items),
                    timeout=max(0.1, deadline - time.monotonic()),
                )._ReturnValue,
                "write CanTxFrame",
            )

            sequence_item = self._write_item(
                self.prefix + "CanTxSubmitSequence",
                arp_types.CT_Uint32,
                Uint32Value=expected_sequence,
            )
            self._check_write_result(
                self._data_stub.Write(
                    data_access.IDataAccessServiceWriteRequest(data=[sequence_item]),
                    timeout=max(0.1, deadline - time.monotonic()),
                )._ReturnValue,
                "submit CanTxSubmitSequence",
            )

            while time.monotonic() < deadline:
                status = self._read_tx_status()
                self._status = status
                if status.tx_fault:
                    raise PlcSendError(
                        "PLC CAN transmit fault is latched; restart the PLC application"
                    )
                if status.tx_result_sequence == expected_sequence:
                    if status.tx_result != 1:
                        meanings = {
                            2: "invalid CAN ID or DLC",
                            3: "CAN interface not ready",
                            4: "delivery uncertain or bus fault",
                        }
                        raise PlcSendError(
                            f"PLC rejected CAN frame {frame.can_id:08X}: "
                            f"result={status.tx_result} "
                            f"({meanings.get(status.tx_result, 'unknown')})"
                        )
                    self.sent_frames += 1
                    return
                time.sleep(self.poll_interval)

            raise PlcSendError(
                f"CAN frame {frame.can_id:08X} result timed out; "
                "the frame must not be replayed without checking the PLC sequence"
            )

    def send_batch(self, frames: list[CanFrame], timeout: float | None = None) -> None:
        """Preload free PLC slots, then activate one frame at a time."""
        if not frames:
            return
        with self._send_lock:
            deadline = time.monotonic() + (
                max(self.timeout, len(frames) * 0.02 + 1.0)
                if timeout is None
                else timeout
            )
            pending = list(frames)
            while pending:
                free_slots = self._free_direct_send_slots(deadline)
                count = min(len(pending), len(free_slots))
                if count == 0:
                    time.sleep(self.poll_interval)
                    continue
                slots = free_slots[:count]
                chunk = pending[:count]
                preload_ranges = [
                    (offset, min(offset + PRELOAD_WRITE_LIMIT, count))
                    for offset in range(0, count, PRELOAD_WRITE_LIMIT)
                ]
                with ThreadPoolExecutor(
                    max_workers=min(PRELOAD_WORKERS, len(preload_ranges)),
                    thread_name_prefix="plc-can-preload",
                ) as executor:
                    futures = [
                        executor.submit(
                            self._preload_direct_slots,
                            slots[start:end],
                            chunk[start:end],
                            deadline,
                        )
                        for start, end in preload_ranges
                    ]
                    for future in futures:
                        future.result()
                for offset in range(0, len(slots), ACTIVATION_BATCH_SIZE):
                    active_slots = slots[offset : offset + ACTIVATION_BATCH_SIZE]
                    activation_items = [
                        self._write_item(
                            self.prefix
                            + f"CanData.arrMessagesSend[{slot}].xUsed",
                            arp_types.CT_Boolean,
                            BoolValue=True,
                        )
                        for slot in active_slots
                    ]
                    result = self._data_stub.Write(
                        data_access.IDataAccessServiceWriteRequest(
                            data=activation_items
                        ),
                        timeout=max(0.1, deadline - time.monotonic()),
                    )._ReturnValue
                    self._check_write_result(result, "activate CAN send batch")
                    self._wait_direct_slots_clear(active_slots, deadline)
                    self.sent_frames += len(active_slots)
                pending = pending[count:]

    def _preload_direct_slots(
        self,
        slots: list[int],
        frames: list[CanFrame],
        deadline: float,
    ) -> None:
        items = []
        for slot, frame in zip(slots, frames):
            items.extend(self._direct_queue_items(slot, frame, activate=False))
        self._check_write_result(
            self._data_stub.Write(
                data_access.IDataAccessServiceWriteRequest(data=items),
                timeout=max(0.1, deadline - time.monotonic()),
            )._ReturnValue,
            "preload CAN send batch",
        )

    def _wait_for_tx_ready(self, deadline: float) -> PlcCanStatus:
        while time.monotonic() < deadline:
            status = self._read_tx_status()
            self._status = status
            if status.tx_fault:
                raise PlcSendError(
                    "PLC CAN transmit fault is latched; restart the PLC application"
                )
            if (
                status.rx_ready
                and status.tx_ready
                and status.tx_accepted_sequence == status.tx_result_sequence
            ):
                return status
            time.sleep(self.poll_interval)
        raise PlcSendError("timed out waiting for PLC CAN transmit readiness")

    def _frame_write_items(self, frame: CanFrame) -> list:
        base = self.prefix + "CanTxFrame."
        items = [
            self._write_item(
                base + "diID", arp_types.CT_Int32, Int32Value=frame.can_id
            ),
            self._write_item(base + "iDLC", arp_types.CT_Int16, Int16Value=frame.dlc),
            self._write_item(
                base + "xFrameFormat",
                arp_types.CT_Boolean,
                BoolValue=frame.extended,
            ),
            self._write_item(
                base + "xFrameType",
                arp_types.CT_Boolean,
                BoolValue=frame.remote,
            ),
        ]
        payload = frame.data + bytes(8 - frame.dlc)
        for index, value in enumerate(payload, 1):
            items.append(
                self._write_item(
                    base + f"arrData[{index}]",
                    arp_types.CT_Uint8,
                    Uint8Value=value,
                )
            )
        return items

    def _direct_queue_items(self, slot: int, frame: CanFrame, activate: bool) -> list:
        base = self.prefix + f"CanData.arrMessagesSend[{slot}]."
        items = [
            self._write_item(
                base + "diID", arp_types.CT_Int32, Int32Value=frame.can_id
            ),
            self._write_item(base + "iDLC", arp_types.CT_Int16, Int16Value=frame.dlc),
            self._write_item(base + "udiSequence", arp_types.CT_Uint32, Uint32Value=0),
            self._write_item(
                base + "xFrameFormat",
                arp_types.CT_Boolean,
                BoolValue=frame.extended,
            ),
            self._write_item(
                base + "xFrameType",
                arp_types.CT_Boolean,
                BoolValue=frame.remote,
            ),
        ]
        payload = frame.data + bytes(8 - frame.dlc)
        for index, value in enumerate(payload, 1):
            items.append(
                self._write_item(
                    base + f"arrData[{index}]",
                    arp_types.CT_Uint8,
                    Uint8Value=value,
                )
            )
        items.append(
            self._write_item(
                base + "xUsed",
                arp_types.CT_Boolean,
                BoolValue=activate,
            )
        )
        return items

    def _free_direct_send_slots(self, deadline: float) -> list[int]:
        names = [
            self.prefix + f"CanData.arrMessagesSend[{slot}].xUsed"
            for slot in DIRECT_SEND_SLOTS
        ]
        reply = self._data_stub.Read(
            data_access.IDataAccessServiceReadRequest(portNames=names),
            timeout=max(0.1, deadline - time.monotonic()),
        )
        if len(reply._ReturnValue) != len(names):
            raise PlcGdsError("PLC returned an incomplete direct send queue")
        free = []
        for slot, item in zip(DIRECT_SEND_SLOTS, reply._ReturnValue):
            if item.Error != data_errors.DAE_None:
                raise PlcGdsError(
                    f"read CAN send slot {slot} failed: "
                    f"{data_errors.DataAccessError.Name(item.Error)}"
                )
            if not item.Value.BoolValue:
                free.append(slot)
        return free

    def _wait_direct_slots_clear(self, slots: list[int], deadline: float) -> None:
        names = [
            *[
                self.prefix + f"CanData.arrMessagesSend[{slot}].xUsed"
                for slot in slots
            ],
            self.prefix + "CanRxReady",
            self.prefix + "CanRxBusOff",
            self.prefix + "CanTxFault",
        ]
        while time.monotonic() < deadline:
            reply = self._data_stub.Read(
                data_access.IDataAccessServiceReadRequest(portNames=names),
                timeout=max(0.1, deadline - time.monotonic()),
            )
            items = list(reply._ReturnValue)
            if len(items) != len(names):
                raise PlcGdsError("PLC returned an incomplete send queue status")
            for name, item in zip(names, items):
                if item.Error != data_errors.DAE_None:
                    raise PlcGdsError(
                        f"read {name} failed: "
                        f"{data_errors.DataAccessError.Name(item.Error)}"
                    )
            if items[-3].Value.BoolValue is False:
                raise PlcSendError("PLC CAN interface is not ready")
            if items[-2].Value.BoolValue or items[-1].Value.BoolValue:
                raise PlcSendError("PLC CAN bus fault is latched")
            if all(not item.Value.BoolValue for item in items[: len(slots)]):
                return
            time.sleep(self.poll_interval)
        raise PlcSendError("timed out waiting for batched CAN frames to leave PLC")

    @staticmethod
    def _write_item(port_name: str, type_code: int, **value):
        return write_items.WriteItem(
            PortName=port_name,
            Value=arp_types.ObjectType(TypeCode=type_code, **value),
        )

    @staticmethod
    def _check_write_result(results, action: str) -> None:
        failures = [
            data_errors.DataAccessError.Name(result)
            for result in results
            if result != data_errors.DAE_None
        ]
        if failures:
            raise PlcGdsError(f"{action} failed: {', '.join(failures)}")

    def _read_tx_status(self) -> PlcCanStatus:
        names = [self.prefix + name for name in self._TX_STATUS_VARIABLES]
        reply = self._data_stub.Read(
            data_access.IDataAccessServiceReadRequest(portNames=names),
            timeout=self.timeout,
        )
        items = list(reply._ReturnValue)
        if len(items) != len(names):
            raise PlcGdsError("PLC returned an incomplete TX status")
        values = []
        for name, item in zip(names, items):
            if item.Error != data_errors.DAE_None:
                raise PlcGdsError(
                    f"read {name} failed: "
                    f"{data_errors.DataAccessError.Name(item.Error)}"
                )
            values.append(item.Value)
        return PlcCanStatus(
            rx_ready=bool(values[0].BoolValue),
            rx_diag=int(values[1].Uint16Value),
            rx_add_diag=int(values[2].Uint16Value),
            rx_bus_off=bool(values[3].BoolValue),
            rx_overrun=bool(values[4].BoolValue),
            rx_invalid=bool(values[5].BoolValue),
            tx_ready=bool(values[6].BoolValue),
            tx_fault=bool(values[7].BoolValue),
            tx_accepted_sequence=int(values[8].Uint32Value),
            tx_result_sequence=int(values[9].Uint32Value),
            tx_result=int(values[10].Uint8Value),
            tx_module_pending=int(values[11].Uint8Value),
        )

    def _receive_loop(self) -> None:
        while not self._stopped.is_set():
            try:
                with self._subscription() as read:
                    while not self._stopped.is_set():
                        values = read()
                        if values:
                            self._consume_snapshot(values)
                        self._stopped.wait(0.10)
            except (grpc.RpcError, PlcGdsError, ValueError) as exc:
                if self._stopped.is_set():
                    return
                self.log.warning(f"PLC CAN receive error: {exc}")
                self._stopped.wait(1.0)

    @contextmanager
    def _subscription(self) -> Iterator[Callable[[], tuple]]:
        channel = grpc.insecure_channel(f"unix:{self.socket_path}")
        stub = subscription_grpc.ISubscriptionServiceStub(channel)
        handle = stub.CreateSubscription(
            subscriptions.ISubscriptionServiceCreateSubscriptionRequest(
                kind=subscription_kinds.SK_HighPerformance
            ),
            timeout=self.timeout,
        )._ReturnValue
        try:
            names = [self.prefix + name for name in RX_VARIABLES]
            added = stub.AddVariables(
                subscriptions.ISubscriptionServiceAddVariablesRequest(
                    subscriptionId=handle, variableNames=names
                ),
                timeout=self.timeout,
            )._ReturnValue
            if len(added) != len(names):
                raise PlcGdsError("PLC returned an incomplete RX subscription")
            for name, status in zip(names, added):
                if status != data_errors.DAE_None:
                    raise PlcGdsError(
                        f"subscribe {name} failed: "
                        f"{data_errors.DataAccessError.Name(status)}"
                    )
            subscribe_status = stub.Subscribe(
                subscriptions.ISubscriptionServiceSubscribeRequest(
                    subscriptionId=handle, sampleRate=100_000
                ),
                timeout=self.timeout,
            )._ReturnValue
            if subscribe_status != data_errors.DAE_None:
                raise PlcGdsError(
                    f"subscribe failed: "
                    f"{data_errors.DataAccessError.Name(subscribe_status)}"
                )

            info = stub.GetVariableInfos(
                subscriptions.ISubscriptionServiceGetVariableInfosRequest(
                    subscriptionId=handle
                ),
                timeout=self.timeout,
            )
            if info._ReturnValue != data_errors.DAE_None:
                raise PlcGdsError(
                    f"read subscription layout failed: "
                    f"{data_errors.DataAccessError.Name(info._ReturnValue)}"
                )
            positions = {
                variable.Name: index for index, variable in enumerate(info.variableInfo)
            }
            if set(positions) != set(names):
                raise PlcGdsError("PLC returned a different RX subscription layout")
            order = [positions[name] for name in names]
            request = subscriptions.ISubscriptionServiceReadValuesRequest(
                subscriptionId=handle
            )

            def read() -> tuple:
                reply = stub.ReadValues(request, timeout=self.timeout)
                if reply._ReturnValue == data_errors.DAE_NoData:
                    return ()
                if reply._ReturnValue != data_errors.DAE_None:
                    raise PlcGdsError(
                        f"read RX snapshot failed: "
                        f"{data_errors.DataAccessError.Name(reply._ReturnValue)}"
                    )
                if len(reply.values) != len(order):
                    return ()
                return tuple(reply.values[index] for index in order)

            yield read
        finally:
            with suppress(grpc.RpcError):
                stub.DeleteSubscription(
                    subscriptions.ISubscriptionServiceDeleteSubscriptionRequest(
                        subscriptionId=handle
                    ),
                    timeout=2,
                )
            channel.close()

    def _consume_snapshot(self, values: tuple) -> None:
        rx_ready, count, index, ring, overrun, bus_off, invalid = values
        current = int(count.Uint32Value)
        self._status = PlcCanStatus(
            rx_ready=bool(rx_ready.BoolValue),
            rx_diag=self._status.rx_diag,
            rx_add_diag=self._status.rx_add_diag,
            rx_bus_off=bool(bus_off.BoolValue),
            rx_overrun=bool(overrun.BoolValue),
            rx_invalid=bool(invalid.BoolValue),
            tx_ready=self._status.tx_ready,
            tx_fault=self._status.tx_fault,
            tx_accepted_sequence=self._status.tx_accepted_sequence,
            tx_result_sequence=self._status.tx_result_sequence,
            tx_result=self._status.tx_result,
            tx_module_pending=self._status.tx_module_pending,
        )

        if self._last_rx_count is None:
            self._last_rx_count = current
            self._first_snapshot.set()
            return
        if current == self._last_rx_count or current == 0:
            return

        previous = self._last_rx_count
        delta = current - previous if current >= previous else LAST_SEQUENCE - previous + current
        self._last_rx_count = current
        available = min(delta, HISTORY_SIZE)
        missed = delta - available
        if current < previous and delta > HISTORY_SIZE:
            self.log.warning(f"PLC CAN receive sequence reset; resumed at {current}")
            return

        frames = ring.ArrayValue.ArrayElements
        if len(frames) != HISTORY_SIZE or not 0 <= index.Int16Value < HISTORY_SIZE:
            raise PlcGdsError("unexpected PLC CAN history size or write index")

        for offset in range(available - 1, -1, -1):
            expected = (current - offset - 1) % LAST_SEQUENCE + 1
            slot = (index.Int16Value - offset) % HISTORY_SIZE
            elements = frames[slot].StructValue.StructElements
            if len(elements) != 7:
                missed += 1
                continue
            used, can_id, dlc, sequence, extended, remote, payload = elements
            size = int(dlc.Int16Value)
            if (
                not used.BoolValue
                or int(sequence.Uint32Value) != expected
                or not 0 <= size <= 8
            ):
                missed += 1
                continue
            data = bytes(
                int(value.Uint8Value)
                for value in payload.ArrayValue.ArrayElements[:size]
            )
            frame = CanFrame(
                can_id=int(can_id.Int32Value),
                data=data,
                extended=bool(extended.BoolValue),
                remote=bool(remote.BoolValue),
            )
            self._queue_frame(frame)

        if missed:
            self.log.warning(f"PLC CAN receive missed {missed} frame(s)")

    def _queue_frame(self, frame: CanFrame) -> None:
        with self._frame_lock:
            if self._frames.full():
                with suppress(Empty):
                    self._frames.get_nowait()
                    self.dropped_frames += 1
            self._frames.put_nowait(frame)
            self.received_frames += 1
