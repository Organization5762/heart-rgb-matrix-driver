from __future__ import annotations

import pytest
from heart_rgb_matrix_driver.hardware.cli import main


@pytest.mark.parametrize(("command"), ("gpio-diagnostic", "qualify-totem3"))
def test_delegated_hardware_command_help_is_direct_and_successful(
    command: str,
) -> None:
    with pytest.raises(SystemExit) as raised:
        main((command, "--help"))

    assert raised.value.code == 0
