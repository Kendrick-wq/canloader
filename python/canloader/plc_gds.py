"""PLCnext GDS CAN backend for the standalone PLC CAN duplex task."""

from __future__ import annotations

from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread, current_thread
import time
import os
from typing import Callable, Iterator

from .models import CanFrame

USE_HTTP2 = os.environ.get("CANLOADER_GDS_TRANSPORT") == "http2"

try:
    import ArpTypes_pb2 as arp_types
    from Plc.Gds import DataAccessError_pb2 as data_errors
    from Plc.Gds import IDataAccessService_pb2 as data_access
    from Plc.Gds import ISubscriptionService_pb2 as subscriptions
    from Plc.Gds import SubscriptionKind_pb2 as subscription_kinds
    from Plc.Gds import WriteItem_pb2 as write_items
    from . import http2_gds as wire
    if USE_HTTP2:
        grpc = wire
        data_access_grpc = subscription_grpc = grpc
    else:
        import grpc
        from Plc.Gds import IDataAccessService_pb2_grpc as data_access_grpc
        from Plc.Gds import ISubscriptionService_pb2_grpc as subscription_grpc
except ImportError as exc:  # pragma: no cover - reported when a real PLC is used
    raise ImportError(
        "PLCnext GDS dependencies are missing. Set PYTHONPATH to the directory "
        "containing grpc and the PLCnext Python stubs, for example "
        "/opt/plcnext/canlog/deps."
    ) from exc


LAST_SEQUENCE = 0xFFFFFFFF
HISTORY_SIZE = 200
RX_SAMPLE_US = 25_000
STATION_PREFIXES = tuple(f"Arp.Plc.Eclr/main{i}." for i in (12, 13, 14, 15))
STATION_NODES = dict(zip(STATION_PREFIXES, (14, 34, 54, 74)))
HISTORY_MARKER = Path(__file__).with_name("selected_history")
SELECTED_HISTORY = HISTORY_MARKER.is_file()
CAN_PROJECT = HISTORY_MARKER.read_text("ascii") if SELECTED_HISTORY else ""
UPGRADE_FILTER = CAN_PROJECT == "MegaPower-PN-24-UpgradeFilter"
OVERVIEW_VIEW = UPGRADE_FILTER or CAN_PROJECT == "MegaPower-PN-24-Overview"
CLUSTER_VIEW = OVERVIEW_VIEW or CAN_PROJECT == "MegaPower-PN-24-ClusterView"
BATCH_CAPACITY = 208
BATCH_WORDS = BATCH_CAPACITY * 4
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


@dataclass(frozen=True)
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


@dataclass(frozen=True)
class PlcBatchStatus:
    result_sequence: int
    ready: bool
    busy: bool
    accepted_sequence: int
    result: int
    handoff_count: int
    tx_fault: bool


@dataclass(frozen=True)
class StagedCanBatch:
    count: int
    write: grpc.Future


