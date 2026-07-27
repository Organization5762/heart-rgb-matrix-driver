from __future__ import annotations

import pytest
from heart_rgb_matrix_driver.hardware.runtime_cli import _clear_and_close


class InjectedFailingDriver:
    def __init__(self) -> None:
        self.close_called = False

    def clear(self) -> None:
        raise RuntimeError("injected clear failure")

    def close(self) -> None:
        self.close_called = True
        raise RuntimeError("injected close failure")


def test_clear_failure_still_closes_and_preserves_both_failures() -> None:
    driver = InjectedFailingDriver()

    with pytest.raises(ExceptionGroup) as raised:
        _clear_and_close(driver)

    assert driver.close_called
    assert [str(error) for error in raised.value.exceptions] == [
        "injected clear failure",
        "injected close failure",
    ]
