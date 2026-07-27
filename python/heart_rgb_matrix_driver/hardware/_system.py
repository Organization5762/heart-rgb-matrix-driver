"""Shared process and Raspberry Pi safety boundaries."""

from __future__ import annotations

import os
import platform
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

PI_MODEL_PATH = Path("/proc/device-tree/model")
PI5_MODEL_TOKEN = "Raspberry Pi 5"


class CommandRunner(Protocol):
    def __call__(
        self, command: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]: ...


def run_command(
    command: Sequence[str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one checked command without a shell."""

    return subprocess.run(
        command,
        cwd=cwd,
        check=True,
        encoding="utf-8",
        text=True,
    )


def require_pi5_hardware() -> None:
    """Fail unless an explicitly requested mutation is running on a Pi 5."""

    try:
        model = PI_MODEL_PATH.read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError as error:
        raise RuntimeError(
            f"Hardware action requires {PI_MODEL_PATH} identifying a Raspberry Pi 5."
        ) from error
    if PI5_MODEL_TOKEN not in model:
        raise RuntimeError(
            f"Hardware action requires a Raspberry Pi 5; observed model {model.strip()!r}."
        )


def require_root() -> None:
    """Fail before system mutation when the process lacks root privileges."""

    if os.geteuid() != 0:
        raise PermissionError("Hardware installation requires root privileges.")


@dataclass(frozen=True, slots=True)
class HostIdentity:
    hostname: str
    kernel: str
    machine: str

    @classmethod
    def current(cls) -> HostIdentity:
        return cls(
            hostname=platform.node(),
            kernel=platform.release(),
            machine=platform.machine(),
        )
