import inspect
import logging
import os
import shutil
import tempfile
import threading
from datetime import date
from os.path import abspath, expanduser, join
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import earthaccess
import h5py
import pandas as pd
from dateutil import parser
from filelock import SoftFileLock
from rasters import Point, Polygon, RasterGeometry

from .constants import DEFAULT_CLIENT_ID, RETRIES, WORKING_DIRECTORY
from ._v1_7_0_hardening import classify_download_error, validate_and_promote_granule
from .exceptions import (
    AuxiliaryDownloadFailed,
    BRDFRetrievalFailed,
    CMRServerUnreachable,
    DownloadFailed,
    VCD43NRTError,
    VIIRSUnavailableError,
)
from .VIIRS_granule import VIIRSGranule
from .VIIRS_missions import (
    DEFAULT_MISSION,
    VIIRS_MISSIONS,
    mission_from_filename,
    modland_tile_from_filename,
    normalize_mission,
    normalize_mission_priority,
)
from .VIIRS_query import VIIRS_CMR_query

try:
    from .login import login
except ImportError:  # pragma: no cover - legacy direct-import fallback
    from login import login


logger = logging.getLogger(__name__)

_IN_FLIGHT_LOCKS_GUARD = threading.Lock()
_IN_FLIGHT_LOCKS: Dict[str, threading.Lock] = {}


def _in_flight_lock(key: str) -> threading.Lock:
    with _IN_FLIGHT_LOCKS_GUARD:
        return _IN_FLIGHT_LOCKS.setdefault(key, threading.Lock())


def _validate_hdf5_file(filepath: Path) -> None:
    if not filepath.exists():
        raise FileNotFoundError(f"Downloaded file does not exist: {filepath}")
    if filepath.stat().st_size <= 0:
        raise ValueError(f"Downloaded file is empty: {filepath}")
    with h5py.File(filepath, "r") as handle:
        list(handle.keys())


