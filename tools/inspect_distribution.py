#!/usr/bin/env python3
"""Verify installed hardware ownership is complete in wheel and sdist."""

from __future__ import annotations

import argparse
import configparser
import hashlib
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Final

CONSOLE_SCRIPTS: Final[set[str]] = {
    "heart-rgb-color-loop",
    "heart-rgb-hardware",
    "heart-rgb-scanner",
    "heart-rgb-stats",
}
HARDWARE_ASSETS: Final[set[str]] = {
    "kernel/Makefile",
    "kernel/include/uapi/misc/rp1_hub75_if.h",
    "kernel/rp1-hub75.c",
    "scanner/build_payloads.sh",
    "scanner/rp1_core1_hub75_gpio_pins.inc",
    "scanner/rp1_core1_launch_fwcall.s",
    "scanner/rp1_core1_launch_mem.c",
    ("scanner/rp1_core1_sram_procrio_state32_isram_tailfast_unroll16_frame11_dwell28.s"),
    "scanner/rp1_core1_state32_regular_p0p1_chain2_profile.inc",
    "scanner/rp1_hub75_publish_frame.c",
    "scanner/rp1_sram_counter.c",
    "scanner/rp1_sram_dump.c",
    "scanner/rp1_sram_poke32.c",
    "scanner/rp1_sram_read32.c",
    "scanner/scanner_pwm11.s",
    "scanner/scanner_pwm6.s",
    "scanner/scanner_pwm8.s",
    "services/99-rp1-hub75.rules",
    "services/heart-rgb-matrix-scanner.service",
    "services/heart-rgb-matrix-scanner.supervisor.conf",
    "services/rp1-hub75.modules-load.conf",
    "services/scanner.env",
}
LICENSE_SHA256: Final[dict[str, str]] = {
    "Apache-2.0.txt": "074e6e32c86a4c0ef8b3ed25b721ca23aca83df277cd88106ef7177c354615ff",
    "GPL-2.0-only.txt": "aaf135472f81c5b4a0dca9367e5bb5e9750032b5bebe5442b36e4c0a47430df3",
    "Linux-syscall-note.txt": ("5bcef4fedbfc08776630e65d5d0d074dd31208037eddb167ca46a9ec4f737764"),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--sdist", type=Path)
    args = parser.parse_args()
    if args.wheel is None and args.sdist is None:
        parser.error("provide --wheel, --sdist, or both")
    if args.wheel is not None:
        inspect_wheel(args.wheel)
    if args.sdist is not None:
        inspect_sdist(args.sdist)
    return 0


def inspect_wheel(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        _require_exact_hardware_assets(names, "wheel")
        if any(name.endswith(".bin") for name in names):
            raise RuntimeError("Wheel must build all scanner payloads from source.")
        entry_points_name = _one_matching(names, ".dist-info/entry_points.txt")
        parser = configparser.ConfigParser()
        parser.read_string(archive.read(entry_points_name).decode())
        observed_scripts = set(parser["console_scripts"])
        if observed_scripts != CONSOLE_SCRIPTS:
            raise RuntimeError(
                f"Wheel console scripts are {observed_scripts}, expected {CONSOLE_SCRIPTS}."
            )
        _verify_license_files(
            names,
            lambda name: archive.read(name),
            "wheel",
        )


def inspect_sdist(path: Path) -> None:
    with tarfile.open(path, "r:gz") as archive:
        members = {member.name: member for member in archive.getmembers() if member.isfile()}
        names = set(members)
        _require_exact_hardware_assets(names, "sdist")
        if any(name.endswith(".bin") for name in names):
            raise RuntimeError("Sdist must build all scanner payloads from source.")
        _verify_license_files(
            names,
            lambda name: _read_tar_member(archive, members[name]),
            "sdist",
        )
        pyproject_name = _one_matching(names, "/pyproject.toml")
        pyproject = _read_tar_member(archive, members[pyproject_name]).decode()
        for script in CONSOLE_SCRIPTS:
            if script not in pyproject:
                raise RuntimeError(f"Sdist pyproject omits console script {script}.")


def _verify_license_files(
    names: set[str],
    read: Callable[[str], bytes],
    artifact: str,
) -> None:
    for filename, expected_hash in LICENSE_SHA256.items():
        name = _one_matching(names, f"/{filename}")
        content = read(name)
        observed_hash = hashlib.sha256(content).hexdigest()
        if observed_hash != expected_hash:
            raise RuntimeError(
                f"{artifact} license {filename} hash is {observed_hash}, expected {expected_hash}."
            )


def _require_exact_hardware_assets(names: set[str], artifact: str) -> None:
    marker = "heart_rgb_matrix_driver/hardware/assets/"
    observed = {
        name.partition(marker)[2] for name in names if marker in name and name.partition(marker)[2]
    }
    if observed != HARDWARE_ASSETS:
        raise RuntimeError(
            f"{artifact} hardware asset closure differs: "
            f"missing={sorted(HARDWARE_ASSETS - observed)}, "
            f"unexpected={sorted(observed - HARDWARE_ASSETS)}."
        )


def _one_matching(names: set[str], suffix: str) -> str:
    matches = [name for name in names if name.endswith(suffix)]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one artifact member ending {suffix!r}, got {matches}.")
    return matches[0]


def _read_tar_member(archive: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    extracted = archive.extractfile(member)
    if extracted is None:
        raise RuntimeError(f"Could not read sdist member {member.name}.")
    with extracted:
        return extracted.read()


if __name__ == "__main__":
    raise SystemExit(main())
