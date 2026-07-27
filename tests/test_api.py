from __future__ import annotations

from importlib.metadata import version

import heart_rgb_matrix_driver as rgb_matrix
import pytest
from PIL import Image


def test_public_python_api_uses_simulated_backend_without_hardware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HEART_PI5_MATRIX_BACKEND", "simulated")

    assert rgb_matrix.bridge_version() == version("heart-rgb-matrix-driver")

    config = rgb_matrix.MatrixConfig(
        wiring=rgb_matrix.WiringProfile.ThreePortActive,
        panel_rows=2,
        panel_cols=3,
        chain_length=1,
        parallel=1,
        color_order=rgb_matrix.ColorOrder.RGB,
    )
    matrix = rgb_matrix.MatrixDriver(config)

    try:
        assert matrix.width == 3
        assert matrix.height == 2

        canvas = matrix.CreateFrameCanvas()
        canvas.SetImage(Image.new("RGB", (1, 1), "red"), 0, 0)
        assert matrix.SwapOnVSync(canvas) is canvas

        stats = matrix.stats()
        assert stats.width == 3
        assert stats.height == 2
        assert stats.backend_name == "simulated"
    finally:
        matrix.close()
