from __future__ import annotations

from typing import assert_type

from heart_rgb_matrix_driver import (
    ColorOrder,
    FrameCanvas,
    MatrixConfig,
    MatrixDriver,
    MatrixStats,
    WiringProfile,
    bridge_version,
)
from PIL import Image

assert_type(bridge_version(), str)
assert_type(
    MatrixConfig(
        wiring=WiringProfile.ThreePortActive,
        panel_rows=64,
        panel_cols=64,
        chain_length=1,
        parallel=1,
        color_order=ColorOrder.RGB,
    ),
    MatrixConfig,
)


def exercise_typed_api(matrix: MatrixDriver, canvas: FrameCanvas, image: Image.Image) -> None:
    assert_type(matrix.width, int)
    assert_type(matrix.height, int)
    assert_type(matrix.stats(), MatrixStats)
    assert_type(canvas.rgba_bytes(), bytes)
    canvas.SetImage(image, 0, 0)
    assert_type(matrix.SwapOnVSync(canvas), FrameCanvas)
