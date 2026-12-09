#!/usr/bin/env python3
"""Write the last completed 60 seconds of received PLCnext CAN frames."""

import argparse
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import signal
from threading import Event
import time

import grpc
from Plc.Gds import DataAccessError_pb2 as errors
from Plc.Gds import ISubscriptionService_pb2 as subscription
from Plc.Gds import ISubscriptionService_pb2_grpc as service
from Plc.Gds import SubscriptionKind_pb2 as kinds


VARIABLES = (
    'CanRxCount', 'CanRxLastIndex', 'CanRxHistory', 'CanRxOverrun', 'CanRxBusOff',
)
LAST_SEQUENCE = 0xFFFFFFFF
HISTORY_SIZE = 200
WINDOW_SECONDS = 60


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def check(status, action):
    if status:
        raise ValueError(f'{action}: {errors.DataAccessError.Name(status)}')


@contextmanager
def snapshots(socket, prefix):
    with grpc.insecure_channel(f'unix:{socket}') as channel:
        stub = service.ISubscriptionServiceStub(channel)
        handle = stub.CreateSubscription(
            subscription.ISubscriptionServiceCreateSubscriptionRequest(
                kind=kinds.SK_HighPerformance), timeout=3)._ReturnValue
        try:
            names = [prefix + name for name in VARIABLES]
            added = stub.AddVariables(subscription.ISubscriptionServiceAddVariablesRequest(
                subscriptionId=handle, variableNames=names), timeout=3)._ReturnValue
            if len(added) != len(names):
                raise ValueError('PLC returned an incomplete subscription')
            for name, status in zip(names, added):
                check(status, name)
            check(stub.Subscribe(subscription.ISubscriptionServiceSubscribeRequest(
                subscriptionId=handle, sampleRate=100_000), timeout=3)._ReturnValue, 'subscribe')
            info = stub.GetVariableInfos(subscription.ISubscriptionServiceGetVariableInfosRequest(
                subscriptionId=handle), timeout=3)
            check(info._ReturnValue, 'read subscription layout')
            positions = {variable.Name: index for index, variable in enumerate(info.variableInfo)}
            if set(positions) != set(names):
                raise ValueError('PLC returned a different set of subscribed variables')
            order = [positions[name] for name in names]
            request = subscription.ISubscriptionServiceReadValuesRequest(subscriptionId=handle)

            def read():
                reply = stub.ReadValues(request, timeout=2)
                if reply._ReturnValue == errors.DAE_NoData:
                    return ()
                check(reply._ReturnValue, 'read')
                if len(reply.values) != len(order):
                    return ()
                return tuple(reply.values[index] for index in order)

            yield read
        finally:
            with suppress(grpc.RpcError):
                stub.DeleteSubscription(subscription.ISubscriptionServiceDeleteSubscriptionRequest(
                    subscriptionId=handle), timeout=2)


def frame_line(frame, expected, timestamp):
    used, can_id, dlc, sequence, extended, rtr, data = frame.StructValue.StructElements
    if not used.BoolValue or sequence.Uint32Value != expected:
        return None
    width = 8 if extended.BoolValue else 3
    size = dlc.Int16Value
    if not 0 <= size <= 8 or not 0 <= can_id.Int32Value <= (0x1FFFFFFF if width == 8 else 0x7FF):
        return None
    payload = '-' if rtr.BoolValue or not size else ' '.join(
        f'{value.Uint8Value:02X}' for value in data.ArrayValue.ArrayElements[:size])
    kind = ('EXT' if extended.BoolValue else 'STD') + ('/RTR' if rtr.BoolValue else '')
    return f'{timestamp} {expected} {can_id.Int32Value:0{width}X} {kind} {size} {payload}\n'


def collect(read, output, previous):
    values = read()
    if not values or not values[2].HasField('ArrayValue'):
        return previous  # The task may not have produced its first snapshot yet.
    count, index, ring, overrun, bus_off = values
    current = count.Uint32Value
    state = (overrun.BoolValue, bus_off.BoolValue)
    timestamp = utc_now()
    if previous is None or previous[1] != state:
        output.write(f'# {timestamp} plc_rx_overrun={int(state[0])} bus_off={int(state[1])}\n')
    if previous is None or current == previous[0] or current == 0:
        return current, state

    last = previous[0]
    delta = current - last if current >= last else LAST_SEQUENCE - last + current
    if current < last and delta > HISTORY_SIZE:
        output.write(f'# {timestamp} sequence reset or long read gap; resumed at {current}\n')
        return current, state

    frames = ring.ArrayValue.ArrayElements
    if len(frames) != HISTORY_SIZE or not 0 <= index.Int16Value < HISTORY_SIZE:
        raise ValueError('unexpected PLC history size or write index')
    available = min(delta, HISTORY_SIZE)
    missed = delta - available
    for offset in range(available - 1, -1, -1):
        expected = (current - offset - 1) % LAST_SEQUENCE + 1
        slot = (index.Int16Value - offset) % HISTORY_SIZE
        line = frame_line(frames[slot], expected, timestamp)
        if line is None:
            missed += 1
        else:
            output.write(line)
    if missed:
        output.write(f'# {timestamp} logger_missed_frames={missed}\n')
    return current, state


def run(path, socket, prefix, stopped):
    pending = path.with_name(f'.{path.name}.next')
    with path.with_name(f'.{path.name}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = None
        output = None
        deadline = 0.0
        def rotate_if_due():
            nonlocal output, deadline, previous
            now = time.monotonic()
            if now < deadline:
                return
            if output is not None:
                output.close()
                pending.replace(path)
            output = pending.open('w', encoding='utf-8', buffering=1)
            output.write(f'# {utc_now()} start, 60 s; timestamps are PLC UTC read times\n')
            output.write('# timestamp seq can_id_hex frame_type dlc data_hex\n')
            if previous is not None:
                previous = previous[0], None  # Include PLC status in the next completed log.
            deadline = now + WINDOW_SECONDS

        try:
            while not stopped.is_set():
                rotate_if_due()
                try:
                    with snapshots(socket, prefix) as read:
                        while not stopped.is_set():
                            rotate_if_due()
                            previous = collect(read, output, previous)
                            stopped.wait(0.20)
                except (grpc.RpcError, ValueError) as exc:
                    message = exc.details() if isinstance(exc, grpc.RpcError) else str(exc)
                    output.write(f'# {utc_now()} read_error={" ".join(message.splitlines())}\n')
                    stopped.wait(1.0)
        finally:
            if output is not None:
                output.close()
            pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', type=Path, default=Path(__file__).with_name('can.log'))
    parser.add_argument('--socket', default='/run/plcnext/grpc.sock')
    parser.add_argument('--prefix', default='Arp.Plc.Eclr/main12.')
    args = parser.parse_args()
    stopped = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    run(args.log, args.socket, args.prefix, stopped)


if __name__ == '__main__':
    main()
