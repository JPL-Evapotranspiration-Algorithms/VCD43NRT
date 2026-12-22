import hashlib
import json
import logging
import os
import random
import tempfile
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, List, Optional, Union

import colored_logging as cl
import earthaccess
from dateutil import parser
from filelock import FileLock
from rasters import Point, Polygon, RasterGeometry

from ._v1_7_0_hardening import CMR_SLOT_STALE_SECONDS, cmr_concurrency_slot
from .constants import (
    CMR_BACKOFF_SECONDS,
    CMR_CACHE_TTL_SECONDS,
    CMR_RETRIES,
    CONCURRENCY_QUOTA_ENV,
    DEFAULT_CLIENT_ID,
    WORKING_DIRECTORY,
)
from .VIIRS_missions import VIIRS_MISSIONS, normalize_mission

try:
    from .exceptions import CMRServerUnreachable
except ImportError:  # pragma: no cover - legacy direct-import fallback
    from exceptions import CMRServerUnreachable


logger = logging.getLogger(__name__)


def _resolve_concurrency_quota(concurrency_quota: Optional[int]) -> Optional[int]:
    if concurrency_quota is not None:
        return int(concurrency_quota)
    raw = os.environ.get(CONCURRENCY_QUOTA_ENV)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", CONCURRENCY_QUOTA_ENV, raw)
        return None


def earliest_datetime(date_in: Union[date, str]) -> datetime:
    if isinstance(date_in, str):
        datetime_in = parser.parse(date_in)
    else:
        datetime_in = date_in

    date_string = datetime_in.strftime("%Y-%m-%d")
    return parser.parse(f"{date_string}T00:00:00Z")


def latest_datetime(date_in: Union[date, str]) -> datetime:
    if isinstance(date_in, str):
        datetime_in = parser.parse(date_in)
    else:
        datetime_in = date_in

    date_string = datetime_in.strftime("%Y-%m-%d")
    return parser.parse(f"{date_string}T23:59:59Z")


def _geometry_cache_key(target_geometry: Any) -> Any:
    if target_geometry is None:
        return None
    if isinstance(target_geometry, Point):
        return ("point", target_geometry.x, target_geometry.y)
    if isinstance(target_geometry, Polygon):
        ring = target_geometry.exterior
        if not ring.is_ccw:
            ring = ring.reverse()
        return ("polygon", list(ring.coords))
    if isinstance(target_geometry, RasterGeometry):
        ring = target_geometry.corner_polygon_latlon.exterior
        if not ring.is_ccw:
            ring = ring.reverse()
        return ("raster_geometry", list(ring.coords))
    return ("repr", repr(target_geometry))


def _cmr_cache_dir(cache_dir: Optional[Union[str, Path]] = None) -> Path:
    base = Path(cache_dir) if cache_dir is not None else Path(os.path.expanduser(WORKING_DIRECTORY))
    return base / ".cmr_cache"


