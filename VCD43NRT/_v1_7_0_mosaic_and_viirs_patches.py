"""Helper snippets for VCD43NRT.py mosaic cache guards and VIIRS.py timeout/lock scoping."""

from pathlib import Path
from ._v1_7_0_hardening import (
    classify_download_error,
    open_validated_raster,
    validate_and_promote_granule,
)


def open_cached_mosaic(filename: str, cmap):
    raster = open_validated_raster(Path(filename), open_fn=lambda p: __import__("rasters").Raster.open(str(p), cmap=cmap))
    return raster


def promote_validated_granule(staged_path: str, target_path: str, lock_timeout: float = 30.0) -> str:
    return str(validate_and_promote_granule(Path(staged_path), Path(target_path), lock_timeout=lock_timeout))


def format_download_diagnostic(exc: Exception) -> str:
    return f"[{classify_download_error(exc)}] {exc}"
