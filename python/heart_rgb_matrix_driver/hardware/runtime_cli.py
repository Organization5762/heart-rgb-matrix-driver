"""Installed replacements for source-checkout-only Rust diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from heart_rgb_matrix_driver import (
    ColorOrder,
    MatrixConfig,
    MatrixDriver,
    Rp1Hub75PresentStats,
    Rp1Hub75Stats,
    Rp1Hub75WorkerStatus,
    WiringProfile,
    rp1_hub75_get_present_stats,
    rp1_hub75_get_stats,
    rp1_hub75_get_worker_status,
)

from ._system import require_pi5_hardware

DEFAULT_DEVICE_PATH = Path("/dev/rp1-hub75")


class _ClearCloseDriver(Protocol):
    def clear(self) -> None: ...

    def close(self) -> None: ...


def stats_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read installed RP1 HUB75 packer, presentation, and worker stats."
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--device", type=Path, default=DEFAULT_DEVICE_PATH)
    args = parser.parse_args(argv)
    if not args.execute:
        parser.error("stats requires --execute because it opens the hardware device")
    require_pi5_hardware()
    if not args.device.is_char_device():
        raise RuntimeError(f"RP1 HUB75 device is missing or incompatible: {args.device}.")
    pack = rp1_hub75_get_stats(str(args.device))
    present = rp1_hub75_get_present_stats(str(args.device))
    worker = rp1_hub75_get_worker_status(str(args.device))
    print(
        json.dumps(
            {
                "pack": _serialize_pack_stats(pack),
                "present": _serialize_present_stats(present),
                "worker": _serialize_worker_status(worker),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def color_loop_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Submit solid frames through the installed matrix runtime."
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--seconds", type=float, default=2.0)
    parser.add_argument("--interval", type=float, default=0.1)
    args = parser.parse_args(argv)
    if not args.execute:
        parser.error("color-loop requires --execute")
    if args.seconds <= 0 or args.interval <= 0:
        parser.error("--seconds and --interval must be positive")
    if args.simulate:
        os.environ["HEART_PI5_MATRIX_BACKEND"] = "simulated"
    else:
        require_pi5_hardware()
        if not DEFAULT_DEVICE_PATH.is_char_device():
            raise RuntimeError(
                f"RP1 HUB75 device is missing or incompatible: {DEFAULT_DEVICE_PATH}."
            )
        os.environ["HEART_PI5_MATRIX_BACKEND"] = "rp1-hub75"

    config = MatrixConfig(
        wiring=WiringProfile.ThreePortActive,
        panel_rows=64,
        panel_cols=64,
        chain_length=4,
        parallel=1,
        color_order=ColorOrder.RGB,
    )
    driver = MatrixDriver(config, skip_duplicate_frames=False)
    colors = (
        bytes((255, 0, 0, 255)),
        bytes((0, 255, 0, 255)),
        bytes((0, 0, 255, 255)),
    )
    try:
        deadline = time.monotonic() + args.seconds
        index = 0
        while time.monotonic() < deadline:
            driver.submit_rgba(colors[index % len(colors)] * (256 * 64), 256, 64)
            index += 1
            time.sleep(args.interval)
        stats = driver.stats()
        print(
            json.dumps(
                {
                    "backend": stats.backend_name,
                    "dropped_frames": stats.dropped_frames,
                    "rendered_frames": stats.rendered_frames,
                    "submitted_frames": index,
                },
                sort_keys=True,
            )
        )
    finally:
        _clear_and_close(driver)
    return 0


def _clear_and_close(driver: _ClearCloseDriver) -> None:
    """Clear when possible and always close, preserving both failures."""

    clear_error: BaseException | None = None
    try:
        driver.clear()
    except BaseException as error:
        clear_error = error
    try:
        driver.close()
    except BaseException as close_error:
        if clear_error is not None:
            raise BaseExceptionGroup(
                "Matrix clear and close both failed.",
                [clear_error, close_error],
            ) from None
        raise
    if clear_error is not None:
        raise clear_error


def _serialize_pack_stats(value: Rp1Hub75Stats) -> dict[str, int]:
    return {
        "bytes_packed": value.bytes_packed,
        "frames_packed": value.frames_packed,
        "last_error": value.last_error,
        "words_per_frame": value.words_per_frame,
    }


def _serialize_present_stats(value: Rp1Hub75PresentStats) -> dict[str, int]:
    return {
        "displayed_slot": value.displayed_slot,
        "frames_dropped": value.frames_dropped,
        "frames_presented": value.frames_presented,
        "frames_queued": value.frames_queued,
        "pending_slot": value.pending_slot,
        "presented_seq": value.presented_seq,
        "queued_seq": value.queued_seq,
        "vsync_count": value.vsync_count,
    }


def _serialize_worker_status(value: Rp1Hub75WorkerStatus) -> dict[str, int]:
    return {
        "displayed_slot": value.displayed_slot,
        "frames_dropped": value.frames_dropped,
        "frames_presented": value.frames_presented,
        "frames_queued": value.frames_queued,
        "last_error": value.last_error,
        "last_vsync_ns": value.last_vsync_ns,
        "pending_slot": value.pending_slot,
        "presented_seq": value.presented_seq,
        "queued_seq": value.queued_seq,
        "state": value.state,
        "status_timeout_ms": value.status_timeout_ms,
        "vsync_count": value.vsync_count,
        "worker_seq": value.worker_seq,
    }


if __name__ == "__main__":
    sys.exit(stats_main())
