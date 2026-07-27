"""Opt-in direct GPIO diagnostic with deterministic restoration."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from ._system import require_pi5_hardware, require_root
from .contract import hardware_contract

_DIAGNOSTIC_HIGH: Final[frozenset[str]] = frozenset(
    {
        "output-enable",
        "latch",
        "address-b",
        "address-d",
        "address-e",
        "p0-r1",
        "p0-b1",
        "p0-g2",
        "p1-r1",
        "p1-b1",
        "p1-g2",
    }
)
PIN_PATTERN: Final[tuple[tuple[str, int, str], ...]] = tuple(
    (pin.name, pin.gpio, "dh" if pin.name in _DIAGNOSTIC_HIGH else "dl")
    for pin in hardware_contract().pins
)


@dataclass(frozen=True, slots=True)
class DiagnosticPlan:
    commands: tuple[tuple[str, ...], ...]
    blank_command: tuple[str, ...]
    cleanup_commands: tuple[tuple[str, ...], ...]


class DiagnosticOperations(Protocol):
    def run(self, command: tuple[str, ...], *, capture_output: bool = False) -> str: ...


class HardwareDiagnosticOperations:
    def run(self, command: tuple[str, ...], *, capture_output: bool = False) -> str:
        result = subprocess.run(
            command,
            check=True,
            capture_output=capture_output,
            encoding="utf-8",
        )
        return result.stdout.strip() if capture_output else ""


def build_plan() -> DiagnosticPlan:
    commands = tuple(
        ("pinctrl", "set", str(gpio), "op", "pn", level) for _name, gpio, level in PIN_PATTERN
    )
    output_enable = hardware_contract().pins[0]
    cleanup = tuple(
        ("pinctrl", "set", str(gpio), "no", "pn")
        for _name, gpio, _level in PIN_PATTERN
        if gpio != output_enable.gpio
    )
    return DiagnosticPlan(
        commands=commands,
        blank_command=("pinctrl", "set", str(output_enable.gpio), "op", "pn", "dh"),
        cleanup_commands=cleanup,
    )


def run_diagnostic(plan: DiagnosticPlan, operations: DiagnosticOperations) -> None:
    """Drive the diagnostic pattern and always leave active-low OE verified high."""

    primary_error: BaseException | None = None
    try:
        for command in plan.commands:
            operations.run(command)
        gpios = ",".join(str(gpio) for _name, gpio, _level in PIN_PATTERN)
        operations.run(("pinctrl", "get", gpios), capture_output=True)
    except BaseException as error:
        primary_error = error

    cleanup_error: BaseException | None = None
    try:
        _cleanup_and_verify(plan, operations)
    except BaseException as error:
        cleanup_error = error

    if primary_error is not None and cleanup_error is not None:
        raise BaseExceptionGroup(
            "Direct GPIO diagnostic and verified cleanup both failed.",
            [primary_error, cleanup_error],
        ) from None
    if cleanup_error is not None:
        raise cleanup_error
    if primary_error is not None:
        raise primary_error


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Plan or explicitly execute the direct Pi 5 HUB75 GPIO diagnostic."
    )
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    plan = build_plan()
    if not args.execute:
        for command in plan.commands:
            print(" ".join(command))
        return 0
    require_pi5_hardware()
    require_root()
    if shutil.which("pinctrl") is None:
        raise RuntimeError("Direct GPIO diagnostic requires the pinctrl executable.")
    run_diagnostic(plan, HardwareDiagnosticOperations())
    return 0


def _cleanup_and_verify(
    plan: DiagnosticPlan,
    operations: DiagnosticOperations,
) -> None:
    errors: list[BaseException] = []
    for command in (plan.blank_command, *plan.cleanup_commands):
        try:
            operations.run(command)
        except BaseException as error:
            errors.append(error)
    try:
        output_enable_state = operations.run(
            ("pinctrl", "get", str(hardware_contract().pins[0].gpio)),
            capture_output=True,
        ).lower()
        padded_state = f" {output_enable_state} "
        if (" op " not in padded_state and "output" not in output_enable_state) or (
            " dh " not in padded_state and " hi " not in padded_state
        ):
            errors.append(
                RuntimeError(
                    "Direct GPIO cleanup did not observe active-low OE held output-high: "
                    f"{output_enable_state!r}."
                )
            )
    except BaseException as error:
        errors.append(error)
    if errors:
        raise BaseExceptionGroup("Direct GPIO cleanup did not complete safely.", errors)


if __name__ == "__main__":
    sys.exit(main())
