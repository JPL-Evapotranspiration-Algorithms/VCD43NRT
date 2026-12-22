"""Shared v1.7.0 runtime hardening helpers for issues #18-#21."""

from __future__ import annotations

from contextlib import contextmanager
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from filelock import SoftFileLock

logger = logging.getLogger(__name__)

DEFAULT_CONCURRENCY_QUOTA = 30
CMR_SLOT_STALE_SECONDS = 300.0
CONCURRENCY_QUOTA_ENV = "VCD43NRT_CONCURRENCY_QUOTA"
VJ209GA_CONCEPT_ID_ENV = "VCD43NRT_VJ209GA_CONCEPT_ID"


def resolve_vj209ga_concept_id(default_concept_id: str | None = None) -> str | None:
    """Resolve VJ209GA concept ID with env override taking precedence."""
    override = os.environ.get(VJ209GA_CONCEPT_ID_ENV)
    if override and override.strip():
        return override.strip()
    return default_concept_id


def open_validated_raster(path: Path, open_fn, quarantine_dir: Path | None = None):
    """Open a cached raster, quarantining/removing empty or unreadable files."""
    raster_path = Path(path)
    if not raster_path.exists():
        return None
    try:
        if raster_path.stat().st_size == 0:
            raster_path.unlink(missing_ok=True)
            return None
        return open_fn(raster_path)
    except Exception as exc:
        logger.warning("Quarantining unreadable raster %s: %s", raster_path, exc)
        q_dir = Path(quarantine_dir) if quarantine_dir is not None else raster_path.parent / ".quarantine"
        q_dir.mkdir(parents=True, exist_ok=True)
        q_name = f"{raster_path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}{raster_path.suffix}"
        q_path = q_dir / q_name
        try:
            shutil.move(str(raster_path), str(q_path))
        except OSError:
            raster_path.unlink(missing_ok=True)
        return None


@contextmanager
def cmr_concurrency_slot(
    slots_dir: Path,
    quota: int | None = None,
    stale_seconds: float = CMR_SLOT_STALE_SECONDS,
    poll_interval: float = 0.25,
):
    """Optional cross-process CMR concurrency lease outside per-key cache locks."""
    if quota is None or quota <= 0:
        yield None
        return

    slot_root = Path(slots_dir)
    slot_root.mkdir(parents=True, exist_ok=True)
    acquired: Path | None = None

    while acquired is None:
        now = time.time()
        for idx in range(quota):
            slot_path = slot_root / f"slot_{idx}.lease"
            lock_path = slot_root / f"slot_{idx}.lock"
            with SoftFileLock(str(lock_path), timeout=5):
                stale = False
                if slot_path.exists():
                    try:
                        stale = (now - slot_path.stat().st_mtime) > stale_seconds
                    except OSError:
                        stale = True
                if not slot_path.exists() or stale:
                    slot_path.write_text(f"{os.getpid()}:{now}\n", encoding="utf-8")
                    acquired = slot_path
                    break
        if acquired is None:
            time.sleep(poll_interval)

    try:
        yield acquired
    finally:
        if acquired is not None:
            acquired.unlink(missing_ok=True)


def classify_download_error(exc: Exception) -> str:
    """Classify download/validation exceptions for retry diagnostics."""
    if isinstance(exc, TimeoutError):
        return "socket_timeout"
    if isinstance(exc, OSError):
        return "network_os_error"
    return "hdf5_or_client_error"


def validate_and_promote_granule(staged_path: Path, target_path: Path, lock_timeout: float = 30.0) -> Path:
    """Validate non-empty staged granule and promote under a scoped target lock."""
    staged = Path(staged_path)
    target = Path(target_path)
    lock_path = Path(f"{target}.lock")
    with SoftFileLock(str(lock_path), timeout=lock_timeout):
        if not staged.exists() or staged.stat().st_size == 0:
            raise ValueError(f"HDF5 validation failed (empty staged file): {staged}")
        target.parent.mkdir(parents=True, exist_ok=True)
        staged.replace(target)
        return target
