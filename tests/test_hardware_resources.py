from __future__ import annotations

from pathlib import PurePosixPath

from heart_rgb_matrix_driver.hardware.contract import hardware_contract
from heart_rgb_matrix_driver.hardware.diagnostics import PIN_PATTERN
from heart_rgb_matrix_driver.hardware.resources import iter_asset_files
from heart_rgb_matrix_driver.hardware.scanner import SCANNER_GPIO_PINS

EXPECTED_ASSETS = {
    PurePosixPath("kernel/Makefile"),
    PurePosixPath("kernel/include/uapi/misc/rp1_hub75_if.h"),
    PurePosixPath("kernel/rp1-hub75.c"),
    PurePosixPath("scanner/build_payloads.sh"),
    PurePosixPath("scanner/rp1_core1_hub75_gpio_pins.inc"),
    PurePosixPath("scanner/rp1_core1_launch_fwcall.s"),
    PurePosixPath("scanner/rp1_core1_launch_mem.c"),
    PurePosixPath(
        "scanner/rp1_core1_sram_procrio_state32_isram_tailfast_unroll16_frame11_dwell28.s"
    ),
    PurePosixPath("scanner/rp1_core1_state32_regular_p0p1_chain2_profile.inc"),
    PurePosixPath("scanner/rp1_hub75_publish_frame.c"),
    PurePosixPath("scanner/rp1_sram_counter.c"),
    PurePosixPath("scanner/rp1_sram_dump.c"),
    PurePosixPath("scanner/rp1_sram_poke32.c"),
    PurePosixPath("scanner/rp1_sram_read32.c"),
    PurePosixPath("scanner/scanner_pwm11.s"),
    PurePosixPath("scanner/scanner_pwm6.s"),
    PurePosixPath("scanner/scanner_pwm8.s"),
    PurePosixPath("services/99-rp1-hub75.rules"),
    PurePosixPath("services/heart-rgb-matrix-scanner.service"),
    PurePosixPath("services/heart-rgb-matrix-scanner.supervisor.conf"),
    PurePosixPath("services/rp1-hub75.modules-load.conf"),
    PurePosixPath("services/scanner.env"),
}


def test_focused_assets_exclude_experimental_candidates_and_prebuilt_payloads() -> None:
    paths = {path for path, _resource in iter_asset_files()}

    assert paths == EXPECTED_ASSETS
    assert not any(path.suffix == ".bin" for path in paths)
    assert not any("run_candidate" in path.name for path in paths)
    assert not any("nomask" in path.name for path in paths)


def test_every_scanner_source_has_truthful_spdx_ownership() -> None:
    scanner_sources = [
        (path, resource) for path, resource in iter_asset_files() if path.parts[0] == "scanner"
    ]
    assert len(scanner_sources) == 14
    for path, resource in scanner_sources:
        text = resource.read_text(encoding="utf-8")
        if path.name == "rp1_hub75_publish_frame.c":
            assert "SPDX-License-Identifier: GPL-2.0" in text
        else:
            assert "SPDX-License-Identifier: Apache-2.0" in text


def test_payload_builder_requires_explicit_sources_and_names_installed_asset() -> None:
    builder = next(
        resource for path, resource in iter_asset_files() if path.name == "build_payloads.sh"
    ).read_text(encoding="utf-8")

    assert "usage: build_payloads.sh payload.s [...]" in builder
    assert "--all" not in builder


def test_reset_helper_reads_and_checks_core1_reset_register_before_reporting_stop() -> None:
    launcher = next(
        resource for path, resource in iter_asset_files() if path.name == "rp1_core1_launch_mem.c"
    ).read_text(encoding="utf-8")

    assert "reset_state = read_peri32(RP1_RESETS_BASE);" in launcher
    assert "if (!(reset_state & RP1_CORE1_RESET))" in launcher
    assert "core1 reset verification failed" in launcher
    assert "core1 held in reset reset=0x%08x" in launcher


def test_direct_gpio_diagnostic_matches_the_supported_scanner_pinout() -> None:
    contract = hardware_contract()
    diagnostic_pins = {gpio for _name, gpio, _level in PIN_PATTERN}
    profile = next(
        resource
        for path, resource in iter_asset_files()
        if path.name == "rp1_core1_state32_regular_p0p1_chain2_profile.inc"
    ).read_text(encoding="utf-8")

    assert diagnostic_pins == set(SCANNER_GPIO_PINS)
    assert diagnostic_pins == {pin.gpio for pin in contract.pins}
    assert PIN_PATTERN[0] == ("output-enable", 18, "dh")
    assert '.include "rp1_core1_hub75_gpio_pins.inc"' in profile
    assert ".equ GPIO_" not in profile
    assert contract.wiring == "three-port-active"
    assert contract.frame_slot_offset == 0xB800
    assert contract.pwm_bits == (6, 8, 11)
