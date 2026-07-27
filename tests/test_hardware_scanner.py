from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from heart_rgb_matrix_driver.hardware.scanner import (
    ScannerPaths,
    SimulatedScannerOperations,
    run_scanner,
)


def test_simulated_scanner_uses_pwm_argument_and_verifies_cleanup(
    tmp_path: Path,
) -> None:
    paths = ScannerPaths(tmp_path)
    operations = SimulatedScannerOperations(
        pwm_bits=6,
        frame_slot_offset=0xB800,
    )

    result = run_scanner(
        paths,
        pwm_bits=6,
        frame_slot_offset=0xB800,
        seconds=0.01,
        operations=operations,
        source_hash="source",
        payload_hash="payload",
    )

    assert result.slot_metadata == hex(0x48500006)
    assert result.counter_delta > 0
    assert result.cleanup.verified
    assert int(result.cleanup.reset_register, 0) & (1 << 31)
    assert result.cleanup.output_enable_state
    assert operations.cleanup_count == 1


def test_partial_start_failure_still_performs_one_verified_cleanup(
    tmp_path: Path,
) -> None:
    paths = ScannerPaths(tmp_path)
    operations = SimulatedScannerOperations(
        pwm_bits=11,
        frame_slot_offset=0xB800,
        fail_stage="status",
    )

    with pytest.raises(RuntimeError, match="status mismatch"):
        run_scanner(
            paths,
            pwm_bits=11,
            frame_slot_offset=0xB800,
            seconds=0.01,
            operations=operations,
            source_hash="source",
            payload_hash="payload",
        )

    assert operations.cleanup_count == 1


def test_primary_and_cleanup_failures_are_both_preserved(tmp_path: Path) -> None:
    operations = SimulatedScannerOperations(
        pwm_bits=11,
        frame_slot_offset=0xB800,
        fail_stage="status,cleanup",
    )

    with pytest.raises(ExceptionGroup) as raised:
        run_scanner(
            ScannerPaths(tmp_path),
            pwm_bits=11,
            frame_slot_offset=0xB800,
            seconds=0.01,
            operations=operations,
            source_hash="source",
            payload_hash="payload",
        )

    messages = [str(error) for error in raised.value.exceptions]
    assert any("status mismatch" in message for message in messages)
    assert any("cleanup failure" in message for message in messages)


def test_stop_event_interrupts_scanner_and_cleanup_is_observed(
    tmp_path: Path,
) -> None:
    operations = SimulatedScannerOperations(
        pwm_bits=8,
        frame_slot_offset=0xB800,
    )
    stop_event = threading.Event()
    timer = threading.Timer(0.02, stop_event.set)
    timer.start()
    try:
        result = run_scanner(
            ScannerPaths(tmp_path),
            pwm_bits=8,
            frame_slot_offset=0xB800,
            seconds=10,
            operations=operations,
            source_hash="source",
            payload_hash="payload",
            stop_event=stop_event,
        )
    finally:
        timer.cancel()

    assert result.interrupted
    assert result.cleanup.verified
    assert operations.cleanup_count == 1


def test_sigterm_reaches_scanner_cleanup_in_real_subprocess(tmp_path: Path) -> None:
    output = tmp_path / "result.json"
    script = f"""
import json
from pathlib import Path
from heart_rgb_matrix_driver.hardware.scanner import (
    ScannerPaths, SimulatedScannerOperations, run_scanner,
)
operations = SimulatedScannerOperations(pwm_bits=11, frame_slot_offset=0xb800)
result = run_scanner(
    ScannerPaths(Path({str(tmp_path)!r})),
    pwm_bits=11,
    frame_slot_offset=0xb800,
    seconds=30,
    operations=operations,
    source_hash="source",
    payload_hash="payload",
)
Path({str(output)!r}).write_text(json.dumps({{
    "cleanup_count": operations.cleanup_count,
    "cleanup_verified": result.cleanup.verified,
    "interrupted": result.interrupted,
}}))
"""
    process = subprocess.Popen((sys.executable, "-c", script))
    time.sleep(0.2)
    process.terminate()
    assert process.wait(timeout=5) == 0

    evidence = json.loads(output.read_text(encoding="utf-8"))
    assert evidence == {
        "cleanup_count": 1,
        "cleanup_verified": True,
        "interrupted": True,
    }
