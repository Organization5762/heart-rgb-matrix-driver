"""Run the single supported RP1 display scanner from installed assets."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from types import FrameType
from typing import Final, Protocol, cast

from ._system import require_pi5_hardware, require_root
from .contract import hardware_contract
from .install import INSTALL_PREFIX, MANIFEST_NAME

_HARDWARE_CONTRACT: Final = hardware_contract()
DEFAULT_INSTALL_ROOT: Final[Path] = Path("/") / INSTALL_PREFIX
DEFAULT_DEVICE_PATH: Final[Path] = Path("/dev/rp1-hub75")
SUPPORTED_PWM_BITS: Final[tuple[int, ...]] = _HARDWARE_CONTRACT.pwm_bits
SUPPORTED_SCANNER_PROFILE: Final[str] = _HARDWARE_CONTRACT.profile
START_MAGIC: Final[int] = 0x48553537
STATUS_OFFSET: Final[int] = 0xF000
FRAME_COUNTER_OFFSET: Final[int] = 0xF004
CONTROL_OFFSET: Final[int] = 0xF008
READY_STATUS: Final[set[int]] = {0x52385032, 0x444D4350, 0x444D5348}
STOPPED_STATUS: Final[int] = 0x53544F50
EXPECTED_SLOT_HIGH: Final[int] = 0x00000010
SLOT_METADATA_OFFSET: Final[int] = 16
SCANNER_GPIO_PINS: Final[tuple[int, ...]] = tuple(pin.gpio for pin in _HARDWARE_CONTRACT.pins)
CORE1_RESET_MASK: Final[int] = 1 << 31


@dataclass(frozen=True, slots=True)
class ScannerPaths:
    install_root: Path
    device: Path = DEFAULT_DEVICE_PATH

    @property
    def assets(self) -> Path:
        return self.install_root / "assets/scanner"

    @property
    def bin(self) -> Path:
        return self.install_root / "bin"

    @property
    def manifest(self) -> Path:
        return self.install_root / MANIFEST_NAME

    def payload(self, pwm_bits: int) -> Path:
        return self.assets / f"scanner_pwm{pwm_bits}.bin"

    @property
    def launcher_payload(self) -> Path:
        return self.assets / "rp1_core1_launch_fwcall.bin"

    def helper(self, name: str) -> Path:
        return self.bin / name


@dataclass(frozen=True, slots=True)
class ScannerCleanupEvidence:
    reset_register: str
    status: str
    control: str
    output_enable_state: str
    verified: bool


@dataclass(frozen=True, slots=True)
class ScannerResult:
    profile: str
    pwm_bits: int
    frame_slot_offset: int
    slot_metadata: str
    start_status: str
    counter_start: int
    counter_end: int
    counter_delta: int
    elapsed_seconds: float
    payload_sha256: str
    payload_source_sha256: str
    cleanup: ScannerCleanupEvidence
    interrupted: bool


class ScannerOperations(Protocol):
    def launch(self, paths: ScannerPaths, pwm_bits: int) -> None: ...

    def read_word(self, paths: ScannerPaths, offset: int) -> int: ...

    def write_word(self, paths: ScannerPaths, offset: int, value: int) -> None: ...

    def stop_and_blank(self, paths: ScannerPaths) -> ScannerCleanupEvidence: ...


class HardwareScannerOperations:
    """Execute the installed `/dev/mem` helpers after explicit preflight."""

    def launch(self, paths: ScannerPaths, pwm_bits: int) -> None:
        subprocess.run(
            (
                str(paths.helper("rp1_core1_launch_mem")),
                "-l",
                str(paths.launcher_payload),
                str(paths.payload(pwm_bits)),
            ),
            check=True,
        )

    def read_word(self, paths: ScannerPaths, offset: int) -> int:
        result = subprocess.run(
            (str(paths.helper("rp1_sram_read32")), hex(offset)),
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        return int(result.stdout.strip(), 0)

    def write_word(self, paths: ScannerPaths, offset: int, value: int) -> None:
        subprocess.run(
            (str(paths.helper("rp1_sram_poke32")), hex(offset), hex(value)),
            check=True,
        )

    def stop_and_blank(self, paths: ScannerPaths) -> ScannerCleanupEvidence:
        errors: list[BaseException] = []
        reset_register = 0
        try:
            reset_result = subprocess.run(
                (str(paths.helper("rp1_core1_launch_mem")), "-R"),
                check=True,
                capture_output=True,
                encoding="utf-8",
            )
            reset_register = _parse_reset_register(reset_result.stdout)
            if reset_register & CORE1_RESET_MASK == 0:
                errors.append(
                    RuntimeError(
                        "RP1 scanner cleanup did not observe core1 held in reset: "
                        f"reset={hex(reset_register)}."
                    )
                )
        except BaseException as error:
            errors.append(error)

        for gpio in SCANNER_GPIO_PINS:
            command: tuple[str, ...]
            if gpio == _HARDWARE_CONTRACT.pins[0].gpio:
                command = ("pinctrl", "set", str(gpio), "op", "pn", "dh")
            else:
                command = ("pinctrl", "set", str(gpio), "no", "pn")
            try:
                subprocess.run(command, check=True)
            except BaseException as error:
                errors.append(error)
        status = -1
        control = -1
        try:
            status = self.read_word(paths, STATUS_OFFSET)
            control = self.read_word(paths, CONTROL_OFFSET)
            if status != STOPPED_STATUS or control != 0:
                errors.append(
                    RuntimeError(
                        "RP1 scanner cleanup postcondition failed: "
                        f"status={hex(status)} control={hex(control)}."
                    )
                )
        except BaseException as error:
            errors.append(error)
        pin_state = ""
        try:
            pin_state = subprocess.run(
                ("pinctrl", "get", str(_HARDWARE_CONTRACT.pins[0].gpio)),
                check=True,
                capture_output=True,
                encoding="utf-8",
            ).stdout.strip()
            normalized_pin_state = pin_state.lower()
            padded_state = f" {normalized_pin_state} "
            is_output = " op " in padded_state or "output" in normalized_pin_state
            is_high = " dh " in padded_state or " hi " in padded_state
            if not is_output or not is_high:
                errors.append(
                    RuntimeError(f"RP1 scanner OE blank verification failed: {pin_state!r}.")
                )
        except BaseException as error:
            errors.append(error)
        if errors:
            raise BaseExceptionGroup("RP1 scanner cleanup did not complete safely.", errors)
        return ScannerCleanupEvidence(
            reset_register=hex(reset_register),
            status=hex(status),
            control=hex(control),
            output_enable_state=pin_state,
            verified=True,
        )


class SimulatedScannerOperations:
    """Explicit hardware-free scanner lifecycle used by installed qualification."""

    def __init__(
        self,
        *,
        pwm_bits: int,
        frame_slot_offset: int,
        fail_stage: str | None = None,
    ) -> None:
        self._pwm_bits = pwm_bits
        self._frame_slot_offset = frame_slot_offset
        self._fail_stages = frozenset(stage for stage in (fail_stage or "").split(",") if stage)
        self._words = {
            frame_slot_offset: 0x12340000,
            frame_slot_offset + 4: EXPECTED_SLOT_HIGH,
            frame_slot_offset + SLOT_METADATA_OFFSET: _HARDWARE_CONTRACT.slot_metadata_base
            | pwm_bits,
            FRAME_COUNTER_OFFSET: 0,
        }
        self.cleanup_count = 0

    def launch(self, paths: ScannerPaths, pwm_bits: int) -> None:
        del paths
        if pwm_bits != self._pwm_bits:
            raise ValueError(f"Simulation configured for PWM {self._pwm_bits}, got {pwm_bits}.")
        if "launch" in self._fail_stages:
            raise RuntimeError("Injected scanner launch failure.")
        self._words[STATUS_OFFSET] = min(READY_STATUS)
        if "status" in self._fail_stages:
            self._words[STATUS_OFFSET] = 0

    def read_word(self, paths: ScannerPaths, offset: int) -> int:
        del paths
        if offset == FRAME_COUNTER_OFFSET and self._words.get(CONTROL_OFFSET) == START_MAGIC:
            self._words[offset] = self._words.get(offset, 0) + 1
        return self._words.get(offset, 0)

    def write_word(self, paths: ScannerPaths, offset: int, value: int) -> None:
        del paths
        if "start" in self._fail_stages:
            raise RuntimeError("Injected scanner start failure.")
        self._words[offset] = value

    def stop_and_blank(self, paths: ScannerPaths) -> ScannerCleanupEvidence:
        del paths
        self.cleanup_count += 1
        self._words[CONTROL_OFFSET] = 0
        self._words[STATUS_OFFSET] = STOPPED_STATUS
        if "cleanup" in self._fail_stages:
            raise RuntimeError("Injected scanner cleanup failure.")
        return ScannerCleanupEvidence(
            reset_register=hex(CORE1_RESET_MASK),
            status=hex(STOPPED_STATUS),
            control=hex(0),
            output_enable_state="gpio 18: op dh",
            verified=True,
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the installed regular P0/P1 chain2 scanner.")
    parser.add_argument("command", choices=("preflight", "run", "stop"))
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--install-root", type=Path, default=DEFAULT_INSTALL_ROOT)
    parser.add_argument("--device", type=Path, default=DEFAULT_DEVICE_PATH)
    parser.add_argument(
        "--pwm-bits",
        type=int,
        choices=SUPPORTED_PWM_BITS,
        default=int(os.getenv("HEART_RP1_HUB75_PWM_BITS", "11")),
    )
    parser.add_argument(
        "--frame-slot-offset",
        type=lambda value: int(value, 0),
        default=int(
            os.getenv(
                "HEART_RP1_HUB75_FRAME_SLOT_OFFSET",
                hex(_HARDWARE_CONTRACT.frame_slot_offset),
            ),
            0,
        ),
    )
    parser.add_argument(
        "--seconds",
        type=float,
        default=float(os.getenv("HEART_RP1_HUB75_SCANNER_SECONDS", "86400")),
    )
    args = parser.parse_args(argv)
    _validate_runtime_options(args.frame_slot_offset, args.seconds)
    paths = ScannerPaths(args.install_root, args.device)
    if args.command == "preflight":
        source_hash, payload_hash = validate_scanner_paths(paths, args.pwm_bits)
        print(
            json.dumps(
                {
                    "device": str(paths.device),
                    "frame_slot_offset": hex(args.frame_slot_offset),
                    "install_root": str(paths.install_root),
                    "payload_sha256": payload_hash,
                    "payload_source_sha256": source_hash,
                    "profile": SUPPORTED_SCANNER_PROFILE,
                    "pwm_bits": args.pwm_bits,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    if not args.execute:
        parser.error(f"{args.command} requires --execute")

    operations: ScannerOperations
    if args.simulate:
        operations = SimulatedScannerOperations(
            pwm_bits=args.pwm_bits,
            frame_slot_offset=args.frame_slot_offset,
        )
    else:
        validate_hardware_access(paths)
        operations = HardwareScannerOperations()

    if args.command == "stop":
        print(json.dumps(asdict(operations.stop_and_blank(paths)), indent=2, sort_keys=True))
        return 0
    source_hash, payload_hash = validate_scanner_paths(paths, args.pwm_bits)
    result = run_scanner(
        paths,
        pwm_bits=args.pwm_bits,
        frame_slot_offset=args.frame_slot_offset,
        seconds=args.seconds,
        operations=operations,
        source_hash=source_hash,
        payload_hash=payload_hash,
    )
    print(json.dumps(asdict(result), indent=2, sort_keys=True))
    return 0


def validate_scanner_paths(paths: ScannerPaths, pwm_bits: int) -> tuple[str, str]:
    if pwm_bits not in SUPPORTED_PWM_BITS:
        raise ValueError(f"Unsupported scanner PWM bits {pwm_bits}.")
    required = (
        paths.manifest,
        paths.payload(pwm_bits),
        paths.launcher_payload,
        paths.helper("rp1_core1_launch_mem"),
        paths.helper("rp1_sram_poke32"),
        paths.helper("rp1_sram_read32"),
    )
    missing = tuple(path for path in required if not path.is_file())
    if missing:
        joined = ", ".join(str(path) for path in missing)
        raise RuntimeError(f"RP1 scanner preflight is missing: {joined}.")

    manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
    outputs = manifest.get("built_outputs", {})
    payload_relative = f"assets/scanner/scanner_pwm{pwm_bits}.bin"
    source_relative = f"scanner/scanner_pwm{pwm_bits}.s"
    expected_payload_hash = outputs.get(payload_relative)
    expected_source_hash = _planned_asset_hash(manifest, source_relative)
    if not isinstance(expected_payload_hash, str) or not isinstance(expected_source_hash, str):
        raise RuntimeError(
            f"Install manifest lacks source/output hashes for scanner PWM {pwm_bits}."
        )
    payload_hash = _sha256(paths.payload(pwm_bits))
    source_hash = _sha256(paths.assets / f"scanner_pwm{pwm_bits}.s")
    if payload_hash != expected_payload_hash or source_hash != expected_source_hash:
        raise RuntimeError(
            "Scanner provenance mismatch: "
            f"source observed={source_hash} expected={expected_source_hash}; "
            f"payload observed={payload_hash} expected={expected_payload_hash}."
        )
    return source_hash, payload_hash


def validate_hardware_access(paths: ScannerPaths) -> None:
    require_pi5_hardware()
    require_root()
    missing = [path for path in (paths.device, Path("/dev/mem")) if not path.exists()]
    if missing:
        joined = ", ".join(str(path) for path in missing)
        raise RuntimeError(f"RP1 scanner hardware devices are missing: {joined}.")
    if shutil.which("pinctrl") is None:
        raise RuntimeError("RP1 scanner cleanup requires the installed pinctrl executable.")


def run_scanner(
    paths: ScannerPaths,
    *,
    pwm_bits: int,
    frame_slot_offset: int,
    seconds: float,
    operations: ScannerOperations,
    source_hash: str,
    payload_hash: str,
    stop_event: threading.Event | None = None,
) -> ScannerResult:
    """Run one scanner session and always reset core1 and blank OE afterward."""

    _validate_runtime_options(frame_slot_offset, seconds)
    event = stop_event or threading.Event()
    cleanup: ScannerCleanupEvidence | None = None
    interrupted = False
    primary_error: BaseException | None = None
    status = 0
    slot_metadata = 0
    counter_start = 0
    counter_end = 0
    elapsed = 0.0
    try:
        with _signal_stop_event(event):
            operations.launch(paths, pwm_bits)
            status = operations.read_word(paths, STATUS_OFFSET)
            if status not in READY_STATUS:
                expected = ", ".join(hex(value) for value in sorted(READY_STATUS))
                raise RuntimeError(
                    f"RP1 scanner status mismatch: observed {hex(status)}, "
                    f"expected one of {expected}."
                )
            slot_metadata = _wait_for_frame_slot(
                paths,
                operations,
                frame_slot_offset,
                pwm_bits,
                stop_event=event,
            )
            operations.write_word(paths, CONTROL_OFFSET, START_MAGIC)
            counter_start = operations.read_word(paths, FRAME_COUNTER_OFFSET)
            start_time = time.monotonic()
            deadline = start_time + seconds
            while not event.is_set() and time.monotonic() < deadline:
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            interrupted = event.is_set()
            elapsed = time.monotonic() - start_time
            counter_end = operations.read_word(paths, FRAME_COUNTER_OFFSET)
    except BaseException as error:
        primary_error = error
    try:
        cleanup = operations.stop_and_blank(paths)
    except BaseException as cleanup_error:
        if primary_error is not None:
            raise BaseExceptionGroup(
                "RP1 scanner session and verified cleanup both failed.",
                [primary_error, cleanup_error],
            ) from None
        raise
    if primary_error is not None:
        raise primary_error
    if cleanup is None:
        raise RuntimeError("RP1 scanner cleanup returned no verification evidence.")

    return ScannerResult(
        profile=SUPPORTED_SCANNER_PROFILE,
        pwm_bits=pwm_bits,
        frame_slot_offset=frame_slot_offset,
        slot_metadata=hex(slot_metadata),
        start_status=hex(status),
        counter_start=counter_start,
        counter_end=counter_end,
        counter_delta=(counter_end - counter_start) & 0xFFFFFFFF,
        elapsed_seconds=elapsed,
        payload_sha256=payload_hash,
        payload_source_sha256=source_hash,
        cleanup=cleanup,
        interrupted=interrupted,
    )


def _wait_for_frame_slot(
    paths: ScannerPaths,
    operations: ScannerOperations,
    offset: int,
    pwm_bits: int,
    *,
    timeout: float = 120.0,
    stop_event: threading.Event,
) -> int:
    expected_metadata = _HARDWARE_CONTRACT.slot_metadata_base | pwm_bits
    deadline = time.monotonic() + timeout
    low = 0
    high = 0
    metadata = 0
    while time.monotonic() <= deadline and not stop_event.is_set():
        low = operations.read_word(paths, offset)
        high = operations.read_word(paths, offset + 4)
        metadata = operations.read_word(paths, offset + SLOT_METADATA_OFFSET)
        if low != 0 and high == EXPECTED_SLOT_HIGH and metadata == expected_metadata:
            return metadata
        time.sleep(0.05)
    raise RuntimeError(
        "Timed out waiting for a compatible RP1 frame slot: "
        f"offset={hex(offset)} low={hex(low)} high={hex(high)} "
        f"metadata={hex(metadata)} expected_metadata={hex(expected_metadata)}."
    )


@contextmanager
def _signal_stop_event(stop_event: threading.Event) -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    previous: dict[signal.Signals, signal.Handlers] = {}

    def request_stop(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        stop_event.set()

    for signal_number in (signal.SIGINT, signal.SIGTERM):
        previous[signal_number] = cast(signal.Handlers, signal.getsignal(signal_number))
        signal.signal(signal_number, request_stop)
    try:
        yield
    finally:
        for signal_number, handler in previous.items():
            signal.signal(signal_number, handler)


def _planned_asset_hash(manifest: dict[str, object], source: str) -> str | None:
    plan = manifest.get("plan")
    if not isinstance(plan, dict):
        return None
    planned_assets = plan.get("assets")
    if not isinstance(planned_assets, list):
        return None
    for asset in planned_assets:
        if isinstance(asset, dict) and asset.get("source") == source:
            value = asset.get("sha256")
            return value if isinstance(value, str) else None
    return None


def _parse_reset_register(output: str) -> int:
    for token in output.split():
        if token.startswith("reset="):
            try:
                return int(token.partition("=")[2], 0)
            except ValueError as error:
                raise RuntimeError(
                    f"RP1 reset helper returned an invalid reset register: {token!r}."
                ) from error
    raise RuntimeError(f"RP1 reset helper did not report a reset register: {output!r}.")


def _validate_runtime_options(frame_slot_offset: int, seconds: float) -> None:
    if frame_slot_offset < 0 or frame_slot_offset > 0xFFEC:
        raise ValueError(
            f"Frame slot offset must leave 20 bytes inside 64 KiB SRAM, got "
            f"{hex(frame_slot_offset)}."
        )
    if frame_slot_offset % 4:
        raise ValueError(f"Frame slot offset must be 32-bit aligned, got {hex(frame_slot_offset)}.")
    if seconds <= 0:
        raise ValueError(f"Scanner duration must be positive, got {seconds}.")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    sys.exit(main())
