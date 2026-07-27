"""Record installed-package production and known-good totem3 evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import distribution
from pathlib import Path
from typing import Final, Protocol

from heart_rgb_matrix_driver import (
    ColorOrder,
    MatrixConfig,
    MatrixDriver,
    WiringProfile,
    bridge_version,
    rp1_hub75_get_present_stats,
    rp1_hub75_get_stats,
)

from ._system import HostIdentity
from .contract import hardware_contract
from .scanner import (
    CORE1_RESET_MASK,
    DEFAULT_DEVICE_PATH,
    DEFAULT_INSTALL_ROOT,
    STOPPED_STATUS,
    SUPPORTED_SCANNER_PROFILE,
    HardwareScannerOperations,
    ScannerPaths,
    ScannerResult,
    run_scanner,
    validate_hardware_access,
    validate_scanner_paths,
)

_HARDWARE_CONTRACT: Final = hardware_contract()
KNOWN_TOTEM_HOST: Final[str] = "totem3"
HISTORICAL_HEART_MODULE_SRCVERSION: Final[str] = "DAC57640AA92F9BAD6C30F9"
HISTORICAL_HEART_MODULE_SHA256: Final[str] = (
    "243a23ffb5195c0196cb117b8530c04aa870c2d0a3aa0867b054a794b3d02141"
)
UAPI_VERSION: Final[int] = 1


class _QualificationDriver(Protocol):
    def submit_rgba(self, rgba: bytes, width: int, height: int) -> None: ...

    def clear(self) -> None: ...

    def close(self) -> None: ...


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run and record installed totem3 RP1/HUB75 qualification."
    )
    parser.add_argument("mode", choices=("production-pwm11", "known-good-pwm6"))
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--install-root", type=Path, default=DEFAULT_INSTALL_ROOT)
    parser.add_argument("--device", type=Path, default=DEFAULT_DEVICE_PATH)
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--driver-head", required=True)
    parser.add_argument(
        "--expected-module-srcversion",
        default=HISTORICAL_HEART_MODULE_SRCVERSION,
    )
    parser.add_argument(
        "--expected-module-sha256",
        default=HISTORICAL_HEART_MODULE_SHA256,
    )
    parser.add_argument("--observed-panel-result")
    parser.add_argument("--panel-evidence-file", type=Path)
    parser.add_argument("--observed-signal-result")
    parser.add_argument("--signal-evidence-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    pwm_bits = 11 if args.mode == "production-pwm11" else 6
    paths = ScannerPaths(args.install_root, args.device)
    source_hash, payload_hash = validate_scanner_paths(paths, pwm_bits)
    provenance = _distribution_provenance(args.driver_head)
    plan = {
        "device": str(args.device),
        "driver": provenance,
        "expected_module_sha256": args.expected_module_sha256,
        "expected_module_source_sha256": _installed_asset_hash(
            args.install_root,
            "kernel/rp1-hub75.c",
        ),
        "expected_module_srcversion": args.expected_module_srcversion,
        "expected_uapi_sha256": _installed_asset_hash(
            args.install_root,
            "kernel/include/uapi/misc/rp1_hub75_if.h",
        ),
        "expected_module_evidence": "historical Heart totem3 reproduction",
        "host": asdict(HostIdentity.current()),
        "hardware_contract": _HARDWARE_CONTRACT.as_dict(),
        "mode": args.mode,
        "payload_sha256": payload_hash,
        "payload_source_sha256": source_hash,
        "profile": SUPPORTED_SCANNER_PROFILE,
        "pwm_bits": pwm_bits,
        "uapi_version": UAPI_VERSION,
    }
    if not args.execute:
        args.output.write_text(
            json.dumps({"executed": False, **plan}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return 0

    validate_hardware_access(paths)
    _validate_operator_evidence(args)
    if KNOWN_TOTEM_HOST not in platform.node().lower():
        raise RuntimeError(
            f"Known-good reproduction requires host containing {KNOWN_TOTEM_HOST!r}; "
            f"observed {platform.node()!r}."
        )
    module = _module_provenance(paths.install_root)
    if module["srcversion"] != args.expected_module_srcversion:
        raise RuntimeError(
            "RP1 HUB75 module srcversion mismatch: "
            f"observed {module['srcversion']}, expected "
            f"{args.expected_module_srcversion}."
        )
    if module["sha256"] != args.expected_module_sha256:
        raise RuntimeError(
            "RP1 HUB75 module hash mismatch: "
            f"observed {module['sha256']}, expected {args.expected_module_sha256}."
        )

    pack_before = rp1_hub75_get_stats(str(args.device))
    present_before = rp1_hub75_get_present_stats(str(args.device))
    driver: _QualificationDriver | None = None
    if pwm_bits == 11:
        driver = _publish_production_frame()
    else:
        _publish_known_good_blue(paths, pwm_bits)
    try:
        scanner_result = run_scanner(
            paths,
            pwm_bits=pwm_bits,
            frame_slot_offset=_HARDWARE_CONTRACT.frame_slot_offset,
            seconds=args.seconds,
            operations=HardwareScannerOperations(),
            source_hash=source_hash,
            payload_hash=payload_hash,
        )
        pack = rp1_hub75_get_stats(str(args.device))
        present = rp1_hub75_get_present_stats(str(args.device))
    finally:
        if driver is not None:
            try:
                driver.clear()
            finally:
                driver.close()

    transport: dict[str, int | str] = {
        "frames_packed_before": pack_before.frames_packed,
        "frames_packed_after": pack.frames_packed,
        "frames_packed_delta": pack.frames_packed - pack_before.frames_packed,
        "bytes_packed": pack.bytes_packed,
        "last_error": pack.last_error,
        "frames_queued_before": present_before.frames_queued,
        "frames_queued_after": present.frames_queued,
        "frames_queued_delta": present.frames_queued - present_before.frames_queued,
        "frames_presented": present.frames_presented,
        "frames_dropped": present.frames_dropped,
        "queued_seq": present.queued_seq,
        "presentation_metric": "scanner_frame_counter",
    }
    operator_evidence = {
        "panel_result": args.observed_panel_result,
        "panel_evidence": _file_evidence(args.panel_evidence_file),
        "signal_result": args.observed_signal_result,
        "signal_evidence": (
            _file_evidence(args.signal_evidence_file)
            if args.signal_evidence_file is not None
            else None
        ),
    }
    result = build_qualification_record(
        plan=plan,
        module=module,
        scanner_result=scanner_result,
        transport=transport,
        operator_evidence=operator_evidence,
        toolchain=_toolchain_provenance(),
    )
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0


def _publish_production_frame(
    driver_factory: Callable[[MatrixConfig], _QualificationDriver] = MatrixDriver,
) -> _QualificationDriver:
    os.environ["HEART_PI5_MATRIX_BACKEND"] = "rp1-hub75"
    os.environ["HEART_RP1_HUB75_EXTERNAL_SRAM_SLOT_OFFSET"] = hex(
        _HARDWARE_CONTRACT.frame_slot_offset
    )
    os.environ["HEART_RP1_HUB75_PWM_BITS"] = "11"
    os.environ["HEART_RP1_HUB75_SIGNAL_VSYNC_AFTER_QUEUE"] = "0"
    config = MatrixConfig(
        wiring=WiringProfile.ThreePortActive,
        panel_rows=64,
        panel_cols=64,
        chain_length=4,
        parallel=1,
        color_order=ColorOrder.RGB,
    )
    driver = driver_factory(config)
    try:
        driver.submit_rgba(bytes((0, 0, 255, 255)) * (256 * 64), 256, 64)
    except BaseException as submit_error:
        try:
            driver.close()
        except BaseException as close_error:
            raise BaseExceptionGroup(
                "Production frame submission and driver close both failed.",
                [submit_error, close_error],
            ) from None
        raise
    return driver


def _publish_known_good_blue(paths: ScannerPaths, pwm_bits: int) -> None:
    subprocess.run(
        (
            str(paths.helper("rp1_hub75_publish_frame")),
            hex(_HARDWARE_CONTRACT.frame_slot_offset),
            "7",
            str(pwm_bits),
            str(paths.device),
            "blue",
            "all",
            "state32",
        ),
        check=True,
    )


def _distribution_provenance(expected_head: str) -> dict[str, object]:
    package = distribution("heart-rgb-matrix-driver")
    direct_url_path = next(
        (
            Path(str(package.locate_file(file)))
            for file in package.files or ()
            if str(file).endswith("direct_url.json")
        ),
        None,
    )
    if direct_url_path is None:
        raise RuntimeError(
            "Qualification requires an exact VCS-installed distribution with "
            "direct_url.json provenance."
        )
    direct_url = json.loads(direct_url_path.read_text(encoding="utf-8"))
    commit_id = direct_url.get("vcs_info", {}).get("commit_id")
    if commit_id != expected_head:
        raise RuntimeError(f"Installed driver commit is {commit_id!r}, expected {expected_head!r}.")
    return {
        "commit_id": commit_id,
        "direct_url": direct_url,
        "origin": str(package.locate_file("")),
        "version": bridge_version(),
    }


def _module_provenance(install_root: Path) -> dict[str, str]:
    module_path = Path("/lib/modules") / platform.release() / "extra/rp1-hub75.ko"
    srcversion_path = Path("/sys/module/rp1_hub75/srcversion")
    if not module_path.is_file() or not srcversion_path.is_file():
        raise RuntimeError(f"RP1 HUB75 module is not installed and loaded: {module_path}.")
    return {
        "path": str(module_path),
        "sha256": hashlib.sha256(module_path.read_bytes()).hexdigest(),
        "source_sha256": hashlib.sha256(
            (install_root / "assets/kernel/rp1-hub75.c").read_bytes()
        ).hexdigest(),
        "srcversion": srcversion_path.read_text(encoding="utf-8").strip(),
        "uapi_sha256": hashlib.sha256(
            (install_root / "assets/kernel/include/uapi/misc/rp1_hub75_if.h").read_bytes()
        ).hexdigest(),
    }


def _validate_operator_evidence(args: argparse.Namespace) -> None:
    if not args.observed_panel_result or args.panel_evidence_file is None:
        raise ValueError(
            "Executed qualification requires --observed-panel-result and --panel-evidence-file."
        )
    if args.mode == "production-pwm11" and (
        not args.observed_signal_result or args.signal_evidence_file is None
    ):
        raise ValueError(
            "Production PWM11 qualification requires --observed-signal-result "
            "and --signal-evidence-file."
        )
    for path in (args.panel_evidence_file, args.signal_evidence_file):
        if path is not None and (not path.is_file() or path.stat().st_size == 0):
            raise ValueError(f"Qualification evidence must be a non-empty file: {path}.")


def build_qualification_record(
    *,
    plan: dict[str, object],
    module: dict[str, str],
    scanner_result: ScannerResult,
    transport: dict[str, int | str],
    operator_evidence: dict[str, object],
    toolchain: dict[str, str],
    recorded_at: str | None = None,
) -> dict[str, object]:
    required_plan = {
        "device",
        "driver",
        "expected_module_sha256",
        "expected_module_source_sha256",
        "expected_module_srcversion",
        "expected_uapi_sha256",
        "host",
        "hardware_contract",
        "mode",
        "payload_sha256",
        "payload_source_sha256",
        "profile",
        "pwm_bits",
        "uapi_version",
    }
    missing_plan = required_plan.difference(plan)
    if missing_plan:
        raise ValueError(
            "Qualification plan provenance is incomplete: " + ", ".join(sorted(missing_plan)) + "."
        )
    pwm_bits = plan.get("pwm_bits")
    mode = plan.get("mode")
    if not isinstance(pwm_bits, int) or mode not in (
        "production-pwm11",
        "known-good-pwm6",
    ):
        raise ValueError("Qualification plan lacks a supported mode and PWM value.")
    if plan["hardware_contract"] != _HARDWARE_CONTRACT.as_dict():
        raise ValueError(
            "Qualification plan hardware contract does not match the installed package."
        )
    if not operator_evidence.get("panel_result") or not operator_evidence.get("panel_evidence"):
        raise ValueError("Qualification record lacks observed panel evidence.")
    if mode == "production-pwm11" and (
        not operator_evidence.get("signal_result") or not operator_evidence.get("signal_evidence")
    ):
        raise ValueError("Production qualification record lacks signal evidence.")
    required_module = {
        "path",
        "sha256",
        "source_sha256",
        "srcversion",
        "uapi_sha256",
    }
    missing_module = required_module.difference(module)
    if missing_module:
        raise ValueError(
            "Qualification module provenance is incomplete: "
            + ", ".join(sorted(missing_module))
            + "."
        )
    required_toolchain = {"cc", "kernel", "make", "payload_assembler"}
    missing_toolchain = required_toolchain.difference(toolchain)
    if missing_toolchain:
        raise ValueError(
            "Qualification toolchain provenance is incomplete: "
            + ", ".join(sorted(missing_toolchain))
            + "."
        )
    _assert_qualification(
        plan=plan,
        module=module,
        pwm_bits=pwm_bits,
        scanner_result=scanner_result,
        transport=transport,
    )
    return {
        "executed": True,
        "recorded_at": recorded_at or datetime.now(UTC).isoformat(),
        **plan,
        "operator_evidence": operator_evidence,
        "module": module,
        "scanner": asdict(scanner_result),
        "toolchain": toolchain,
        "transport": transport,
    }


def _assert_qualification(
    *,
    plan: dict[str, object],
    module: dict[str, str],
    pwm_bits: int,
    scanner_result: ScannerResult,
    transport: dict[str, int | str],
) -> None:
    expected_metadata = hex(_HARDWARE_CONTRACT.slot_metadata_base | pwm_bits)
    failures: list[str] = []
    if scanner_result.profile != plan["profile"]:
        failures.append(f"scanner profile {scanner_result.profile!r} != {plan['profile']!r}")
    if scanner_result.pwm_bits != pwm_bits:
        failures.append(f"scanner PWM {scanner_result.pwm_bits} != {pwm_bits}")
    if scanner_result.payload_sha256 != plan["payload_sha256"]:
        failures.append("scanner payload hash does not match the install manifest")
    if scanner_result.payload_source_sha256 != plan["payload_source_sha256"]:
        failures.append("scanner source hash does not match the install manifest")
    module_expectations = {
        "sha256": "expected_module_sha256",
        "source_sha256": "expected_module_source_sha256",
        "srcversion": "expected_module_srcversion",
        "uapi_sha256": "expected_uapi_sha256",
    }
    for observed_key, expected_key in module_expectations.items():
        if module[observed_key] != plan[expected_key]:
            failures.append(f"module {observed_key} does not match {expected_key}")
    if scanner_result.slot_metadata != expected_metadata:
        failures.append(f"slot metadata {scanner_result.slot_metadata} != {expected_metadata}")
    if scanner_result.counter_delta <= 0:
        failures.append("scanner frame counter made no progress")
    if not scanner_result.cleanup.verified:
        failures.append("scanner cleanup was not observed")
    try:
        reset_register = int(scanner_result.cleanup.reset_register, 0)
    except ValueError:
        failures.append(
            f"scanner cleanup reset register is invalid: {scanner_result.cleanup.reset_register!r}"
        )
    else:
        if reset_register & CORE1_RESET_MASK == 0:
            failures.append(
                "scanner cleanup did not observe the core1 reset bit: "
                f"{scanner_result.cleanup.reset_register}"
            )
    if not scanner_result.cleanup.output_enable_state:
        failures.append("scanner cleanup did not record output-enable state")
    if scanner_result.cleanup.status != hex(STOPPED_STATUS):
        failures.append(
            f"scanner cleanup status {scanner_result.cleanup.status} != {hex(STOPPED_STATUS)}"
        )
    if scanner_result.cleanup.control != hex(0):
        failures.append(f"scanner cleanup control {scanner_result.cleanup.control} != 0x0")
    required_transport = {
        "bytes_packed",
        "frames_dropped",
        "frames_packed_after",
        "frames_packed_before",
        "frames_packed_delta",
        "frames_presented",
        "frames_queued_after",
        "frames_queued_before",
        "frames_queued_delta",
        "last_error",
        "presentation_metric",
        "queued_seq",
    }
    missing_transport = required_transport.difference(transport)
    if missing_transport:
        failures.append(
            "transport provenance is incomplete: " + ", ".join(sorted(missing_transport))
        )
    elif int(transport["frames_packed_delta"]) <= 0:
        failures.append("kernel packer made no progress")
    else:
        if int(transport["frames_packed_after"]) - int(transport["frames_packed_before"]) != int(
            transport["frames_packed_delta"]
        ):
            failures.append("kernel packer delta is inconsistent")
        if int(transport["frames_queued_after"]) - int(transport["frames_queued_before"]) != int(
            transport["frames_queued_delta"]
        ):
            failures.append("kernel queue delta is inconsistent")
        if int(transport["frames_queued_delta"]) <= 0:
            failures.append("kernel queue made no progress")
        if int(transport["last_error"]) != 0:
            failures.append(f"kernel driver last_error={transport['last_error']}")
    if failures:
        raise RuntimeError("RP1 qualification failed: " + "; ".join(failures) + ".")


def _file_evidence(path: Path) -> dict[str, object]:
    return {
        "path": str(path.resolve()),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size_bytes": path.stat().st_size,
    }


def _installed_asset_hash(install_root: Path, source: str) -> str:
    manifest_path = install_root / "install-manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Installed build manifest is missing: {manifest_path}.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    plan = manifest.get("plan")
    if not isinstance(plan, dict) or not isinstance(plan.get("assets"), list):
        raise RuntimeError(f"Installed build manifest has no asset plan: {manifest_path}.")
    for asset in plan["assets"]:
        if isinstance(asset, dict) and asset.get("source") == source:
            expected_hash = asset.get("sha256")
            if isinstance(expected_hash, str):
                return expected_hash
    raise RuntimeError(f"Installed build manifest has no source hash for {source}.")


def _toolchain_provenance() -> dict[str, str]:
    commands = {
        "cc": ("cc", "--version"),
        "make": ("make", "--version"),
    }
    assembler = shutil.which("arm-none-eabi-as")
    if assembler is not None:
        commands["payload_assembler"] = (assembler, "--version")
    else:
        commands["payload_assembler"] = ("clang", "--version")
    result: dict[str, str] = {}
    for name, command in commands.items():
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        result[name] = completed.stdout.splitlines()[0]
    result["kernel"] = platform.release()
    return result


if __name__ == "__main__":
    sys.exit(main())