def _cmr_cache_key(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _apply_client_id(query: Any, client_id: Optional[str]) -> None:
    if not client_id:
        return
    headers = getattr(query, "headers", None)
    if isinstance(headers, dict):
        headers.setdefault("Client-Id", client_id)


def _granule_sort_key(granule: Any) -> str:
    if isinstance(granule, dict):
        umm = granule.get("umm", {})
        temporal = umm.get("TemporalExtent", {})
        range_dt = temporal.get("RangeDateTime", {})
        return str(range_dt.get("BeginningDateTime", ""))
    return str(granule["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"])


def _granule_native_id(granule: Any) -> str:
    if isinstance(granule, dict):
        meta = granule.get("meta", {})
        return str(meta.get("native-id", granule))
    return str(granule["meta"]["native-id"])


def _read_cached_granules(cache_path: Path, ttl_seconds: float) -> Optional[List[Any]]:
    if ttl_seconds <= 0.0 or not cache_path.exists():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    timestamp = payload.get("timestamp")
    granules = payload.get("granules")
    if not isinstance(timestamp, (int, float)) or not isinstance(granules, list):
        return None
    if (time.time() - float(timestamp)) > ttl_seconds:
        return None
    return granules


def _write_cached_granules(cache_path: Path, granules: List[Any]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"timestamp": time.time(), "granules": granules}
    serialized = json.dumps(payload, default=str).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".cmr_", suffix=".tmp", dir=str(cache_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, cache_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _fetch_granules_with_retry(
    query: Any,
    mission_display_name: str,
    retries: int,
    backoff_seconds: float,
) -> List[Any]:
    max_attempts = max(1, int(retries))
    fetched: Optional[List[Any]] = None

    for attempt in range(1, max_attempts + 1):
        try:
            fetched = query.get()
            break
        except Exception as e:
            if attempt >= max_attempts:
                raise CMRServerUnreachable(e) from e
            delay = backoff_seconds * (2 ** (attempt - 1)) + random.uniform(0.0, 1.0)
            logger.warning(
                f"CMR query failed for {mission_display_name} "
                f"(attempt {attempt}/{max_attempts}): {e}; retrying in {delay:.1f}s"
            )
            time.sleep(delay)

    return list(fetched or [])


def VIIRS_CMR_query(
    start_date: Union[date, str],
    end_date: Union[date, str],
    mission: str,
    target_geometry: Union[Point, Polygon, RasterGeometry, None] = None,
    tile: Optional[str] = None,
    retries: int = CMR_RETRIES,
    backoff_seconds: float = CMR_BACKOFF_SECONDS,
    client_id: Optional[str] = DEFAULT_CLIENT_ID,
    cache_dir: Optional[Union[str, Path]] = None,
    cache_ttl_seconds: float = CMR_CACHE_TTL_SECONDS,
    lock_timeout: float = 300.0,
    concurrency_quota: Optional[int] = None,
) -> List[Any]:
    mission_key = normalize_mission(mission)
    mission_config = VIIRS_MISSIONS[mission_key]

    start_dt = earliest_datetime(start_date)
    end_dt = latest_datetime(end_date)

    query = earthaccess.granule_query().temporal(start_dt, end_dt)

    concept_id = mission_config.concept_id
    if concept_id:
        query = query.concept_id(concept_id)
    else:
        query = query.short_name(mission_config.short_name)

    if isinstance(target_geometry, Point):
        query = query.point(target_geometry.x, target_geometry.y)
    if isinstance(target_geometry, Polygon):
        ring = target_geometry.exterior
        if not ring.is_ccw:
            ring = ring.reverse()
        query = query.polygon(ring.coords)
    if isinstance(target_geometry, RasterGeometry):
        ring = target_geometry.corner_polygon_latlon.exterior
        if not ring.is_ccw:
            ring = ring.reverse()
        query = query.polygon(ring.coords)
    if tile is not None:
        query = query.readable_granule_name(f"*.{tile}.*")

    _apply_client_id(query, client_id)

    cache_key = _cmr_cache_key(
        {
            "mission": mission_key,
            "concept_id": concept_id,
            "short_name": mission_config.short_name,
            "start_dt": start_dt.isoformat(),
            "end_dt": end_dt.isoformat(),
            "geometry": _geometry_cache_key(target_geometry),
            "tile": tile,
            "client_id": client_id,
        }
    )
    cmr_dir = _cmr_cache_dir(cache_dir)
    cache_path = cmr_dir / f"{cache_key}.json"
    lock_path = cmr_dir / f"{cache_key}.lock"
    quota = _resolve_concurrency_quota(concurrency_quota)
    slots_dir = cmr_dir / ".slots"

    granules: Optional[List[Any]] = None
    with cmr_concurrency_slot(slots_dir=slots_dir, quota=quota, stale_seconds=CMR_SLOT_STALE_SECONDS):
        if cache_ttl_seconds > 0.0:
            cmr_dir.mkdir(parents=True, exist_ok=True)
            with FileLock(str(lock_path), timeout=lock_timeout):
                granules = _read_cached_granules(cache_path, cache_ttl_seconds)
                if granules is not None:
                    logger.info(f"CMR cache hit for {mission_config.display_name} ({cache_path.name})")
                else:
                    granules = _fetch_granules_with_retry(
                        query=query,
                        mission_display_name=mission_config.display_name,
                        retries=retries,
                        backoff_seconds=backoff_seconds,
                    )
                    _write_cached_granules(cache_path, granules)
        else:
            granules = _fetch_granules_with_retry(
                query=query,
                mission_display_name=mission_config.display_name,
                retries=retries,
                backoff_seconds=backoff_seconds,
            )

    granules = sorted(granules, key=_granule_sort_key)

    logger.info(f"Found the following granules for {mission_config.display_name} using the CMR search:")
    for granule in granules:
        logger.info("  " + cl.file(_granule_native_id(granule)))
    logger.info(f"Number of {mission_config.display_name} granules found using CMR search: {len(granules)}")

    return granules
