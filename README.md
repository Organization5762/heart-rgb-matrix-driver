# heart-rgb-matrix-driver

`heart-rgb-matrix-driver` is a native HUB75 RGB matrix runtime with Rust and
Python APIs. It accepts RGBA frames, converts them to the display's RGB888
layout, queues frames on a background worker, and exposes Raspberry Pi 5
transport and diagnostic tools.

The project is currently an alpha release. The Python package name is
`heart_rgb_matrix_driver`; the Rust package name is
`heart-rgb-matrix-driver`, with the Rust library imported as
`heart_rgb_matrix_driver`.

## Python API

The Python wrapper follows the common `rgbmatrix` canvas workflow while also
providing direct frame submission:

```python
from PIL import Image

from heart_rgb_matrix_driver import (
    ColorOrder,
    MatrixConfig,
    MatrixDriver,
    WiringProfile,
)

config = MatrixConfig(
    wiring=WiringProfile.ThreePortActive,
    panel_rows=64,
    panel_cols=64,
    chain_length=1,
    parallel=1,
    color_order=ColorOrder.RGB,
)
matrix = MatrixDriver(config)

try:
    canvas = matrix.CreateFrameCanvas()
    canvas.SetImage(Image.new("RGB", (64, 64), "red"), 0, 0)
    matrix.SwapOnVSync(canvas)
finally:
    matrix.close()
```

On unsupported hosts the driver selects a simulated backend, so applications
and tests can exercise the API without RGB matrix hardware.

## Raspberry Pi 5 backend

The Pi 5 runtime can submit RGB888 frames to the `/dev/rp1-hub75` kernel
interface. It configures the device, maps its shared slots, queues frames, and
exposes packer, presentation, and worker counters through Rust, Python, and the
`rp1_hub75_stats` binary.

The display-side worker must signal vertical synchronization at a safe frame
boundary. The userspace runtime detects queued frames that make no presentation
progress and reports the stalled worker instead of silently treating transport
success as display success.

Existing `HEART_*` environment-variable names remain supported for
compatibility. The most common settings are:

- `HEART_MATRIX_MAX_PENDING_FRAMES`: bounded pending-frame count.
- `HEART_RGB_MATRIX_BRIGHTNESS`: normalized output brightness from `0.0` to
  `1.0`.
- `HEART_RGB_MATRIX_GAMMA`: numeric gamma or `cie1931`.
- `HEART_PI5_MATRIX_BACKEND`: Pi 5 backend selection: `auto`,
  `rp1-hub75`, `rp1-sram-rgb888`, or `simulated`.
- `HEART_RP1_HUB75_WAIT_PRESENT_TIMEOUT_NS`: optional presentation wait.
- `HEART_RP1_HUB75_LOG_STATS`: enable packer and presentation diagnostics.

See [runtime tuning](src/runtime/tuning.rs) for the complete set and defaults.
Tuning values are cached when first read and should be set before constructing
a driver.

The package also owns the focused external-scanner hardware closure needed by
the production four-panel totem layout: kernel module/UAPI, the single audited
regular P0/P1 chain2 scanner profile at PWM 6/8/11, SRAM helpers, safe scanner
lifecycle, installed diagnostics, and exclusive systemd or Supervisor assets.
Installation is a non-mutating plan unless `--execute` is supplied:

```console
heart-rgb-hardware install \
  --scanner-executable /absolute/venv/bin/heart-rgb-scanner \
  --service-manager systemd
sudo heart-rgb-hardware install \
  --scanner-executable /absolute/venv/bin/heart-rgb-scanner \
  --service-manager systemd \
  --execute --build
```

Requested hardware execution never falls back to simulation. The scanner
requires an explicit `--execute`, Raspberry Pi 5 preflight, root access,
`/dev/rp1-hub75`, `/dev/mem`, and `pinctrl`. `--simulate` is an explicit,
hardware-free scanner/runtime qualification mode. See
[RP1 hardware deployment](docs/RP1_HARDWARE_DEPLOYMENT.md) for ownership,
rollback, diagnostics, and physical-device evidence.

## Platform and ABI support

Python wheels use CPython's stable ABI with a `cp311-abi3` tag. CI verifies the
minimum supported GIL-enabled CPython 3.11 runtime and reuses the same Linux
x86_64 wheel on GIL-enabled CPython 3.14. PyPy and free-threaded CPython are not
currently validated.

