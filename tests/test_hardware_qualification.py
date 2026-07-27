from __future__ import annotations

from dataclasses import replace

import pytest
from heart_rgb_matrix_driver.hardware.contract import hardware_contract
from heart_rgb_matrix_driver.hardware.qualification import (
    _publish_production_frame,
    build_qualification_record,
)
from heart_rgb_matrix_driver.hardware.scanner import (
    SUPPORTED_SCANNER_PROFILE,
    ScannerCleanupEvidence,
    ScannerResult,
)

HARDWARE_CONTRACT = hardware_contract()


def _scanner_result(pwm_bits: int) -> ScannerResult:
    return ScannerResult(
        profile=SUPPORTED_SCANNER_PROFILE,
        pwm_bits=pwm_bits,
        frame_slot_offset=HARDWARE_CONTRACT.frame_slot_offset,
        slot_metadata=hex(HARDWARE_CONTRACT.slot_metadata_base | pwm_bits),
        start_status=hex(0x52385032),
        counter_start=10,
        counter_end=20,
        counter_delta=10,
        elapsed_seconds=1.0,
        payload_sha256="a" * 64,
        payload_source_sha256="b" * 64,
        cleanup=ScannerCleanupEvidence(
            reset_register=hex(1 << 31),
            status=hex(0x53544F50),
            control=hex(0),
            output_enable_state="gpio 18: op dh",
            verified=True,
        ),
        interrupted=False,
    )


def _transport() -> dict[str, int | str]:
    return {
        "frames_packed_before": 5,
        "frames_packed_after": 6,
        "frames_packed_delta": 1,
        "bytes_packed": 49_152,
        "last_error": 0,
        "frames_queued_before": 8,
        "frames_queued_after": 9,
        "frames_queued_delta": 1,
        "frames_presented": 0,
        "frames_dropped": 0,
        "queued_seq": 9,
        "presentation_metric": "scanner_frame_counter",
    }


def _module() -> dict[str, str]:
    return {
        "path": "/lib/modules/kernel/extra/rp1-hub75.ko",
        "sha256": "c" * 64,
        "source_sha256": "d" * 64,
        "srcversion": "SOURCEVERSION",
        "uapi_sha256": "e" * 64,
    }


def _plan(mode: str, pwm_bits: int) -> dict[str, object]:
    return {
        "device": "/dev/rp1-hub75",
        "driver": {
            "commit_id": "2" * 40,
            "origin": "/venv/lib/site-packages",
            "version": "0.1.0",
        },
        "expected_module_sha256": "c" * 64,
        "expected_module_source_sha256": "d" * 64,
        "expected_module_srcversion": "SOURCEVERSION",
        "expected_uapi_sha256": "e" * 64,
        "host": {
            "hostname": "totem3",
            "kernel": "6.12",
            "machine": "aarch64",
        },
        "hardware_contract": HARDWARE_CONTRACT.as_dict(),
        "mode": mode,
        "payload_sha256": "a" * 64,
        "payload_source_sha256": "b" * 64,
        "profile": SUPPORTED_SCANNER_PROFILE,
        "pwm_bits": pwm_bits,
        "uapi_version": 1,
    }


def _toolchain() -> dict[str, str]:
    return {
        "cc": "gcc",
        "kernel": "6.12",
        "make": "GNU Make",
        "payload_assembler": "arm-none-eabi-as",
    }


@pytest.mark.parametrize(
    ("mode", "pwm_bits"),
    (("known-good-pwm6", 6), ("production-pwm11", 11)),
)
def test_success_record_contains_complete_provenance(
    mode: str,
    pwm_bits: int,
) -> None:
    operator_evidence: dict[str, object] = {
        "panel_result": "stable expected image",
        "panel_evidence": {"path": "panel.png", "sha256": "f" * 64},
        "signal_result": "production cadence observed" if pwm_bits == 11 else None,
        "signal_evidence": ({"path": "signal.csv", "sha256": "1" * 64} if pwm_bits == 11 else None),
    }
    plan = _plan(mode, pwm_bits)

    record = build_qualification_record(
        plan=plan,
        module=_module(),
        scanner_result=_scanner_result(pwm_bits),
        transport=_transport(),
        operator_evidence=operator_evidence,
        toolchain=_toolchain(),
        recorded_at="2026-07-27T00:00:00+00:00",
    )

    assert record["executed"] is True
    assert record["driver"] == plan["driver"]
    assert record["module"] == _module()
    assert record["operator_evidence"] == operator_evidence
    assert record["hardware_contract"] == HARDWARE_CONTRACT.as_dict()
    assert record["profile"] == SUPPORTED_SCANNER_PROFILE
    assert record["uapi_version"] == 1


