from __future__ import annotations

from PIL import Image

import heart_rgb_matrix_driver as rgb_matrix


def test_public_python_api_uses_simulated_backend_without_hardware() -> None:
    assert rgb_matrix.bridge_version() == "0.1.0"

    config = rgb_matrix.MatrixConfig(
        wiring=rgb_matrix.WiringProfile.Regular,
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
        assert stats.backend_name
    finally:
        matrix.close()
