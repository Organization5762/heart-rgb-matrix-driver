from __future__ import annotations

import gc
import os
import subprocess
import sys
import time

import pytest
from heart_rgb_matrix_driver import (
    ColorOrder,
    MatrixConfig,
    MatrixDriver,
    WiringProfile,
)


def _fd_count() -> int:
    for path in ("/proc/self/fd", "/dev/fd"):
        try:
            return len(os.listdir(path))
        except FileNotFoundError:
            continue
    raise RuntimeError("No process file-descriptor directory is available.")


def _current_rss_bytes() -> int:
    if sys.platform == "linux":
        with open("/proc/self/statm", encoding="utf-8") as statm:
            resident_pages = int(statm.read().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE")
    return (
        int(
            subprocess.run(
                ("ps", "-o", "rss=", "-p", str(os.getpid())),
                check=True,
                capture_output=True,
                encoding="utf-8",
            ).stdout.strip()
        )
        * 1024
    )


def _os_thread_count() -> int:
    if sys.platform == "linux":
        return len(os.listdir("/proc/self/task"))
    lines = subprocess.run(
        ("ps", "-M", "-p", str(os.getpid())),
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.splitlines()
    return len(lines) - 1


def test_simulated_driver_close_restart_saturation_and_resource_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HEART_PI5_MATRIX_BACKEND", "simulated")
    config = MatrixConfig(
        wiring=WiringProfile.ThreePortActive,
        panel_rows=8,
        panel_cols=8,
        chain_length=1,
        parallel=1,
        color_order=ColorOrder.RGB,
    )
    frame = bytes((10, 20, 30, 255)) * 64
    warmup = MatrixDriver(config)
    warmup.submit_rgba(frame, 8, 8)
    warmup.clear()
    warmup.close()
    del warmup
    gc.collect()

    baseline_threads = _os_thread_count()
    baseline_fds = _fd_count()
    baseline_rss = _current_rss_bytes()
    rss_samples: list[int] = []
    observed_drop = False

    for cycle in range(100):
        driver = MatrixDriver(config, skip_duplicate_frames=False)
        for _ in range(50):
            driver.submit_rgba(frame, 8, 8)
        driver.clear()
        observed_drop = observed_drop or driver.stats().dropped_frames > 0
        driver.close()
        driver.close()
        with pytest.raises(RuntimeError, match="already closed"):
            driver.submit_rgba(frame, 8, 8)
        if cycle % 20 == 19:
            gc.collect()
            rss_samples.append(_current_rss_bytes())

    gc.collect()
    deadline = time.monotonic() + 2
    while _os_thread_count() > baseline_threads and time.monotonic() < deadline:
        time.sleep(0.01)

    assert observed_drop
    assert _os_thread_count() == baseline_threads
    assert _fd_count() == baseline_fds
    assert len(rss_samples) == 5
    assert max(rss_samples[-3:]) - min(rss_samples[-3:]) < 8 * 1024 * 1024
    assert rss_samples[-1] - baseline_rss < 16 * 1024 * 1024
