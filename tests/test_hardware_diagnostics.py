from __future__ import annotations

import pytest
from heart_rgb_matrix_driver.hardware.diagnostics import (
    DiagnosticPlan,
    build_plan,
    run_diagnostic,
)


class InjectedDiagnosticOperations:
    def __init__(self, failing_command: tuple[str, ...]) -> None:
        self.failing_command = failing_command
        self.commands: list[tuple[str, ...]] = []

    def run(self, command: tuple[str, ...], *, capture_output: bool = False) -> str:
        self.commands.append(command)
        if command == self.failing_command:
            raise RuntimeError("injected pin restoration failure")
        if capture_output and command[:2] == ("pinctrl", "get"):
            return "18: op dh pn"
        return ""


def test_cleanup_failure_is_observable_after_every_pin_restore_is_attempted() -> None:
    plan = build_plan()
    failing_command = plan.cleanup_commands[3]
    operations = InjectedDiagnosticOperations(failing_command)

    with pytest.raises(ExceptionGroup, match="cleanup did not complete safely") as raised:
        run_diagnostic(plan, operations)

    assert [str(error) for error in raised.value.exceptions] == ["injected pin restoration failure"]
    _assert_complete_cleanup_was_attempted(plan, operations.commands)


def _assert_complete_cleanup_was_attempted(
    plan: DiagnosticPlan,
    commands: list[tuple[str, ...]],
) -> None:
    assert plan.blank_command in commands
    assert all(command in commands for command in plan.cleanup_commands)
    assert ("pinctrl", "get", "18") in commands
