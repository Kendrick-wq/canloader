"""PLC CAN one-click BMS loader state machine."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable

from .firmware import FirmwareImage, FirmwareSection
from .models import CanFrame, Device
from .protocol import (
    RUN_APPLICATION,
    RUN_LOAD,
    RUN_TRANSMIT,
    STATE_APP_RUNNING,
    STATE_FLASH_FAILED,
    STATE_FLASH_OK,
    STATE_LOAD_PREPARED,
    STATE_LOAD_READY,
    STATE_LOAD_TRANSMIT_FAILED,
    STATE_LOAD_TRANSMIT_OK,
    STATE_LOAD_TRANSMITTING,
    enter_load,
    enter_transmit,
    exit_load,
    exit_transmit,
    parse_device_status,
    reset_devices,
    search_device,
    section_crc,
    section_data,
    section_start,
)


class LoaderError(RuntimeError):
    """The one-click loader could not complete safely."""


@dataclass(slots=True)
class LoaderTiming:
    response_timeout: float = 3.0
    section_timeout: float = 120.0
    final_section_timeout: float = 60.0
    section_send_delay: float = 0.005
    broadcast_delay: float = 0.02
    check_delay: float = 0.03
    final_flash_wait: float = 20.0
    load_settle_delay: float = 3.0
    max_section_retries: int = 20


class DeviceRegistry:
    def __init__(self) -> None:
        self._devices: dict[tuple[int, int], Device] = {}

    def clear(self) -> None:
        self._devices.clear()

    def update_frame(self, frame: CanFrame) -> bool:
        device = parse_device_status(frame)
        if device is None or device.net == 0xFF:
            return False
        self._devices[device.key] = device
        return True

    def matching(self, net: int, ecu: int = 0xFF) -> list[Device]:
        if ecu == 0xFF:
            return [device for device in self._devices.values() if device.net == net]
        device = self._devices.get((net, ecu))
        return [] if device is None else [device]

    def all(self) -> list[Device]:
        return list(self._devices.values())

    def choose_net(self, preferred_net: int | None = None) -> int:
        if preferred_net is not None:
            if not self.matching(preferred_net):
                raise LoaderError(f"no BMS device found on network {preferred_net}")
            return preferred_net
        for device in self._devices.values():
            return device.net
        raise LoaderError("no BMS device detected")


class CanLoader:
    def __init__(
        self,
        backend,
        firmware: FirmwareImage,
        logger,
        preferred_net: int | None = None,
        target_ecu: int = 0xFF,
        timing: LoaderTiming | None = None,
    ) -> None:
        self.backend = backend
        self.firmware = firmware
        self.log = logger
        self.preferred_net = preferred_net
        self.target_ecu = target_ecu
        self.timing = timing or LoaderTiming()
        self.devices = DeviceRegistry()
        self._last_progress = -1

    def run(self) -> None:
        completed = False
        try:
            self.backend.start()
            self._log_status()
            self._send(search_device())
            self._sleep(1.0)
            self._pump()

            net = self.devices.choose_net(self.preferred_net)
            self.log.info(f"Selected BMS network {net}")

            self._prepare_target(net)

            self._send(
                enter_load(net, self.target_ecu, self.firmware.section_count)
            )
            self.log.info(
                f"Entered load mode: net={net}, ecu={self.target_ecu}, "
                f"sections={self.firmware.section_count}"
            )
            self._wait_target_ready(net)
            self._sleep(self.timing.load_settle_delay)
            self._flash_sections(net)
            self._exit_flashing(net)
            completed = True
            self.log.info("CAN firmware upgrade completed")
        finally:
            if not completed:
                self._recover_from_failure()
            self.backend.close()

    def _enter_transmit(self, net: int) -> None:
        for attempt in range(1, 5):
            self._send(enter_transmit(net, 0xFF))
            self._sleep(1.0)
            self._send(search_device())
            self._sleep(1.0)
            self._pump()
            devices = self.devices.matching(net, self.target_ecu)
            if devices and all(device.run_model == RUN_TRANSMIT for device in devices):
                return
            self.log.warning(
                f"Device did not enter transmit mode, retry {attempt}/4"
            )
        raise LoaderError("BMS did not enter transmit mode")

    def _rescan(self, net: int) -> None:
        self.devices.clear()
        self._send(search_device())
        self._sleep(2.0)
        self._pump()
        if not self.devices.matching(net, self.target_ecu):
            raise LoaderError(f"BMS disappeared while rescanning network {net}")

    def _prepare_target(self, net: int) -> None:
        devices = self.devices.matching(net, self.target_ecu)
        if any(device.run_model == RUN_LOAD for device in devices):
            self.log.warning("BMS is in load mode; exiting before restart")
            self._send(exit_load())
            self._sleep(1.0)
            self._rescan(net)
            devices = self.devices.matching(net, self.target_ecu)
        if not devices or any(device.run_model != RUN_TRANSMIT for device in devices):
            self._enter_transmit(net)

    def _wait_target_ready(self, net: int) -> None:
        deadline = time.monotonic() + self.timing.response_timeout
        next_search = 0.0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_search:
                self._send(search_device())
                next_search = now + 0.20
            self._pump()
            devices = self.devices.matching(net, self.target_ecu)
            if devices and all(
                device.run_model == RUN_LOAD
                and device.run_state == STATE_LOAD_READY
                for device in devices
            ):
                return
            self._sleep(self.timing.check_delay)
        raise LoaderError("BMS did not report load-ready state")

    def _flash_sections(self, net: int) -> None:
        for section_index, section in enumerate(self.firmware.sections):
            progress = section_index * 100 // self.firmware.section_count
            if progress != self._last_progress:
                self._last_progress = progress
                self.log.info(
                    f"Progress {progress}%: section {section_index + 1}/"
                    f"{self.firmware.section_count}, address=0x"
                    f"{section.start_address:08X}, length={len(section.data)}"
                )
            self._flash_section(net, section, section_index + 1 == self.firmware.section_count)

    def _flash_section(self, net: int, section: FirmwareSection, is_last: bool) -> None:
        frames = [
            section_data(net, self.target_ecu, section.data, offset, min(5, len(section.data) - offset))
            for offset in range(0, len(section.data), 5)
        ]
        stage_batch = getattr(self.backend, "stage_batch", None)
        staged = stage_batch(frames) if stage_batch is not None else None
        header_ready = False
        for attempt in range(1, self.timing.max_section_retries + 1):
            self._send(
                section_start(
                    net,
                    self.target_ecu,
                    section.start_address,
                    len(section.data),
                    section.crc,
                )
            )
            self._sleep(self.timing.broadcast_delay)
            self._send(search_device(net, self.target_ecu))

            def prepared() -> bool:
                self._pump()
                devices = self.devices.matching(net, self.target_ecu)
                return bool(devices) and all(
                    device.run_model == RUN_LOAD
                    and device.run_state == STATE_LOAD_PREPARED
                    for device in devices
                )

            if self._wait(prepared, self.timing.response_timeout):
                header_ready = True
                break
            self.log.warning(f"Section header not acknowledged, retry {attempt}")
        if not header_ready:
            raise LoaderError("BMS did not acknowledge the section header")

        resend_payload = True
        for attempt in range(1, self.timing.max_section_retries + 1):
            if resend_payload:
                if staged is not None:
                    self.backend.send_staged_batch(staged, timeout=self.timing.section_timeout)
                else:
                    self._send_section_payload(frames)
            self._send(section_crc(net, self.target_ecu, is_last, section.crc))
            self._sleep(self.timing.broadcast_delay)
            if is_last:
                self.log.info("Last section sent; waiting for BMS flash write")
                self._sleep(self.timing.final_flash_wait)
                self.devices.clear()

            outcome = self._wait_section_outcome(
                net,
                self.timing.final_section_timeout if is_last else self.timing.section_timeout,
            )
            if outcome == "next":
                return
            if outcome == "complete":
                return
            if outcome == "crc":
                self.log.info("BMS is still transmitting; resending section CRC")
                resend_payload = False
                self._sleep(0.05)
                continue
            if outcome == "retry":
                self.log.warning(
                    f"BMS reported transmit failure, retry {attempt}/"
                    f"{self.timing.max_section_retries}"
                )
                resend_payload = True
                continue
            raise LoaderError(f"unexpected section result: {outcome}")

        raise LoaderError("BMS failed to flash a section after all retries")

    def _send_section_payload(self, frames: list[CanFrame]) -> None:
        send_batch = getattr(self.backend, "send_batch", None)
        if send_batch is not None:
            send_batch(frames, timeout=self.timing.section_timeout)
        else:
            for frame in frames:
                self._send(frame)
                self._sleep(self.timing.section_send_delay)

    def _wait_section_outcome(self, net: int, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        next_search = 0.0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_search:
                self._send(search_device(net, self.target_ecu))
                next_search = now + 0.10

            self._pump()
            devices = self.devices.matching(net, self.target_ecu)
            if not devices:
                self._sleep(self.timing.check_delay)
                continue
            states = [(device.run_model, device.run_state) for device in devices]
            if any(state == STATE_LOAD_TRANSMIT_FAILED for _, state in states):
                return "retry"
            if any(model == RUN_LOAD and state == STATE_FLASH_FAILED for model, state in states):
                raise LoaderError("BMS reported a flash failure")
            if any(state == STATE_APP_RUNNING for _, state in states):
                return "complete"
            if all(
                model == RUN_LOAD and state == STATE_FLASH_OK
                for model, state in states
            ):
                return "complete"
            if all(
                model == RUN_LOAD and state == STATE_LOAD_TRANSMIT_OK
                for model, state in states
            ):
                return "next"
            if any(
                model == RUN_LOAD
                and state == STATE_LOAD_TRANSMITTING
                for model, state in states
            ):
                return "crc"
            if any(
                model == RUN_LOAD and state == STATE_LOAD_PREPARED
                for model, state in states
            ):
                self._sleep(0.05)
                continue
            self._sleep(self.timing.check_delay)
        raise LoaderError("timed out waiting for BMS section result")

    def _exit_flashing(self, net: int) -> None:
        for attempt in range(1, 21):
            self._send(exit_load())
            self._sleep(0.2)
            self._send(search_device())
            self._sleep(0.2)
            self._pump()
            devices = self.devices.matching(net, self.target_ecu)
            if devices and all(
                device.run_model in {RUN_TRANSMIT, RUN_APPLICATION}
                for device in devices
            ):
                if any(device.run_model == RUN_TRANSMIT for device in devices):
                    self._send(reset_devices())
                    self._sleep(3.0)
                self.devices.clear()
                self._send(search_device())
                self._sleep(5.0)
                self._pump()
                self.log.info("BMS exited load mode and was reset")
                return
            self.log.warning(f"Exit load attempt {attempt}/20 did not complete")
        raise LoaderError("BMS did not leave load mode")

    def _recover_from_failure(self) -> None:
        self.log.warning("Upgrade failed; attempting to restore the BMS state")
        try:
            settle_batch = getattr(self.backend, "settle_interrupted_batch", None)
            if settle_batch is not None:
                settle_batch()
            for _ in range(3):
                self._send(exit_load())
                self._sleep(0.5)
            self._send(search_device())
            self._sleep(1.0)
            self._send(exit_transmit(0xFF, 0xFF))
            self._sleep(0.5)
            self._send(reset_devices())
            self._sleep(3.0)
            self.devices.clear()
            self._send(search_device())
            self._sleep(2.0)
            self.log.info("BMS recovery command sequence completed")
        except Exception as exc:
            self.log.error(f"Failed to restore the BMS state: {exc}")

    def _send(self, frame: CanFrame) -> None:
        self.backend.send(frame, timeout=self.timing.response_timeout)

    def _pump(self) -> None:
        for frame in self.backend.drain_frames():
            self.devices.update_frame(frame)

    def _wait(self, predicate: Callable[[], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            self._sleep(self.timing.check_delay)
        return predicate()

    def _sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self._pump()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.02))

    def _log_status(self) -> None:
        status = getattr(self.backend, "status", None)
        if status is not None:
            self.log.info(
                f"PLC CAN status: rx_ready={status.rx_ready}, "
                f"diag=0x{status.rx_diag:04X}, tx_ready={status.tx_ready}, "
                f"bus_off={status.rx_bus_off}, overrun={status.rx_overrun}"
            )
