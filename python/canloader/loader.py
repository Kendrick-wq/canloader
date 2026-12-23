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


BCMU_BOOT_ADDRESS = 0x50
BCMU_BATCH_SIZES = (32, 16, 8)
BCMU_CLEAN_SECTIONS_BEFORE_SPEEDUP = 6
BCMU_SECTION_CONFIRMATION_WINDOW = 0.15
BCMU_CRC_RETRY_DELAY = 0.30
BCMU_MIN_SUCCESS_REPLIES = 2


@dataclass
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
    mode_exit_delay: float = 0.2
    reset_settle_delay: float = 3.0
    reset_response_timeout: float = 10.0


class DeviceRegistry:
    def __init__(self) -> None:
        self._devices: dict[tuple[int, int], Device] = {}

    def clear(self) -> None:
        self._devices.clear()

    def discard(self, net: int, ecu: int) -> None:
        self._devices.pop((net, ecu), None)

    def update_frame(self, frame: CanFrame) -> Device | None:
        device = parse_device_status(frame)
        if device is None or device.net == 0xFF:
            return None
        self._devices[device.key] = device
        return device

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


def device_status_line(phase: str, device: Device) -> str:
    return (
        f"{phase}: net={device.net}, addr={device.ecu} (0x{device.ecu:02X}), "
        f"chip_type={device.chip_type}, can_num={device.can_num}, "
        f"run_model={device.run_model}, run_state={device.run_state}, "
        f"boot={device.boot_version_text}, app={device.app_version_text}"
    )