| Environment | Hosted CI evidence | Runtime expectation |
| --- | --- | --- |
| Linux x86_64 | Builds and imports a `manylinux2014` wheel; runs the simulated API on Python 3.11 and 3.14. | Supported without Raspberry Pi hardware through the simulated backend. |
| Linux aarch64 | Builds and imports a `manylinux2014` wheel on a generic GitHub-hosted ARM64 runner; runs the simulated API on Python 3.11. | Intended wheel for 64-bit Raspberry Pi OS, subject to the hardware requirements below. |
| macOS arm64 | Builds and imports a native wheel; runs the simulated API on Python 3.11. | Supported for development and simulation only. |
| Other targets | No wheel or import job. | Windows, Intel macOS, 32-bit Raspberry Pi OS, and other targets have no compatibility claim yet. |

Hosted CI does not contain a Raspberry Pi, HUB75 panel, RP1 peripheral, or
patched kernel. It therefore does not exercise GPIO, ioctl/mmap behavior,
presentation timing, or image output. The Pi 5 hardware backend requires
64-bit Raspberry Pi OS, a kernel exposing `/dev/rp1-hub75`, and a compatible
display-side worker. Those requirements need a separate physical-device test;
a successful aarch64 wheel job proves packaging and generic ARM64 execution,
not hardware operation.

CI stores build products as run artifacts without publishing them:

- `wheel-manylinux2014-x86_64`
- `wheel-manylinux2014-aarch64`
- `wheel-macos-arm64`
- `sdist`

The wheel filenames follow
`heart_rgb_matrix_driver-<version>-cp311-abi3-<platform>.whl`; the source
distribution follows `heart_rgb_matrix_driver-<version>.tar.gz`.

## Development

Prerequisites are Rust, Python 3.11 or newer, and
[uv](https://docs.astral.sh/uv/).

```console
uv sync --locked
uv run maturin develop --uv --release --locked
uv run pytest
uv run cargo fmt --check
uv run cargo clippy --all-targets --all-features --locked -- -D warnings
uv run cargo test --all-targets --locked
uv run mypy
uv run python -m mypy.stubtest heart_rgb_matrix_driver
uv run maturin build --release --locked --compatibility pypi --out dist
uv run maturin sdist --out dist
```

The checked-in [`rust-toolchain.toml`](rust-toolchain.toml) pins the Rust
compiler and required formatting/lint components. `Cargo.lock` and `uv.lock`
pin the Rust and Python development dependency graphs. A source checkout can
build wheels and source distributions, but no command in this repository
publishes them.

Regenerate the native extension stub after changing the PyO3 API:

```console
uv run cargo run --locked --features stubgen --bin stub_gen
```

Regenerate the checked-in Rust PIO constants after changing a program in
[`pio/`](pio/):

```console
uv run python tools/generate_pi5_pio_programs.py
```

Both generation commands must leave the working tree unchanged when their
inputs have not changed.

## Repository layout

- [`src/`](src/) contains the Rust runtime, PyO3 extension, and diagnostic
  binaries.
- [`python/heart_rgb_matrix_driver/`](python/heart_rgb_matrix_driver/) contains
  the typed Python wrapper.
- [`pio/`](pio/) contains RP1 PIO source programs.
- [`tools/`](tools/) contains deterministic generators.
- [`tests/`](tests/) contains Python API and typing smoke coverage.
- [`python/heart_rgb_matrix_driver/hardware/assets/`](python/heart_rgb_matrix_driver/hardware/assets/)
  contains the focused installed kernel/scanner/service closure.

## Provenance

This repository was extracted with `git subtree split` from
`rust/heart_rgb_matrix_driver` in `Organization5762/heart`.

- Source Heart commit:
  `786dacb390476c6fffe43c9a76e47e5031869408`
- Resulting subtree split commit:
  `8ab02f50c5f63ce5d6f35d89e598977d99281b3e`

The split commit is the initial `main` commit in this repository and retains the
package's four meaningful source commits. Standalone repository changes begin
after that commit.

## License

The Python and Rust runtime is licensed under the
[Apache License 2.0](LICENSE). Packaged Linux kernel, UAPI, scanner, helper,
and deployment assets form a mixed-license aggregate described in
[HARDWARE_ASSET_LICENSES.md](HARDWARE_ASSET_LICENSES.md); applicable full
license and exception texts ship in `LICENSES/`.

Release history and extraction provenance are recorded in
[`CHANGELOG.md`](CHANGELOG.md).