@pytest.mark.parametrize(
    ("scanner_change", "transport_change", "expected"),
    (
        ({"counter_delta": 0}, {}, "frame counter"),
        ({"cleanup": replace(_scanner_result(6).cleanup, verified=False)}, {}, "cleanup"),
        (
            {"cleanup": replace(_scanner_result(6).cleanup, reset_register="0x0")},
            {},
            "reset bit",
        ),
        (
            {"cleanup": replace(_scanner_result(6).cleanup, output_enable_state="")},
            {},
            "output-enable",
        ),
        ({}, {"frames_packed_delta": 0}, "packer"),
        ({}, {"frames_queued_delta": 0}, "queue"),
        ({}, {"last_error": 7}, "last_error=7"),
    ),
)
def test_false_transport_or_cleanup_contract_exits_nonzero(
    scanner_change: dict[str, object],
    transport_change: dict[str, int],
    expected: str,
) -> None:
    scanner = replace(_scanner_result(6), **scanner_change)
    transport = {**_transport(), **transport_change}

    with pytest.raises(RuntimeError, match=expected):
        build_qualification_record(
            plan=_plan("known-good-pwm6", 6),
            module=_module(),
            scanner_result=scanner,
            transport=transport,
            operator_evidence={
                "panel_result": "blue",
                "panel_evidence": {"sha256": "f" * 64},
            },
            toolchain=_toolchain(),
        )


def test_absent_operator_evidence_exits_nonzero() -> None:
    with pytest.raises(ValueError, match="panel evidence"):
        build_qualification_record(
            plan=_plan("known-good-pwm6", 6),
            module=_module(),
            scanner_result=_scanner_result(6),
            transport=_transport(),
            operator_evidence={},
            toolchain=_toolchain(),
        )


@pytest.mark.parametrize(
    ("plan_change", "module_change", "scanner_change", "expected"),
    (
        ({"payload_sha256": "9" * 64}, {}, {}, "payload hash"),
        ({"payload_source_sha256": "9" * 64}, {}, {}, "source hash"),
        ({}, {"sha256": "9" * 64}, {}, "module sha256"),
        ({}, {"uapi_sha256": "9" * 64}, {}, "module uapi_sha256"),
        ({}, {}, {"profile": "unsupported"}, "scanner profile"),
        ({}, {}, {"pwm_bits": 8}, "scanner PWM"),
    ),
)
def test_mismatched_provenance_exits_nonzero(
    plan_change: dict[str, object],
    module_change: dict[str, str],
    scanner_change: dict[str, object],
    expected: str,
) -> None:
    with pytest.raises(RuntimeError, match=expected):
        build_qualification_record(
            plan={**_plan("known-good-pwm6", 6), **plan_change},
            module={**_module(), **module_change},
            scanner_result=replace(_scanner_result(6), **scanner_change),
            transport=_transport(),
            operator_evidence={
                "panel_result": "blue",
                "panel_evidence": {"sha256": "f" * 64},
            },
            toolchain=_toolchain(),
        )


@pytest.mark.parametrize("close_fails", (False, True))
def test_production_submit_failure_always_closes_driver_and_preserves_failures(
    close_fails: bool,
) -> None:
    driver = _FailingSubmitDriver(close_fails=close_fails)

    if close_fails:
        with pytest.raises(BaseExceptionGroup) as raised:
            _publish_production_frame(lambda _config: driver)
        assert [str(error) for error in raised.value.exceptions] == [
            "Injected frame submission failure.",
            "Injected driver close failure.",
        ]
    else:
        with pytest.raises(RuntimeError, match="Injected frame submission failure"):
            _publish_production_frame(lambda _config: driver)

    assert driver.close_called


class _FailingSubmitDriver:
    def __init__(self, *, close_fails: bool) -> None:
        self.close_fails = close_fails
        self.close_called = False

    def submit_rgba(self, rgba: bytes, width: int, height: int) -> None:
        del rgba, width, height
        raise RuntimeError("Injected frame submission failure.")

    def clear(self) -> None:
        raise AssertionError("Failed submission must not clear an unreturned driver.")

    def close(self) -> None:
        self.close_called = True
        if self.close_fails:
            raise RuntimeError("Injected driver close failure.")