def discover_devices(backend, timeout: float, on_device: Callable[[Device], None] | None = None,
                     *, rounds: int = 2) -> list[Device]:
    devices = DeviceRegistry()
    reported: dict[tuple[int, int], Device] = {}
    backend.drain_frames()
    # Space bursts so replies from one network do not collide with the next.
    # Retain replies from both rounds, including devices missed in just one.
    for net, reply_window in ((0xFF, 0.55), (0, 0.55), (1, 1.2)) * rounds:
        if hasattr(backend, "renew_param_filter"):
            backend.renew_param_filter()
        backend.send(search_device(net), timeout=timeout)
        deadline = time.monotonic() + reply_window
        while (remaining := deadline - time.monotonic()) > 0:
            frame = backend.wait_for_frame(min(remaining, 0.05))
            if frame is None:
                continue
            device = devices.update_frame(frame)
            if device is not None and on_device is not None and device != reported.get(device.key):
                on_device(device)
                reported[device.key] = device
    return sorted(devices.all(), key=lambda device: device.key)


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
        self._started_at = time.monotonic()
        self._status_reported_at = {}
        self._progress = 0
        self._retry_count = 0
        self._bcmu_batch_level = 0
        self._bcmu_clean_sections = 0
        self._bcmu_reply_counts: dict[int, int] | None = None

    def _broadcast_bcmu(self, net: int) -> bool:
        return net == 0 and self.target_ecu == 0xFF

    def run(self) -> None:
        completed = False
        recovery_needed = False
        net = None
        self._started_at = time.monotonic()
        self._progress = 0
        self._retry_count = 0
        self._bcmu_batch_level = 0
        self._bcmu_clean_sections = 0
        try:
            self.backend.start()
            self._log_status()
            self._send(search_device())
            self._sleep(1.0)
            self._pump()

            if self.preferred_net is not None and not self.devices.matching(self.preferred_net, self.target_ecu):
                self._send(search_device(self.preferred_net, self.target_ecu))
                self._sleep(1.0)
            net = self.devices.choose_net(self.preferred_net)
            self.log.info(f"Selected BMS network {net}")
            if self._broadcast_bcmu(net):
                # Collect the physical addresses before the bootloaders share one ID.
                for _ in range(2):
                    self._send(search_device(net))
                    self._sleep(0.5)
            targets = self.devices.matching(net, self.target_ecu)
            target_addresses = {device.ecu for device in targets}
            if not target_addresses:
                raise LoaderError(f"no target BMS found on network {net}, addr={self.target_ecu}")
            for device in targets:
                self._log_device_status("Before upgrade", device)

            recovery_needed = True
            self._prepare_target(net)
            flash_targets = {BCMU_BOOT_ADDRESS} if self._broadcast_bcmu(net) else target_addresses
            if self._broadcast_bcmu(net):
                self._report_bcmu_stage(net, "transmit")
                if hasattr(self.backend, "end_param_filter"):
                    self.backend.end_param_filter()
                    self.log.info("BCMU transmit confirmed; upgrade receive filter released before flashing")

            self._send(
                enter_load(net, self.target_ecu, self.firmware.section_count)
            )
            self.log.info(
                f"Entered load mode: net={net}, ecu={self.target_ecu}, "
                f"sections={self.firmware.section_count}"
            )
            self._wait_target_ready(net, flash_targets)
            if self._broadcast_bcmu(net):
                self._report_bcmu_stage(net, "flashing")
                self.log.info(f"BCMU section confirmation window: {BCMU_SECTION_CONFIRMATION_WINDOW * 1000:.0f} ms")
            self._log_progress(0)
            if not self._broadcast_bcmu(net):
                target_addresses.update(device.ecu for device in self.devices.matching(net, self.target_ecu))
            self._sleep(self.timing.load_settle_delay)
            self._flash_sections(net, flash_targets)
            # The normal exit sequence controls when a reset is safe to send.
            recovery_needed = False
            self._finish_upgrade(net, target_addresses)
            completed = True
            self._log_progress(100)
            if self._broadcast_bcmu(net):
                self.log.info("BCMU_STAGE verified")
            self.log.info("CAN firmware upgrade completed")
        finally:
            if not completed:
                self._log_progress(self._progress, failed=True)
            if recovery_needed and net is not None:
                self._recover_from_failure(net)
            try:
                if hasattr(self.backend, "end_param_filter"):
                    self.backend.end_param_filter()
            finally:
                self.backend.close()

    def _enter_transmit(self, net: int) -> None:
        for attempt in range(1, 5):
            if attempt > 1:
                self._retry_count += 1
            self._send(enter_transmit(net, self.target_ecu if self.preferred_net is not None else 0xFF))
            self._sleep(1.0)
            if self._broadcast_bcmu(net):
                self.backend.drain_frames()
                self.devices.clear()
                for _ in range(3):
                    self._send(search_device(net))
                    self._sleep(0.4)
                devices = self.devices.matching(net)
                for device in devices:
                    self._log_device_status(f"Transmit probe {attempt}", device)
                if (len(devices) == 1 and devices[0].ecu == BCMU_BOOT_ADDRESS
                        and devices[0].run_model == RUN_TRANSMIT):
                    return
                self.log.warning(f"BCMU transmit attempt {attempt}: expected only address 80 in transmit mode")
                continue
            self._send(search_device())
            self._sleep(1.0)
            self._pump()
            devices = self.devices.matching(net, self.target_ecu)
            if devices and all(device.run_model == RUN_TRANSMIT for device in devices):
                return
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
            self._send(exit_load(*self._control_target(net)))
            self._sleep(1.0)
            self._rescan(net)
            devices = self.devices.matching(net, self.target_ecu)
        if not devices or any(device.run_model != RUN_TRANSMIT for device in devices):
            self._enter_transmit(net)
        elif self._broadcast_bcmu(net) and {d.ecu for d in devices} != {BCMU_BOOT_ADDRESS}:
            raise LoaderError("Unexpected BCMU addresses in transmit mode")

    def _wait_target_ready(self, net: int, targets: set[int]) -> None:
        deadline = time.monotonic() + self.timing.response_timeout
        next_search = 0.0
        request = self._flash_status_request(net)
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_search:
                self._send(request)
                next_search = now + 0.20
            self._pump()
            devices = self._flash_devices(net)
            if targets.issubset(device.ecu for device in devices) and all(
                device.run_model == RUN_LOAD
                and device.run_state == STATE_LOAD_READY
                for device in devices
            ):
                return
            self._sleep(self.timing.check_delay)
        raise LoaderError("BMS did not report load-ready state")

    def _flash_devices(self, net: int) -> list[Device]:
        address = BCMU_BOOT_ADDRESS if self._broadcast_bcmu(net) else self.target_ecu
        return self.devices.matching(net, address)

    def _report_bcmu_stage(self, net: int, stage: str) -> None:
        device, = self._flash_devices(net)
        self._log_device_status("Device status", device)
        self.log.info(f"BCMU_STAGE {stage}")

    def _flash_status_request(self, net: int) -> CanFrame:
        return search_device(net) if net in (0, 1) else search_device()

    def _flash_sections(self, net: int, targets: set[int]) -> None:
        total = self.firmware.section_count
        for index, section in enumerate(self.firmware.sections, 1):
            is_last = index == total
            self._flash_section(net, section, is_last, targets if is_last else None, index=index)
            progress = min(99, index * 100 // total)
            if progress > self._progress:
                self._log_progress(progress)

    def _log_progress(self, percent: int, *, failed: bool = False) -> None:
        self._progress = percent
        elapsed = time.monotonic() - self._started_at
        statistics = f"retries={self._retry_count}, elapsed={elapsed:.1f}s"
        if failed:
            position = f"at {percent}%" if percent else "before 1%"
            self.log.warning(f"Upgrade stopped {position}, {statistics}")
        else:
            self.log.info(f"Progress {percent}%, {statistics}")

    def _log_device_status(self, phase: str, device: Device) -> None:
        self.log.info(device_status_line(phase, device))

    def _prepare_section(self, net: int, section: FirmwareSection) -> None:
        bcmu = self._broadcast_bcmu(net)
        request = self._flash_status_request(net)

        def prepared() -> bool:
            self._pump()
            devices = self._flash_devices(net)
            return bool(devices) and all(
                device.run_model == RUN_LOAD and device.run_state == STATE_LOAD_PREPARED
                for device in devices
            )

        for attempt in range(1, self.timing.max_section_retries + 1):
            if attempt > 1:
                self._retry_count += 1
            if bcmu:
                self._pump()
                self.devices.discard(net, BCMU_BOOT_ADDRESS)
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
            self._send(request)
            if self._wait(prepared, self.timing.response_timeout):
                return
        raise LoaderError(f"BMS did not acknowledge the section header at 0x{section.start_address:08X}")

    def _flash_section(
        self, net: int, section: FirmwareSection, is_last: bool,
        final_targets: set[int] | None = None, *, index: int = 1,
    ) -> None:
        frames = [
            section_data(net, self.target_ecu, section.data, offset, min(5, len(section.data) - offset))
            for offset in range(0, len(section.data), 5)
        ]
        bcmu = self._broadcast_bcmu(net)
        diagnostics = getattr(self.backend, "receive_diagnostics", None) if bcmu else None
        before = diagnostics() if diagnostics else {}
        stage_batch = getattr(self.backend, "stage_batch", None)
        batch_size = BCMU_BATCH_SIZES[self._bcmu_batch_level] if bcmu else (32 if net == 1 else None)
        staged = stage_batch(frames) if stage_batch is not None and batch_size is None else None
        self._prepare_section(net, section)
        resend_payload = True
        rejected = False
        for attempt in range(1, self.timing.max_section_retries + 1):
            if attempt > 1:
                self._retry_count += 1
            if resend_payload:
                if batch_size is not None:
                    self._send_paced_bcmu_payload(frames, batch_size)
                elif staged is not None:
                    self.backend.send_staged_batch(staged, timeout=self.timing.section_timeout)
                else:
                    self._send_section_payload(frames)
            if bcmu:
                self._pump()
                self.devices.discard(net, BCMU_BOOT_ADDRESS)
            elif net == 1:
                self._pump()
                for device in self._flash_devices(net):
                    self.devices.discard(net, device.ecu)
            self._bcmu_reply_counts = {} if bcmu and not is_last else None
            try:
                self._send(section_crc(net, self.target_ecu, is_last, section.crc))
                self._sleep(self.timing.broadcast_delay)
                if is_last:
                    self._sleep(self.timing.final_flash_wait)
                    self.devices.clear()

                outcome = self._wait_section_outcome(
                    net,
                    self.timing.final_section_timeout if is_last else self.timing.section_timeout,
                    final_targets,
                )
            finally:
                replies = self._bcmu_reply_counts
                self._bcmu_reply_counts = None
            if bcmu and outcome == "complete" and not is_last:
                raise LoaderError(f"BCMU left section transfer before acknowledging section {index}")
            if outcome in ("next", "complete"):
                if bcmu:
                    self._record_bcmu_section_result(index, rejected, batch_size, replies)
                return
            if outcome == "crc":
                resend_payload = False
                self._sleep(0.05)
                continue
            if outcome == "retry":
                if bcmu:
                    rejected = True
                    after = diagnostics() if diagnostics else {}
                    deltas = {
                        key: after[key] - before[key] for key in
                        ("fifo_overruns", "controller_overruns", "history_misses", "queue_drops")
                        if key in before and key in after
                    }
                    self.log.warning(
                        f"BCMU section {index} rejected: address=0x{section.start_address:08X}, "
                        f"length={len(section.data)}, crc=0x{section.crc:04X}, frames={len(frames)}, "
                        f"attempt={attempt}, batch={batch_size or len(frames)}, "
                        f"status replies={replies}, RX deltas={deltas}"
                    )
                    before = after
                    # The bootloader retains the rejected section until its
                    # payload is replayed from offset zero.
                    self._bcmu_batch_level = min(self._bcmu_batch_level + 1, len(BCMU_BATCH_SIZES) - 1)
                    batch_size = BCMU_BATCH_SIZES[self._bcmu_batch_level]
                resend_payload = True
                continue
            raise LoaderError(f"unexpected section result: {outcome}")

        raise LoaderError(f"BMS failed to flash section {index} at 0x{section.start_address:08X} after all retries")

    def _record_bcmu_section_result(
        self, index: int, rejected: bool, batch_size: int | None, replies: dict[int, int] | None,
    ) -> None:
        self.log.info(f"BCMU section {index} confirmed: batch={batch_size}, status replies={replies}")
        if rejected:
            self._bcmu_clean_sections = 0
            self.log.info(f"BCMU section {index} accepted after paced retransmission: "
                          f"batch={batch_size}, status replies={replies}")
        elif self._bcmu_batch_level:
            self._bcmu_clean_sections += 1
            if self._bcmu_clean_sections >= BCMU_CLEAN_SECTIONS_BEFORE_SPEEDUP:
                self._bcmu_batch_level -= 1
                self._bcmu_clean_sections = 0
                batch = BCMU_BATCH_SIZES[self._bcmu_batch_level] or "full section"
                self.log.info(f"BCMU section {index} accepted; next section will try batch={batch}")

    def _send_paced_bcmu_payload(self, frames: list[CanFrame], batch_size: int) -> None:
        send_batch = getattr(self.backend, "send_batch", None)
        if send_batch is None:
            self._send_section_payload(frames)
            return
        deadline = time.monotonic() + self.timing.section_timeout
        for offset in range(0, len(frames), batch_size):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LoaderError(f"BCMU paced transfer timed out at frame {offset}")
            batch = frames[offset : offset + batch_size]
            send_batch(batch, timeout=remaining)
            if offset + len(batch) < len(frames):
                self._sleep(self.timing.section_send_delay)

    def _send_section_payload(self, frames: list[CanFrame]) -> None:
        send_batch = getattr(self.backend, "send_batch", None)
        if send_batch is not None:
            send_batch(frames, timeout=self.timing.section_timeout)
        else:
            for frame in frames:
                self._send(frame)
                self._sleep(self.timing.section_send_delay)

    def _wait_section_outcome(
        self, net: int, timeout: float, final_targets: set[int] | None = None
    ) -> str:
        started = time.monotonic()
        deadline = started + timeout
        next_search = 0.0
        request = self._flash_status_request(net)
        replies = self._bcmu_reply_counts
        confirmed_at = None
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_search:
                self._send(request)
                next_search = now + 0.10

            self._pump()
            devices = self._flash_devices(net)
            if not devices:
                self._sleep(self.timing.check_delay)
                continue
            states = [(device.run_model, device.run_state) for device in devices]
            if replies is not None:
                if confirmed_at is None and replies.get(STATE_LOAD_TRANSMIT_OK):
                    confirmed_at = now
                if replies.get(STATE_FLASH_FAILED):
                    raise LoaderError("BCMU reported a flash failure")
                if replies.get(STATE_LOAD_TRANSMIT_FAILED):
                    return "retry"
            if any(state == STATE_LOAD_TRANSMIT_FAILED for _, state in states):
                return "retry"
            if any(model == RUN_LOAD and state == STATE_FLASH_FAILED for model, state in states):
                raise LoaderError("BMS reported a flash failure")
            if final_targets is not None:
                flashed = {
                    device.ecu for device in devices
                    if (device.run_model, device.run_state) in {
                        (RUN_LOAD, STATE_FLASH_OK), (RUN_APPLICATION, STATE_APP_RUNNING)
                    }
                }
                if final_targets.issubset(flashed):
                    return "complete"
            elif any(state == STATE_APP_RUNNING for _, state in states) or all(
                model == RUN_LOAD and state == STATE_FLASH_OK for model, state in states
            ):
                return "complete"
            if final_targets is None and all(
                model == RUN_LOAD and state == STATE_LOAD_TRANSMIT_OK
                for model, state in states
            ):
                if replies is None:
                    return "next"
                # Every cluster in forwarding mode shares the same source
                # address. Allow time for a conflicting reply to arrive.
                if (now - confirmed_at >= BCMU_SECTION_CONFIRMATION_WINDOW
                    and replies.get(STATE_LOAD_TRANSMIT_OK, 0) >= BCMU_MIN_SUCCESS_REPLIES):
                    return "next"
                self._sleep(self.timing.check_delay)
                continue
            if replies is not None and confirmed_at is not None:
                # A transmitting reply can arrive after another bootloader has
                # confirmed the CRC. Keep polling without resending that CRC.
                self._sleep(self.timing.check_delay)
                continue
            if any(
                model == RUN_LOAD
                and state == STATE_LOAD_TRANSMITTING
                for model, state in states
            ):
                if (replies is not None or net == 1) and now - started < BCMU_CRC_RETRY_DELAY:
                    self._sleep(self.timing.check_delay)
                    continue
                return "crc"
            if any(
                model == RUN_LOAD and state == STATE_LOAD_PREPARED
                for model, state in states
            ):
                self._sleep(0.05)
                continue
            self._sleep(self.timing.check_delay)
        raise LoaderError("timed out waiting for BMS section result")

    def _finish_upgrade(self, net: int, targets: set[int]) -> None:
        control = self._control_target(net)
        boot_targets = {BCMU_BOOT_ADDRESS} if self._broadcast_bcmu(net) else targets
        self._confirm_exit(net, boot_targets, exit_load(*control), {RUN_TRANSMIT, RUN_APPLICATION}, "Exit load")
        transmit_exit = exit_transmit() if self.preferred_net is None else exit_transmit(*control)
        running = self._confirm_exit(net, targets, transmit_exit, {RUN_APPLICATION}, "Exit transmit")
        if self._broadcast_bcmu(net):
            self.log.info("BCMU_STAGE checking")
        for device in running:
            self._log_device_status("Before reset", device)

        self._send(reset_devices(*control))
        self.log.info(f"Reset command sent after confirming all {len(targets)} target devices")
        self._sleep(self.timing.reset_settle_delay)
        self._pump()
        self.devices.clear()

        deadline = time.monotonic() + self.timing.reset_response_timeout
        verified: list[Device] = []
        while time.monotonic() < deadline:
            self._send(self._flash_status_request(net))
            self._sleep(min(0.25, max(0.0, deadline - time.monotonic())))
            verified = [
                device for device in self.devices.matching(net, self.target_ecu)
                if device.ecu in targets
                and device.run_model == RUN_APPLICATION and device.run_state == STATE_APP_RUNNING
            ]
            if len(verified) == len(targets):
                break

        self.log.info(f"After reset: {len(verified)}/{len(targets)} target devices confirmed online")
        for device in sorted(verified, key=lambda device: device.ecu):
            self._log_device_status("After reset", device)
        if len(verified) != len(targets):
            missing = sorted(targets.difference(device.ecu for device in verified))
            raise LoaderError(f"Post-reset application versions not confirmed: net={net}, addresses={missing}")
        if self._broadcast_bcmu(net) and len({device.app_version for device in verified}) > 1:
            raise LoaderError("BCMU application versions differ after reset. Check the per-cluster version log.")

    def _confirm_exit(
        self, net: int, targets: set[int], command: CanFrame, models: set[int], phase: str
    ) -> list[Device]:
        collect_clusters = self._broadcast_bcmu(net) and models == {RUN_APPLICATION}
        for attempt in range(1, 21):
            if not collect_clusters or (attempt - 1) % 5 == 0:
                if attempt > 1:
                    self._retry_count += 1
                self.backend.drain_frames()
                self.devices.clear()
                self._send(command)
            self._sleep(self.timing.mode_exit_delay)
            self._send(search_device(net) if collect_clusters else search_device())
            self._sleep(self.timing.mode_exit_delay)
            if collect_clusters:
                # A missed discovery response must not exclude a returning cluster.
                targets.update(d.ecu for d in self.devices.matching(net) if d.run_model == RUN_APPLICATION)
            confirmed = [
                device for device in self.devices.matching(net, self.target_ecu)
                if device.ecu in targets and device.run_model in models
            ]
            if len(confirmed) == len(targets) and (not collect_clusters or (attempt - 1) % 5 >= 2):
                self.log.info(f"{phase}: {len(confirmed)}/{len(targets)} target devices confirmed")
                return sorted(confirmed, key=lambda device: device.ecu)
        missing = sorted(targets.difference(device.ecu for device in confirmed))
        raise LoaderError(
            f"{phase}: {len(confirmed)}/{len(targets)} confirmed; net={net}, unconfirmed addresses={missing}"
        )

    def _control_target(self, net: int) -> tuple[int, int]:
        # Preserve legacy auto-detect behavior. Explicit jobs scope all control writes.
        return (0xFF, 0xFF) if self.preferred_net is None else (net, self.target_ecu)

    def _recover_from_failure(self, net: int) -> None:
        self.log.warning("Upgrade failed; attempting to restore the BMS state")
        control = self._control_target(net)
        try:
            settle_batch = getattr(self.backend, "settle_interrupted_batch", None)
            if settle_batch is not None:
                settle_batch()
            for _ in range(3):
                self._send(exit_load(*control))
                self._sleep(0.5)
            self._send(search_device())
            self._sleep(1.0)
            self._send(exit_transmit(*control))
            self._sleep(0.5)
            self._send(reset_devices(*control))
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
        if hasattr(self.backend, "renew_param_filter"):
            self.backend.renew_param_filter()
        for frame in self.backend.drain_frames():
            device = self.devices.update_frame(frame)
            if device is None:
                continue
            replies = self._bcmu_reply_counts
            if replies is not None and device.key == (0, BCMU_BOOT_ADDRESS) and device.run_model == RUN_LOAD:
                replies[device.run_state] = replies.get(device.run_state, 0) + 1
            now = time.monotonic()
            previous, stamp = self._status_reported_at.get(device.key, (None, 0))
            if previous != device or now - stamp >= 5:
                self._status_reported_at[device.key] = (device, now)
                self._log_device_status("Device status", device)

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