class VIIRS:
    DEFAULT_WORKING_DIRECTORY = WORKING_DIRECTORY
    DEFAULT_DOWNLOAD_DIRECTORY = "VIIRS_download"
    DEFAULT_PRODUCTS_DIRECTORY = "VIIRS_products"
    DEFAULT_MOSAIC_DIRECTORY = "VIIRS_mosaics"
    DEFAULT_RESAMPLING = "nearest"
    DEFAULT_DOWNLOAD_THREADS = 2
    DEFAULT_LOCK_TIMEOUT = 300.0
    DEFAULT_DOWNLOAD_TIMEOUT = 60.0

    PRODUCT_SHORT_NAME = "VIIRS"
    DEFAULT_MISSION = DEFAULT_MISSION
    GRANULE_CLASS = VIIRSGranule

    def __init__(
        self,
        working_directory: str = None,
        download_directory: str = None,
        products_directory: str = None,
        mosaic_directory: str = None,
        mission: str = None,
        mission_priority: Optional[Sequence[str]] = None,
        fallback_mode: bool = False,
        resampling: str = None,
        client_id: str = DEFAULT_CLIENT_ID,
        download_threads: int = DEFAULT_DOWNLOAD_THREADS,
        lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
        download_timeout: Optional[float] = DEFAULT_DOWNLOAD_TIMEOUT,
    ):
        if resampling is None:
            resampling = self.DEFAULT_RESAMPLING

        if mission is None:
            mission = self.DEFAULT_MISSION

        self.resampling = resampling
        self.mission = normalize_mission(mission)
        self.fallback_mode = bool(fallback_mode)
        self.mission_priority = normalize_mission_priority(
            mission_priority=mission_priority,
            mission=self.mission,
            fallback_mode=self.fallback_mode,
        )
        self.client_id = client_id
        self.download_threads = max(1, int(download_threads))
        self.lock_timeout = float(lock_timeout)
        self.download_timeout = float(download_timeout) if download_timeout is not None else None
        self._granules = pd.DataFrame(columns=["date_UTC", "tile", "mission", "granule"])

        if working_directory is None:
            working_directory = self.DEFAULT_WORKING_DIRECTORY

        working_directory = abspath(expanduser(working_directory))

        if download_directory is None:
            download_directory = join(working_directory, self.DEFAULT_DOWNLOAD_DIRECTORY)

        download_directory = abspath(expanduser(download_directory))

        if products_directory is None:
            products_directory = join(working_directory, self.DEFAULT_PRODUCTS_DIRECTORY)

        products_directory = abspath(expanduser(products_directory))

        if mosaic_directory is None:
            mosaic_directory = join(working_directory, self.DEFAULT_MOSAIC_DIRECTORY)

        mosaic_directory = abspath(expanduser(mosaic_directory))

        self.working_directory = working_directory
        self.download_directory = download_directory
        self.products_directory = products_directory
        self.mosaic_directory = mosaic_directory

        self.auth = login()

    @property
    def active_missions(self) -> Tuple[str, ...]:
        return self.mission_priority if self.fallback_mode else (self.mission,)

    @staticmethod
    def _granule_filename(granule: earthaccess.search.DataGranule) -> str:
        links = granule.data_links()
        if len(links) == 0:
            raise ValueError("granule is missing data links")
        return Path(links[0]).name

    def _download_output_path(self, granule: earthaccess.search.DataGranule) -> str:
        filename = self._granule_filename(granule)
        mission_key = mission_from_filename(filename)
        mission_cfg = VIIRS_MISSIONS[mission_key]
        date_utc = parser.parse(granule["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"]).date()

        return join(self.download_directory, mission_cfg.short_name, f"{date_utc:%Y.%m.%d}", filename)

    def _quarantine_corrupt_file(self, filepath: Path) -> None:
        quarantine_dir = Path(self.download_directory) / ".quarantine"
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        dest = quarantine_dir / f"{os.getpid()}_{filepath.name}"
        try:
            os.replace(filepath, dest)
        except OSError:
            filepath.unlink(missing_ok=True)

    def _call_earthaccess_download(
        self,
        granules: List[earthaccess.search.DataGranule],
        local_path: str,
    ):
        kwargs = {"local_path": local_path, "threads": self.download_threads}
        if self.download_timeout is not None:
            try:
                sig = inspect.signature(earthaccess.download)
                params = sig.parameters
                accepts_kwargs = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
                extra_kwargs = {}
                if "timeout" in params or accepts_kwargs:
                    extra_kwargs["timeout"] = self.download_timeout
                if "session" in params and getattr(self.auth, "session", None) is not None:
                    extra_kwargs["session"] = self.auth.session
                if extra_kwargs:
                    return earthaccess.download(granules, **kwargs, **extra_kwargs)
            except (TypeError, ValueError):
                pass

        try:
            return earthaccess.download(granules, local_path=local_path, threads=self.download_threads)
        except TypeError:
            return earthaccess.download(granules, local_path=local_path)

    def _search_for_mission(
        self,
        mission: str,
        start_date: Union[date, str],
        end_date: Union[date, str],
        geometry: Point or Polygon or RasterGeometry = None,
        tile: str = None,
    ) -> List[earthaccess.search.DataGranule]:
        return VIIRS_CMR_query(
            start_date=start_date,
            end_date=end_date,
            mission=mission,
            target_geometry=geometry,
            tile=tile,
            client_id=self.client_id,
            cache_dir=self.working_directory,
        )

    def _search_with_fallback(
        self,
        start_date: Union[date, str],
        end_date: Union[date, str],
        geometry: Point or Polygon or RasterGeometry = None,
        tile: str = None,
    ) -> List[earthaccess.search.DataGranule]:
        if tile is not None:
            for mission_key in self.active_missions:
                granules = self._search_for_mission(
                    mission=mission_key,
                    start_date=start_date,
                    end_date=end_date,
                    geometry=geometry,
                    tile=tile,
                )
                if len(granules) > 0:
                    return granules
            return []

        granules_by_key: Dict[Tuple[date, str], earthaccess.search.DataGranule] = {}
        for mission_key in self.active_missions:
            granules = self._search_for_mission(
                mission=mission_key,
                start_date=start_date,
                end_date=end_date,
                geometry=geometry,
            )

            for granule in granules:
                filename = self._granule_filename(granule)
                key = (
                    parser.parse(granule["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"]).date(),
                    modland_tile_from_filename(filename),
                )
                if key not in granules_by_key:
                    granules_by_key[key] = granule

        return sorted(
            granules_by_key.values(),
            key=lambda granule: granule["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"],
        )

    def add_granules(self, granules: List[earthaccess.search.DataGranule]):
        data = pd.DataFrame(
            [
                {
                    "date_UTC": parser.parse(granule["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"]).date(),
                    "tile": modland_tile_from_filename(self._granule_filename(granule)),
                    "mission": mission_from_filename(self._granule_filename(granule)),
                    "granule": granule,
                }
                for granule in granules
            ]
        )

        if len(data) == 0:
            return

        priority_index = {mission: idx for idx, mission in enumerate(self.active_missions)}

        combined = pd.concat([self._granules, data], ignore_index=True)
        combined["priority"] = combined["mission"].map(lambda value: priority_index.get(value, len(priority_index)))
        combined = combined.sort_values(by=["date_UTC", "tile", "priority"])
        self._granules = combined.drop_duplicates(subset=["date_UTC", "tile"], keep="first").drop(columns=["priority"])

    def download_granules(self, granules: List[earthaccess.search.DataGranule]) -> List[str]:
        if len(granules) == 0:
            return []

        output_paths: List[str] = []
        pending_targets: List[Tuple[earthaccess.search.DataGranule, Path]] = []

        # Scope per-target locks strictly to initial cache validation/quarantine.
        for granule in granules:
            output_path = Path(self._download_output_path(granule))
            lock_path = Path(f"{output_path}.lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with SoftFileLock(str(lock_path), timeout=self.lock_timeout):
                if output_path.exists():
                    try:
                        _validate_hdf5_file(output_path)
                        output_paths.append(str(output_path))
                        continue
                    except Exception as exc:
                        logger.warning(f"Quarantining invalid cached HDF5 file {output_path}: {exc}")
                        self._quarantine_corrupt_file(output_path)

            pending_targets.append((granule, output_path))

        if len(pending_targets) == 0:
            logger.info("All VIIRS granules have already been downloaded and validated")
            return output_paths

        granules_to_download = [granule for granule, _ in pending_targets]
        targets_by_filename = {
            self._granule_filename(granule): output_path for granule, output_path in pending_targets
        }
        promoted_paths: Dict[str, str] = {}

        temporary_parent_directory = join(self.download_directory, "tmp")
        os.makedirs(temporary_parent_directory, exist_ok=True)
        temporary_download_directory = tempfile.mkdtemp(dir=temporary_parent_directory)

        try:
            last_download_exception = None
            for _ in range(0, RETRIES):
                remaining_granules = []
                for granule in granules_to_download:
                    output_path = targets_by_filename[self._granule_filename(granule)]
                    lock_path = Path(f"{output_path}.lock")
                    lock_path.parent.mkdir(parents=True, exist_ok=True)
                    with SoftFileLock(str(lock_path), timeout=self.lock_timeout):
                        if output_path.exists():
                            try:
                                _validate_hdf5_file(output_path)
                                promoted_paths[self._granule_filename(granule)] = str(output_path)
                                continue
                            except Exception:
                                self._quarantine_corrupt_file(output_path)
                    remaining_granules.append(granule)

                granules_to_download = remaining_granules
                if len(granules_to_download) == 0:
                    break

                download_exception = None
                downloaded_granules = []

                target_keys = sorted(
                    {str(targets_by_filename[self._granule_filename(g)]) for g in granules_to_download}
                )
                acquired_locks = [_in_flight_lock(k) for k in target_keys]
                for lk in acquired_locks:
                    lk.acquire()

                try:
                    still_needed = []
                    for granule in granules_to_download:
                        fname = self._granule_filename(granule)
                        output_path = targets_by_filename[fname]
                        lock_path = Path(f"{output_path}.lock")
                        lock_path.parent.mkdir(parents=True, exist_ok=True)
                        with SoftFileLock(str(lock_path), timeout=self.lock_timeout):
                            if output_path.exists():
                                try:
                                    _validate_hdf5_file(output_path)
                                    promoted_paths[fname] = str(output_path)
                                    continue
                                except Exception:
                                    self._quarantine_corrupt_file(output_path)
                        still_needed.append(granule)

                    if not still_needed:
                        granules_to_download = []
                        break

                    granules_to_download = still_needed

                    try:
                        file_paths = self._call_earthaccess_download(
                            granules_to_download,
                            local_path=temporary_download_directory,
                        )
                    except Exception as exc:
                        download_exception = exc
                        file_paths = []

                    if download_exception is None:
                        for granule, download_file_path in zip(granules_to_download, file_paths):
                            if isinstance(download_file_path, Exception):
                                if download_exception is None:
                                    download_exception = download_file_path
                                continue

                            staged_path = Path(download_file_path)
                            try:
                                _validate_hdf5_file(staged_path)
                            except Exception as validation_error:
                                self._quarantine_corrupt_file(staged_path)
                                if download_exception is None:
                                    download_exception = validation_error
                                continue

                            fname = self._granule_filename(granule)
                            output_path = targets_by_filename[fname]
                            try:
                                promoted = validate_and_promote_granule(
                                    staged_path=staged_path,
                                    target_path=output_path,
                                    lock_timeout=self.lock_timeout,
                                )
                                _validate_hdf5_file(promoted)
                            except Exception as promote_error:
                                self._quarantine_corrupt_file(output_path if output_path.exists() else staged_path)
                                if download_exception is None:
                                    download_exception = promote_error
                                continue

                            promoted_paths[fname] = str(promoted)
                            downloaded_granules.append(granule)
                finally:
                    for lk in reversed(acquired_locks):
                        lk.release()

                if download_exception is not None:
                    last_download_exception = download_exception
                    for granule in downloaded_granules:
                        granules_to_download.remove(granule)
                    err_kind = classify_download_error(download_exception)
                    logger.warning(
                        "Encountered [%s] while downloading VIIRS files:",
                        err_kind,
                        exc_info=download_exception,
                    )
                    logger.info(
                        f"Retrying the VIIRS download with the remaining {len(granules_to_download)} granules."
                    )
                else:
                    granules_to_download = []
                    break

            if len(granules_to_download) > 0:
                raise DownloadFailed(
                    f"Error when downloading VIIRS files: {last_download_exception}"
                ) from last_download_exception
        finally:
            shutil.rmtree(temporary_download_directory, ignore_errors=True)

        for granule in granules:
            fname = self._granule_filename(granule)
            path_str = promoted_paths.get(fname)
            if path_str and path_str not in output_paths:
                output_paths.append(path_str)

        return output_paths

    def prefetch(
        self,
        start_date: Union[date, str],
        end_date: Union[date, str],
        geometry: Point or Polygon or RasterGeometry = None,
    ):
        granules = self._search_with_fallback(start_date=start_date, end_date=end_date, geometry=geometry)
        self.add_granules(granules)
        self.download_granules(granules)

    def search(self, date_UTC: date, tile: str) -> Union[earthaccess.search.DataGranule, None]:
        if "date_UTC" not in self._granules.columns:
            raise ValueError("date_UTC column not in granules table")

        subset = self._granules[(self._granules["date_UTC"] == date_UTC) & (self._granules["tile"] == tile)]
        if len(subset) > 0:
            return subset.iloc[0].granule

        granules = self._search_with_fallback(start_date=date_UTC, end_date=date_UTC, tile=tile)

        if len(granules) == 0:
            return None

        if len(granules) > 1:
            logger.warning("Found more VIIRS granules than expected")

        self.add_granules(granules)

        return granules[0]

    def granule(self, date_UTC: date, tile: str):
        if isinstance(date_UTC, str):
            date_UTC = parser.parse(date_UTC).date()

        logger.info(f"searching {self.PRODUCT_SHORT_NAME} tile {tile} date {date_UTC}")
        granule = self.search(date_UTC=date_UTC, tile=tile)

        if granule is None:
            raise VIIRSUnavailableError(f"{self.PRODUCT_SHORT_NAME} URL not available at tile {tile} on date {date_UTC}")

        output_path = self.download_granules([granule])[0]

        return self.GRANULE_CLASS(filename=output_path, products_directory=self.products_directory)