class PlcGdsCan:
    """Receives PLC CAN history and submits single frames or batches through GDS."""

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
    _BATCH_STATUS_VARIABLES = (
        "CanBatchResultSequence",
        "CanBatchReady",
        "CanBatchBusy",
        "CanBatchAcceptedSequence",
        "CanBatchResult",
        "CanBatchHandoffCount",
        "CanTxFault",
    )
    _SINGLE_STATUS_VARIABLES = (
        "CanTxResultSequence",
        "CanTxReady",
        "CanRxReady",
        "CanTxFault",
        "CanTxAcceptedSequence",
        "CanTxResult",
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
        self._unconfirmed_batch: int | None = None
        self._staged_batch: StagedCanBatch | None = None
        self._frame_lock = Lock()
        self._frames: Queue[CanFrame] = Queue(maxsize=2048)
        self._stopped = Event()
        self._first_snapshot = Event()
        self._receiver_thread: Thread | None = None
        self._station_lock = None
        self._filter_key = 0
        self._filter_token = 0
        self._filter_renew_at = 0.0
        self._last_rx_count: int | None = None
        self._retry_sequence: int | None = None
        self.history_misses = 0
        self.history_overwrites = 0
        self.history_slot_retries = 0
        # Pure Python protobuf on the AXC F 3152 cannot unpack three full
        # 200-slot subscriptions fast enough. Read only the next slots.
        from google.protobuf.internal import api_implementation
        self._sliced_rx = USE_HTTP2 or api_implementation.Type() == "python"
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

    def _select_history(self) -> None:
        # Probe the optional station before including it in the history switch.
        if self.prefix not in STATION_PREFIXES or USE_HTTP2:
            raise PlcGdsError("Invalid Mega Power receive station or transport")
        import fcntl

        optional = STATION_PREFIXES[-1]
        probe = self._data_stub.Read(
            data_access.IDataAccessServiceReadRequest(portNames=[optional + "CanRxHistoryMuted"]),
            timeout=self.timeout,
        )._ReturnValue
        has_optional = len(probe) == 1 and not probe[0].Error and probe[0].Value.TypeCode == arp_types.CT_Boolean
        if self.prefix == optional and not has_optional:
            raise PlcGdsError("当前 PLC 工程没有配置 BESS4（站 24）的 CAN 接收端口。")
        prefixes = STATION_PREFIXES if has_optional else STATION_PREFIXES[:-1]
        items = [
            self._write_item(prefix + "CanRxHistoryMuted", arp_types.CT_Boolean,
                             BoolValue=prefix != self.prefix)
            for prefix in prefixes
        ]
        ports = [item.PortName for item in items]
        def selected():
            values = self._data_stub.Read(
                data_access.IDataAccessServiceReadRequest(portNames=ports), timeout=self.timeout
            )._ReturnValue
            return len(values) == len(items) and all(
                not value.Error and value.Value.TypeCode == arp_types.CT_Boolean
                and value.Value.BoolValue == item.Value.BoolValue
                for value, item in zip(values, items)
            )

        # Readers for the same station may coexist (e.g. cell layout + feed).
        # Switching needs exclusive access so a second console cannot mute an
        # ongoing transaction. Linux releases the lock even on SSH disconnect.
        self._station_lock = HISTORY_MARKER.open("rb")
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                fcntl.flock(self._station_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if selected():
                    return
                fcntl.flock(self._station_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.1)
        else:
            raise PlcGdsError("Another PLC reader is using a different station")
        result = self._data_stub.Write(
            data_access.IDataAccessServiceWriteRequest(data=items), timeout=self.timeout
        )._ReturnValue
        if len(result) != len(items):
            raise PlcGdsError("Incomplete PLC history selection")
        self._check_write_result(result, "select station history")
        fcntl.flock(self._station_lock, fcntl.LOCK_SH)
        for _ in range(5):
            time.sleep(0.005)
            if selected():
                return
        raise PlcGdsError("PLC did not confirm the selected receive station")

    def start(self, *, receive: bool = True) -> None:
        if self._channel is not None:
            return
        self._channel = grpc.insecure_channel(f"unix:{self.socket_path}")
        self._data_stub = data_access_grpc.IDataAccessServiceStub(self._channel)
        if SELECTED_HISTORY and receive:
            try:
                self._select_history()
            except Exception:
                self.close()
                raise

        deadline = time.monotonic() + self.timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                status = self._read_tx_status()
                self._status = status
                if status.rx_ready:
                    if not receive:
                        return
                    self._stopped.clear()
                    self._first_snapshot.clear()
                    self._last_rx_count = None
                    self._retry_sequence = None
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
        if self._station_lock is not None:
            self._station_lock.close()
            self._station_lock = None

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
            self._ensure_no_unconfirmed_batch()
            deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
            expected_sequence = (self._wait_for_tx_ready(deadline) % LAST_SEQUENCE) + 1

            request = (grpc.frame_write_request(self.prefix, frame) if USE_HTTP2 else
                       data_access.IDataAccessServiceWriteRequest(data=self._frame_write_items(frame)))
            if time.monotonic() >= deadline:
                raise PlcSendError("CAN transmit deadline expired before staging")
            self._check_write_result(
                self._data_stub.Write(
                    request,
                    timeout=max(0.1, deadline - time.monotonic()),
                )._ReturnValue,
                "write CanTxFrame",
            )

            if time.monotonic() >= deadline:
                raise PlcSendError("CAN transmit deadline expired before submission")
            self._check_write_result(
                self._data_stub.Write(
                    self._sequence_request("CanTxSubmitSequence", expected_sequence),
                    timeout=max(0.1, deadline - time.monotonic()),
                )._ReturnValue,
                "submit CanTxSubmitSequence",
            )

            if USE_HTTP2:
                # The PLC has a 5 ms cyclic task. Avoid querying before it sees the submission.
                time.sleep(min(0.005, max(0, deadline - time.monotonic())))
            while time.monotonic() < deadline:
                sequence_value, fault_value, result_value = self._read_variables(
                    ("CanTxResultSequence", "CanTxFault", "CanTxResult"), deadline - time.monotonic()
                )
                result_sequence, fault, result = (
                    sequence_value.Uint32Value, fault_value.BoolValue, result_value.Uint8Value
                )
                if fault:
                    raise PlcSendError(
                        "PLC CAN transmit fault is latched; restart the PLC application"
                    )
                if result_sequence == expected_sequence:
                    if result != 1:
                        meanings = {
                            2: "invalid CAN ID or DLC",
                            3: "CAN interface not ready",
                            4: "delivery uncertain or bus fault",
                        }
                        raise PlcSendError(
                            f"PLC rejected CAN frame {frame.can_id:08X}: "
                            f"result={result} ({meanings.get(result, 'unknown')})"
                        )
                    self.sent_frames += 1
                    return
                time.sleep(self.poll_interval)

            raise PlcSendError(
                f"CAN frame {frame.can_id:08X} result timed out; "
                "the frame must not be replayed without checking the PLC sequence"
            )

    def send_batch(self, frames: list[CanFrame], timeout: float | None = None) -> None:
        """Stage packed frames and commit each PLC-owned batch exactly once."""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        for offset in range(0, len(frames), BATCH_CAPACITY):
            batch = self.stage_batch(frames[offset : offset + BATCH_CAPACITY])
            self.send_staged_batch(batch, timeout=deadline - time.monotonic())

    def stage_batch(self, frames: list[CanFrame]) -> StagedCanBatch:
        """Start uploading a batch, allowing a control frame to run in parallel."""
        if not 1 <= len(frames) <= BATCH_CAPACITY:
            raise ValueError(f"a PLC CAN batch must contain 1–{BATCH_CAPACITY} frames")
        with self._send_lock:
            self._ensure_no_unconfirmed_batch()
            if self._staged_batch is not None and not self._staged_batch.write.done():
                raise PlcSendError("a PLC CAN batch upload is already in flight")
            if USE_HTTP2:
                request = grpc.batch_write_request(self.prefix, self._batch_words(frames), len(frames))
            else:
                request = data_access.IDataAccessServiceWriteRequest(data=[
                    self._write_item(
                        self.prefix + "CanBatchPayload",
                        arp_types.CT_Array,
                        ArrayValue=self._pack_batch(frames),
                    ),
                    self._write_item(
                        self.prefix + "CanBatchCount", arp_types.CT_Int16, Int16Value=len(frames)
                    ),
                ])
            write = self._data_stub.Write.future(
                request, timeout=self.timeout
            )
            self._staged_batch = StagedCanBatch(len(frames), write)
            return self._staged_batch

    def send_staged_batch(self, batch: StagedCanBatch, timeout: float | None = None) -> None:
        """Commit a successfully staged batch after the target acknowledges the header."""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        with self._send_lock:
            self._ensure_no_unconfirmed_batch()
            if batch is not self._staged_batch:
                raise PlcSendError("the staged PLC CAN batch has been replaced")
            try:
                results = batch.write.result(timeout=max(0, deadline - time.monotonic()))._ReturnValue
            except (grpc.RpcError, grpc.FutureTimeoutError) as exc:
                raise PlcSendError(f"could not stage PLC CAN batch: {exc}") from exc
            if len(results) != 2:
                raise PlcSendError("PLC returned an incomplete batch staging response")
            self._check_write_result(results, "stage PLC CAN batch")
            self._submit_batch(batch.count, deadline)

    def _submit_batch(self, count: int, deadline: float) -> None:
        while time.monotonic() < deadline:
            self.renew_param_filter()
            status = self.read_batch_status(min(self.timeout, deadline - time.monotonic()))
            if status.tx_fault:
                raise PlcSendError("PLC CAN transmit fault is latched")
            if status.ready and not status.busy and status.accepted_sequence == status.result_sequence:
                break
            time.sleep(0.01)
        else:
            raise PlcSendError("timed out waiting for PLC CAN batch readiness")

        sequence = (status.result_sequence % LAST_SEQUENCE) + 1
        self._unconfirmed_batch = sequence
        try:
            self._write_batch_request(
                self._sequence_request("CanBatchSubmitSequence", sequence), deadline, "commit PLC CAN batch"
            )
            if USE_HTTP2:
                time.sleep(min(0.005, max(0, deadline - time.monotonic())))
            while time.monotonic() < deadline:
                self.renew_param_filter()
                status = self.read_batch_status(min(self.timeout, deadline - time.monotonic()))
                if status.result_sequence == sequence:
                    self._unconfirmed_batch = None
                    if status.result != 1 or status.handoff_count != count:
                        raise PlcSendError(
                            f"PLC CAN batch {sequence} result={status.result}, "
                            f"module handoff={status.handoff_count}/{count}"
                        )
                    self.sent_frames += status.handoff_count
                    return
                time.sleep(0.01)
        except (grpc.RpcError, PlcGdsError) as exc:
            if self._unconfirmed_batch is None:
                raise
            raise PlcSendError(
                f"PLC CAN batch {sequence} result is uncertain; check the PLC sequence before replay: {exc}"
            ) from exc
        self._ensure_no_unconfirmed_batch()

    def settle_interrupted_batch(self) -> None:
        """Check a committed batch before sending recovery commands."""
        with self._send_lock:
            sequence = self._unconfirmed_batch
            if sequence is None:
                return
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                status = self.read_batch_status(deadline - time.monotonic())
                if status.result_sequence == sequence and not status.busy:
                    self._unconfirmed_batch = None
                    return
                time.sleep(0.01)
            self._ensure_no_unconfirmed_batch()

    def _ensure_no_unconfirmed_batch(self) -> None:
        if self._unconfirmed_batch is not None:
            raise PlcSendError(
                f"PLC CAN batch {self._unconfirmed_batch} result is uncertain; "
                "check the PLC sequence before sending again"
            )

    def _sequence_request(self, name: str, sequence: int):
        name = self.prefix + name
        if USE_HTTP2:
            return grpc.sequence_write_request(name, sequence)
        return data_access.IDataAccessServiceWriteRequest(data=[
            self._write_item(name, arp_types.CT_Uint32, Uint32Value=sequence)
        ])

    def _write_batch_request(self, request, deadline: float, action: str) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PlcGdsError(f"{action}: deadline expired")
        results = self._data_stub.Write(
            request,
            timeout=min(self.timeout, remaining),
        )._ReturnValue
        if len(results) != 1:
            raise PlcGdsError(f"{action}: incomplete response")
        self._check_write_result(results, action)

    @staticmethod
    def _batch_words(frames: list[CanFrame]):
        words = []
        for frame in frames:
            flags = (int(frame.extended) << 29) | (int(frame.remote) << 30)
            payload = frame.data.ljust(8, b"\x00")
            words.extend((
                frame.can_id | flags,
                frame.dlc,
                int.from_bytes(payload[:4], "little"),
                int.from_bytes(payload[4:], "little"),
            ))
        words.extend([0] * (BATCH_WORDS - len(words)))
        return words

    @classmethod
    def _pack_batch(cls, frames: list[CanFrame]):
        return arp_types.TypeArray(ArrayElements=[
            arp_types.ObjectType(TypeCode=arp_types.CT_Uint32, Uint32Value=word)
            for word in cls._batch_words(frames)
        ])

    def read_batch_status(self, timeout: float | None = None) -> PlcBatchStatus:
        values = self._read_variables(self._BATCH_STATUS_VARIABLES, timeout)
        return PlcBatchStatus(
            result_sequence=int(values[0].Uint32Value),
            ready=bool(values[1].BoolValue),
            busy=bool(values[2].BoolValue),
            accepted_sequence=int(values[3].Uint32Value),
            result=int(values[4].Uint8Value),
            handoff_count=int(values[5].Int16Value),
            tx_fault=bool(values[6].BoolValue),
        )

    def _read_single_status(self, deadline: float) -> tuple[int, bool, bool, bool, int, int]:
        result_seq, ready, rx_ready, fault, accepted_seq, result = self._read_variables(
            self._SINGLE_STATUS_VARIABLES, min(self.timeout, deadline - time.monotonic())
        )
        return (
            result_seq.Uint32Value,
            ready.BoolValue,
            rx_ready.BoolValue,
            fault.BoolValue,
            accepted_seq.Uint32Value,
            result.Uint8Value,
        )

    def _wait_for_tx_ready(self, deadline: float) -> int:
        while time.monotonic() < deadline:
            result_seq, ready, rx_ready, fault, accepted_seq, _ = self._read_single_status(deadline)
            if fault:
                raise PlcSendError(
                    "PLC CAN transmit fault is latched; restart the PLC application"
                )
            if rx_ready and ready and accepted_seq == result_seq:
                return result_seq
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
        items.append(self._write_item(
            base + "arrData[1:8]",
            arp_types.CT_Array,
            ArrayValue=arp_types.TypeArray(ArrayElements=[
                arp_types.ObjectType(TypeCode=arp_types.CT_Uint8, Uint8Value=value)
                for value in payload
            ]),
        ))
        return items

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

    def _read_variables(self, variables: tuple[str, ...], timeout: float | None = None, *, prefix=None) -> list:
        names = [(prefix or self.prefix) + name for name in variables]
        timeout = self.timeout if timeout is None else max(0.001, timeout)
        if USE_HTTP2:
            items = grpc.read_ports(self._channel, names, timeout)
        else:
            items = self._data_stub.Read(
                data_access.IDataAccessServiceReadRequest(portNames=names), timeout=timeout
            )._ReturnValue
        if len(items) != len(names):
            raise PlcGdsError("PLC returned incomplete CAN status")
        values = []
        for name, item in zip(names, items):
            if item.Error != data_errors.DAE_None:
                raise PlcGdsError(
                    f"read {name} failed: "
                    f"{data_errors.DataAccessError.Name(item.Error)}"
                )
            values.append(item.Value)
        return values

    def _write_filter(self, value: int) -> None:
        self._write_batch_request(self._sequence_request("CanFilterRequest", value),
                                  time.monotonic() + self.timeout, "set parameter receive filter")

    def _filter_status(self, prefix=None):
        state, key, pending, diag, rd, wr, request = self._read_variables((
            "CanFilterState", "CanFilterKey", "CanRxModulePending", "CanFilterDiag",
            "CanFilterPnRead", "CanFilterPnWrite", "CanFilterRequest",
        ), prefix=prefix)
        detail = (f"state={state.Uint8Value} key={key.Uint32Value:04X} pending={pending.Uint8Value} "
                  f"diag={diag.Uint16Value:04X} PN={rd.Uint32Value:08X}/{wr.Uint32Value:08X}")
        return state.Uint8Value, key.Uint32Value, pending.Uint8Value, request.Uint32Value, detail

    def wait_receive_all(self) -> None:
        """Confirm full reception on this station and retry a failed restoration."""
        if not CLUSTER_VIEW:
            return
        deadline = time.monotonic() + 24
        attempts = 0
        retry_request = 0
        detail = "no filter status"
        while time.monotonic() < deadline:
            state, key, _, request, detail = self._filter_status()
            if state == 0 and not key and not request:
                return
            if state == 6:
                if attempts >= 2 or key >> 8 != STATION_NODES.get(self.prefix):
                    break
                # In state 6 a fresh request triggers receive-all restoration
                # and the PLC blocks that request from arming a new filter.
                retry_request = 0
                self._write_filter(0)
                time.sleep(0.025)
                state, key, _, request, detail = self._filter_status()
                if state != 6 or request or key >> 8 != STATION_NODES.get(self.prefix):
                    continue
                attempts += 1
                retry_request = (attempts << 16) | key
                self.log.warning("%s retrying CAN filter restoration (%s/2): %s",
                                 self.prefix, attempts, detail)
                self._write_filter(retry_request)
                # Give the cyclic task time to enter the restoration state.
                time.sleep(0.1)
            elif state == 0 and retry_request and request == retry_request:
                self._write_filter(0)
                retry_request = 0
            else:
                time.sleep(0.05)
        if retry_request:
            self._write_filter(0)
        raise PlcGdsError(f"{self.prefix} did not confirm full CAN reception: {detail}")

    def begin_param_filter(self, cluster: int, *, live: bool = False) -> bool:
        if not SELECTED_HISTORY:
            return False
        if not (0x50 <= cluster <= 0x58 or (cluster == 0 and live and OVERVIEW_VIEW)):
            raise PlcGdsError("Expected BCMU address 0x50..0x58")
        if live and not CLUSTER_VIEW:
            raise PlcGdsError("PLC project lacks live cluster filtering")
        return self._begin_receive_filter(cluster | (0x80 if live else 0), drain=not live)

    def begin_upgrade_filter(self) -> bool:
        if not UPGRADE_FILTER:
            self.wait_receive_all()
            return False
        return self._begin_receive_filter(0x40, drain=True)

    def _begin_receive_filter(self, profile: int, *, drain: bool) -> bool:
        if CLUSTER_VIEW:
            self.wait_receive_all()
        else:
            state, _, _, request, detail = self._filter_status()
            if state or request:
                raise PlcGdsError(f"Previous parameter filter not yet restored: {detail}")
        self._filter_key = (STATION_NODES[self.prefix] << 8) | profile
        self._filter_token = (1 << 16) | self._filter_key
        self._write_filter(self._filter_token)
        deadline = time.monotonic() + 7
        empty = 0
        while time.monotonic() < deadline:
            time.sleep(0.025)
            state, key, pending, request, detail = self._filter_status()
            if state >= 3 or request != self._filter_token:
                break
            # Wait for the old FIFO contents to drain before the first request.
            confirmed = state == 2 and key == self._filter_key
            if not drain and confirmed:
                self._filter_renew_at = time.monotonic() + 1
                return True
            empty = empty + 1 if confirmed and pending == 0 else 0
            if empty >= 2:
                self.drain_frames()
                self._filter_renew_at = time.monotonic() + 1
                return True
        raise PlcGdsError(f"CAN filter or FIFO not ready, no BCMU request sent: {detail}")

    def renew_param_filter(self) -> None:
        # Only a live parameter transaction renews the lease. A background
        # reader must not keep filtering after the command worker hangs.
        if not self._filter_key or time.monotonic() < self._filter_renew_at:
            return
        state, key, _, request, detail = self._filter_status()
        if state != 2 or key != self._filter_key or request != self._filter_token:
            raise PlcGdsError(f"Parameter filter lost: {detail}")
        self._filter_token ^= 1 << 17
        self._write_filter(self._filter_token)
        self._filter_renew_at = time.monotonic() + 1

    def end_param_filter(self) -> None:
        if not self._filter_key or self._data_stub is None:
            return
        self._write_filter(0)
        if CLUSTER_VIEW:
            self.wait_receive_all()
            self._filter_key = 0
            return
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            time.sleep(0.05)
            state, key, _, request, detail = self._filter_status()
            if state == 0 and not key and not request:
                self._filter_key = 0
                return
            if state == 6:
                break
        raise PlcGdsError(f"Receive-all restoration unconfirmed: {detail}")

    def receive_diagnostics(self) -> dict:
        """Separate module overrun edges from GDS history gaps and queue drops."""
        info = dict(history_misses=self.history_misses, queue_drops=self.dropped_frames,
                    received=self.received_frames, history_overwrites=self.history_overwrites,
                    history_slot_retries=self.history_slot_retries)
        if SELECTED_HISTORY and self._channel is not None:
            try:
                count, boxes, pending, fifo, controller = self._read_variables(
                    ("CanRxCount", "CanRxBoxes", "CanRxModulePending",
                     "CanFifoOverruns", "CanControllerOverruns"), timeout=0.5
                )
                info.update(count=count.Uint32Value, boxes=boxes.Uint32Value, pending=pending.Uint8Value,
                            fifo_overruns=fifo.Uint32Value, controller_overruns=controller.Uint32Value)
            except (grpc.RpcError, PlcGdsError, ValueError) as exc:
                self.log.warning(f"PLC receive diagnostics unavailable: {exc}")
        return info

    def _read_tx_status(self) -> PlcCanStatus:
        values = self._read_variables(self._TX_STATUS_VARIABLES)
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
                with (self._poll_rx() if self._sliced_rx else self._subscription()) as read:
                    while not self._stopped.is_set():
                        values = read()
                        if values:
                            self._consume_snapshot(values)
                        behind = values and self._last_rx_count != values[1].Uint32Value
                        pause = 0.005 if USE_HTTP2 or behind else RX_SAMPLE_US / 1_000_000
                        if OVERVIEW_VIEW and self._sliced_rx:
                            pause = min(pause, 0.015)
                        self._stopped.wait(pause)
            except (grpc.RpcError, PlcGdsError, ValueError) as exc:
                if self._stopped.is_set():
                    return
                self.log.warning(f"PLC CAN receive error: {exc}")
                self._stopped.wait(1.0)

    @contextmanager
    def _poll_rx(self):
        # Runtime 22.0 cannot subscribe to this nested array, but can read slices.
        # Read metadata and the next window together, then verify each slot's sequence.
        names = [self.prefix + name for name in RX_VARIABLES if name != "CanRxHistory"]
        history = self.prefix + "CanRxHistory"
        observed_count = observed_index = None
        window_size = 32
        full_ring = False
        with closing(grpc.insecure_channel(f"unix:{self.socket_path}")) as channel:
            if not USE_HTTP2:
                read_raw = channel.unary_unary(
                    "/Arp.Plc.Gds.Services.Grpc.IDataAccessService/Read",
                    response_deserializer=wire.ReadReply.FromString,
                )

            def read():
                nonlocal observed_count, observed_index, window_size, full_ring
                ranges = []
                if full_ring:
                    ranges = [(0, HISTORY_SIZE)]
                    ports = [history]
                elif observed_count is None or self._last_rx_count is None:
                    ports = []
                else:
                    backlog = (observed_count - self._last_rx_count) % LAST_SEQUENCE
                    backlog = min(backlog, HISTORY_SIZE)
                    start = (observed_index + 1 - backlog) % HISTORY_SIZE
                    length = min(HISTORY_SIZE, max(window_size, backlog + 16))
                    if OVERVIEW_VIEW:
                        # The metadata may lead or lag the slot read by a scan.
                        # Include the preceding slots while there is ring capacity.
                        pad = min(4, HISTORY_SIZE - length)
                        start = (start - pad) % HISTORY_SIZE
                        length += pad
                    end = min(start + length, HISTORY_SIZE)
                    ranges = [(start, end)]
                    if start + length > HISTORY_SIZE:
                        ranges.append((0, start + length - HISTORY_SIZE))
                    ports = [f"{history}[{start}:{end - 1}]" for start, end in ranges]
                if USE_HTTP2:
                    items = grpc.read_ports(channel, names + ports, self.timeout)
                else:
                    request = b"".join(wire.port_field(name) for name in names + ports)
                    items = read_raw(request, timeout=self.timeout)
                if len(items) != len(names) + len(ports) or any(item.Error for item in items[:len(names)]):
                    raise PlcGdsError("PLC CAN history is unavailable")
                ready, count, index, overrun, bus_off, invalid = (item.Value for item in items[:len(names)])
                previous = observed_count
                observed_count, observed_index = count.Uint32Value, index.Int16Value
                if previous is not None and observed_count >= previous:
                    window_size = min(64, max(16, (observed_count - previous) * 2 + 8))
                slots = [None] * HISTORY_SIZE
                for (start, end), item in zip(ranges, items[len(names):]):
                    value = item.Value
                    if not item.Error and value.Array is not None:
                        entries = wire.history_entries(value.Array)
                    elif not item.Error and end == start + 1 and value.Struct is not None:
                        entries = [wire.length_field(b"\x7a", value.Struct)]
                    else:
                        entries = []
                    if len(entries) != end - start:
                        if full_ring:
                            raise PlcGdsError("PLC CAN history has an invalid size")
                        full_ring = True
                        return None
                    slots[start:end] = entries
                return ready, count, index, slots, overrun, bus_off, invalid

            yield read

    @contextmanager
    def _subscription(self) -> Iterator[Callable[[], tuple]]:
        with closing(grpc.insecure_channel(f"unix:{self.socket_path}")) as channel:
            with self._subscribe_on(channel) as read:
                yield read

    @contextmanager
    def _subscribe_on(self, channel) -> Iterator[Callable[[], tuple]]:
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
                    subscriptionId=handle, sampleRate=RX_SAMPLE_US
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
        available = min(delta, HISTORY_SIZE)
        missed = delta - available
        if current < previous and delta > HISTORY_SIZE:
            self._last_rx_count = current
            self.log.warning(f"PLC CAN receive sequence reset; resumed at {current}")
            return

        frames = ring if self._sliced_rx else ring.ArrayValue.ArrayElements
        if len(frames) != HISTORY_SIZE or not 0 <= index.Int16Value < HISTORY_SIZE:
            raise PlcGdsError("unexpected PLC CAN history size or write index")

        if missed:
            self.history_overwrites += missed
            self._last_rx_count = (current - available - 1) % LAST_SEQUENCE + 1

        for offset in range(available - 1, -1, -1):
            expected = (current - offset - 1) % LAST_SEQUENCE + 1
            slot = (index.Int16Value - offset) % HISTORY_SIZE
            if self._sliced_rx and frames[slot] is None:
                break
            frame_value = wire.decode_history_slot(frames[slot]) if self._sliced_rx else frames[slot]
            elements = frame_value.StructValue.StructElements
            valid = len(elements) == 7
            if valid:
                used, can_id, dlc, sequence, extended, remote, payload = elements
                size = int(dlc.Int16Value)
                valid = used.BoolValue and int(sequence.Uint32Value) == expected and 0 <= size <= 8
            if not valid:
                # A snapshot may straddle a PLC write. Keep the cursor before the
                # suspect slot for one more read, unless close to overwriting it.
                if self._sliced_rx:
                    if self._retry_sequence != expected:
                        self.history_slot_retries += 1
                        self._retry_sequence = expected
                    # Never report a torn snapshot as loss. The sequence is
                    # lost only once the current count moves past ring capacity.
                    break
                if USE_HTTP2 or (self._retry_sequence != expected and offset < HISTORY_SIZE // 2):
                    self._retry_sequence = expected
                    break
                missed += 1
                self._last_rx_count = expected
                continue
            self._retry_sequence = None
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
            self._last_rx_count = expected

        if missed:
            self.history_misses += missed
            self.log.warning("PLC CAN receive missed %d frame(s) on %s (total overwritten=%d, slot retries=%d)",
                             missed, self.prefix, self.history_overwrites, self.history_slot_retries)

    def _queue_frame(self, frame: CanFrame) -> None:
        with self._frame_lock:
            if self._frames.full():
                with suppress(Empty):
                    self._frames.get_nowait()
                    self.dropped_frames += 1
            self._frames.put_nowait(frame)
            self.received_frames += 1
