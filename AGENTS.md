# Repository Instructions

These instructions apply to the entire repository.

## Compatibility

- Keep the public Python package name `heart_rgb_matrix_driver` and Rust package
  name `heart-rgb-matrix-driver`.
- Treat exported Rust symbols, Python imports, and existing `HEART_*`
  environment variables as compatibility-facing interfaces. Do not rename or
  remove them without an explicit migration plan.
- Keep the default development and test path independent of Raspberry Pi
  hardware. Hardware probes must be opt-in and must identify the exact device
  they access.

## Code and generated assets

- Keep Python imports at module scope.
- Keep the Python wrapper typed and the `py.typed` marker in distributions.
- After changing the PyO3 API, run
  `uv run cargo run --locked --features stubgen --bin stub_gen` and commit the resulting
  `_heart_rgb_matrix_driver.pyi`.
- After changing a PIO source or generator, run
  `uv run python tools/generate_pi5_pio_programs.py` and commit the resulting
  Rust constants.
- Do not hand-edit generated files when their generator can express the change.

## Validation

Run the checks relevant to every change:

```console
uv sync --locked
uv run maturin develop --uv --release --locked
uv run pytest
uv run cargo fmt --check
uv run cargo clippy --all-targets --all-features --locked -- -D warnings
uv run cargo test --all-targets --locked
uv run mypy
uv run python -m mypy.stubtest heart_rgb_matrix_driver
uv run maturin build --release --locked --compatibility pypi
```

Generation checks must also leave the working tree unchanged.
