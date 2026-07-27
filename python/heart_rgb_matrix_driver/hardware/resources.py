"""Access hardware assets from wheels and source distributions."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import PurePosixPath

PACKAGE_NAME = "heart_rgb_matrix_driver.hardware"


def assets() -> Traversable:
    """Return the installed hardware asset directory."""

    return files(PACKAGE_NAME).joinpath("assets")


def iter_asset_files(
    root: Traversable | None = None,
) -> Iterator[tuple[PurePosixPath, Traversable]]:
    """Yield every packaged hardware file with its asset-relative path."""

    asset_root = assets() if root is None else root
    yield from _walk(asset_root, PurePosixPath())


def _walk(
    directory: Traversable, relative_directory: PurePosixPath
) -> Iterator[tuple[PurePosixPath, Traversable]]:
    for child in sorted(directory.iterdir(), key=lambda item: item.name):
        relative_path = relative_directory / child.name
        if child.is_dir():
            yield from _walk(child, relative_path)
        else:
            yield relative_path, child
