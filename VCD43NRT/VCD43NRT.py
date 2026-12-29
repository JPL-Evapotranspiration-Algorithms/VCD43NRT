"""
VCD43NRT: VIIRS Climate Data Record (CDR) Near Real-Time BRDF/Albedo Algorithm

This module implements the Visible Infrared Imaging Radiometer Suite (VIIRS) 
Climate Data Record Near Real-Time (NRT) algorithm for retrieving directional 
Bidirectional Reflectance Distribution Function (BRDF) parameters, spectral 
reflectance, Normalized Difference Vegetation Index (NDVI), and broadband 
albedo products.

The algorithm retrieves BRDF parameters using a linear kernel-driven BRDF 
model inversion approach, processing 16-day observations from the VIIRS 
instrument aboard NOAA's Suomi-NPP (SNPP) and NOAA-20/JPSS-1 satellites. 
The BRDF inversion is based on the semi-empirical framework described in 
Wanner et al. (1995) and implemented using techniques from Lewis (1995).

References:
    Wanner, W., Li, X., & Strahler, A. H. (1995). On the derivation of kernels 
    for kernel-driven models of bidirectional reflectance. Journal of 
    Geophysical Research, 100(D10), 21077-21089.
    
    Lewis, P. (1995). The utility of kernel-driven BRDF models in global BRDF 
    and albedo estimation. Journal of Geophysical Research, 100(D10), 
    21097-21112.
    
    Franch, B., Vermote, E., Roger, J. C., Murphy, K., Becker-Reshef, I., 
    Justice, C., ... & Santamaria-Artigas, A. (2014). A 30+ year AVHRR 
    land-surface reflectance climate data record. Remote Sensing of 
    Environment, 145, 88-102.
"""

import argparse
import inspect
import json
import logging
import os
import shutil
import sys
import uuid
import warnings
from datetime import date, datetime, timedelta, timezone
from glob import glob
from os.path import abspath, basename, dirname, exists, expanduser, join, splitext
from pathlib import Path
from typing import List, Optional, Sequence, Union

import colored_logging as cl
import dateutil
import numpy as np
import rasters
import sun_angles
from dateutil import parser
from filelock import SoftFileLock
from GEOS5FP import GEOS5FP, FailedGEOS5FPDownload
from matplotlib.colors import Colormap
from modland import find_modland_tiles, generate_modland_grid, parsehv
from pytictoc import TicToc
from rasters import Point, Polygon, Raster, RasterGeometry

if __package__:
    try:
        from ._brdf_rust import nrt_brdf_all
    except ImportError as exc:
        raise ImportError(
            "Failed to import compiled Rust extension 'VCD43NRT._brdf_rust'. "
            "Build it in editable mode with 'make rust-build' (or 'maturin develop --manifest-path rust/Cargo.toml'), "
            "or install a prebuilt wheel matching your Python version and platform."
        ) from exc
    from ._v1_7_0_hardening import open_validated_raster
    from .BRDF import bidirectional_reflectance
    from .constants import DEFAULT_CLIENT_ID
    from .exceptions import (
        AuxiliaryDownloadFailed,
        BRDFRetrievalFailed,
        CMRServerUnreachable,
        DownloadFailed,
        VCD43NRTError,
        VIIRSUnavailableError,
    )
    from .VIIRS import VIIRS
    from .VIIRS_granule import ALBEDO_COLORMAP, NDVI_COLORMAP, _atomic_write_geotiff
    from .VIIRS_missions import normalize_mission, normalize_mission_priority
    from .VIIRSDownloader import VIIRSDownloaderAlbedo, VIIRSDownloaderNDVI
    from .VJ109GA import VJ109GA
    from .VJ209GA import VJ209GA
    from .VNP09GA import VNP09GA
    from .VNP09GA_granule import VNP09GAGranule
    from .version import __version__ as version
else:  # pragma: no cover - direct script execution fallback
    from _brdf_rust import nrt_brdf_all
    from _v1_7_0_hardening import open_validated_raster
    from BRDF import bidirectional_reflectance
    from constants import DEFAULT_CLIENT_ID
    from exceptions import (
        AuxiliaryDownloadFailed,
        BRDFRetrievalFailed,
        CMRServerUnreachable,
        DownloadFailed,
        VCD43NRTError,
        VIIRSUnavailableError,
    )
    from VIIRS import VIIRS
    from VIIRS_granule import ALBEDO_COLORMAP, NDVI_COLORMAP, _atomic_write_geotiff
    from VIIRS_missions import normalize_mission, normalize_mission_priority
    from VIIRSDownloader import VIIRSDownloaderAlbedo, VIIRSDownloaderNDVI
    from VJ109GA import VJ109GA
    from VJ209GA import VJ209GA
    from VNP09GA import VNP09GA
    from VNP09GA_granule import VNP09GAGranule
    from version import __version__ as version

# Default BRDF weighting: use weighted least squares regression for inversion
DEFAULT_WEIGHTED = True

# Default scale factor for BRDF model kernels (in units of 1/cos(SZA))
# This follows conventions from Strahler & Muller (1999)
DEFAULT_SCALE = 1.87

logger = logging.getLogger(__name__)


def _init_geos5fp(connection: GEOS5FP, client_id: str) -> GEOS5FP:
    if connection is None or not isinstance(connection, type):
        return connection
    params = inspect.signature(connection).parameters
    if "client_id" in params:
        return connection(client_id=client_id)
    try:
        return connection(client_id=client_id)
    except TypeError:
        return connection()


def _calculate_sza(
    day_of_year: Union[Raster, float],
    hour_of_day: Union[Raster, float],
    geometry: RasterGeometry,
) -> Raster:
    """
    Calculate solar zenith angle (SZA) using solar geometry equations.
    """
    day_angle_rad = sun_angles.day_angle_rad_from_DOY(day_of_year)
    solar_dec_deg = sun_angles.solar_dec_deg_from_day_angle_rad(day_angle_rad)
    sza = sun_angles.SZA_deg_from_lat_dec_hour(geometry.lat, solar_dec_deg, hour_of_day)
    return Raster(sza, geometry=geometry)


class BRDFParameters:
    """
    Container for kernel-driven BRDF model parameters and their uncertainties.
    """
    def __init__(
            self,
            WSA: Raster,
            BSA: Raster,
            NBAR: Raster,
            WSA_SE: Raster,
            BSA_SE: Raster,
            NBAR_SE: Raster,
            BRDF_SE: Raster,
            BRDF_R2: Raster,
            count: Raster,
            filter_invalid=True):
        if filter_invalid:
            WSA = rasters.where((WSA < 0) | (WSA > 1), np.nan, WSA)
            BSA = rasters.where((BSA < 0) | (BSA > 1), np.nan, BSA)
            NBAR = rasters.where((NBAR < 0) | (NBAR > 1), np.nan, NBAR)

        self.WSA = WSA
        self.BSA = BSA
        self.NBAR = NBAR
        self.WSA_SE = WSA_SE
        self.BSA_SE = BSA_SE
        self.NBAR_SE = NBAR_SE
        self.BRDF_SE = BRDF_SE
        self.BRDF_R2 = BRDF_R2
        self.count = count


def _is_valid_staged_raster(filename: str, expected_shape: tuple[int, ...] = None) -> bool:
    if not exists(filename):
        return False
    try:
        raster = Raster.open(filename)
        if expected_shape is not None and raster.shape != expected_shape:
            return False
        return True
    except Exception as exc:
        logger.warning(f"removing corrupted staged raster {filename}: {exc}")
        try:
            os.remove(filename)
        except OSError:
            pass
        return False


def _read_brdf_stack(directory: str, dates: Sequence[date], variable: str, shape: tuple[int, ...]) -> np.ndarray:
    """
    Read a time series of raster files into a 2D array (pixels × time).
    """
    expected_pixels = int(np.prod(shape))
    stack = np.empty((expected_pixels, len(dates)), dtype=np.float64)
    for column, processing_date in enumerate(dates):
        filename = join(directory, f"{processing_date:%Y-%m-%d}_{variable}.tif")
        if not exists(filename):
            raise FileNotFoundError(f"missing staged {variable} raster for {processing_date}: {filename}")
        try:
            values = np.asarray(Raster.open(filename), dtype=np.float64)
        except Exception as exc:
            logger.warning(f"removing corrupted staged {variable} raster for {processing_date}: {filename} ({exc})")
            try:
                os.remove(filename)
            except OSError:
                pass
            raise FileNotFoundError(f"corrupted staged {variable} raster removed for {processing_date}: {filename}") from exc
        if values.shape != shape:
            raise ValueError(
                f"staged {variable} raster for {processing_date} has shape {values.shape}; expected {shape}"
            )
        stack[:, column] = values.reshape(expected_pixels)

    return stack


class VCD43NRTGranule:
    """
    Container for a single VCD43NRT output granule (VIIRS tile on one date).
    """
    def __init__(self, directory: str):
        self._directory = abspath(directory)

    def __repr__(self):
        return f"VCD43NRTGranule({self.directory})"

    @property
    def directory(self):
        return self._directory

    @property
    def granule_ID(self) -> str:
        return splitext(basename(self.directory))[0]

    @property
    def tile(self):
        return self.granule_ID.split("_")[2]

    @property
    def hv(self):
        return parsehv(self.tile)

    @property
    def h(self):
        return self.hv[0]

    @property
    def v(self):
        return self.hv[1]

    @property
    def date_UTC(self):
        return datetime.strptime(self.granule_ID.split("_")[1][1:], "%Y%j")

    @property
    def variables(self) -> List[str]:
        return [
            splitext(basename(filename))[0].split("_")[-1]
            for filename
            in glob(join(self.directory, "*.tif"))
        ]

    def variable_filename(self, variable_name: str) -> str:
        return join(self.directory, f"{self.granule_ID}_{variable_name}.tif")

    def variable(self, variable_name: str, geometry: RasterGeometry = None, cmap: Colormap = None) -> Raster:
        return Raster.open(self.variable_filename(variable_name), geometry=geometry, cmap=cmap)

    def get_NDVI(self, geometry: RasterGeometry = None, cmap: Colormap = NDVI_COLORMAP) -> Raster:
        return self.variable("NDVI", geometry=geometry, cmap=cmap)

    NDVI = property(get_NDVI)

    def get_albedo(self, geometry: RasterGeometry = None, cmap: Colormap = ALBEDO_COLORMAP) -> Raster:
        return self.variable("albedo", geometry=geometry, cmap=cmap)

    albedo = property(get_albedo)

    def BSA(self, band: int, geometry: RasterGeometry = None) -> Raster:
        return self.variable(f"BSA_M{band}", geometry=geometry)

    def WSA(self, band: int, geometry: RasterGeometry = None) -> Raster:
        return self.variable(f"WSA_M{band}", geometry=geometry)

    def NBAR(self, band: int, geometry: RasterGeometry = None) -> Raster:
        return self.variable(f"NBAR_I{band}", geometry=geometry)

    def add_layer(self, variable_name: str, image: Raster) -> str:
        if not isinstance(image, Raster):
            raise TypeError(f"VCD43NRT layer '{variable_name}' must be a rasters.Raster, got {type(image).__name__}")

        filename = self.variable_filename(variable_name)
        logger.info(f"adding VCD43NRT layer at {cl.place(self.tile)} on {cl.time(self.date_UTC)}: {cl.file(filename)}")
        _atomic_write_geotiff(image, filename, use_cog=True)

        return filename

    @property
    def complete(self) -> bool:
        required_variables = [
            "NDVI",
            "NBAR_I1",
            "NBAR_I2",
            "albedo"
        ]

        for band in [1, 2, 3, 4, 5, 7, 8, 10, 11]:
            required_variables.append(f"BSA_M{band}")
            required_variables.append(f"WSA_M{band}")

        for variable in required_variables:
            filename = self.variable_filename(variable)

            if not exists(filename):
                return False

        return True


class VCD43NRT(VIIRSDownloaderAlbedo, VIIRSDownloaderNDVI):
    """
    VCD43NRT BRDF/Albedo algorithm processor for VIIRS data.
    """
    DEFAULT_VNP09GA_DIRECTORY = "VNP09GA_products"
    DEFAULT_VCD43NRT_DIRECTORY = "VCD43NRT_products"
    DEFAULT_VNP43NRT_DIRECTORY = DEFAULT_VCD43NRT_DIRECTORY

    def __init__(
            self,
            working_directory: str = None,
            download_directory: str = None,
            VNP09GA_directory: str = None,
            VCD43NRT_directory: str = None,
            mosaic_directory: str = None,
            VCD43NRT_staging_directory: str = None,
            GEOS5FP_connection: GEOS5FP = None,
            GEOS5FP_download: str = None,
            mission: str = "SNPP",
            mission_priority: Optional[Sequence[str]] = None,
            fallback_mode: bool = False,
            client_id: str = DEFAULT_CLIENT_ID,
            download_threads: int = VIIRS.DEFAULT_DOWNLOAD_THREADS,
            lock_timeout: float = VIIRS.DEFAULT_LOCK_TIMEOUT,
            VNP43NRT_directory: str = None,
            VNP43NRT_staging_directory: str = None):
        if VCD43NRT_directory is not None and VNP43NRT_directory is not None:
            raise ValueError("specify only one of VCD43NRT_directory and VNP43NRT_directory")
        if VCD43NRT_staging_directory is not None and VNP43NRT_staging_directory is not None:
            raise ValueError(
                "specify only one of VCD43NRT_staging_directory and VNP43NRT_staging_directory"
            )
        if VNP43NRT_directory is not None:
            warnings.warn(
                "VNP43NRT_directory is deprecated; use VCD43NRT_directory.",
                DeprecationWarning,
                stacklevel=2,
            )
        if VNP43NRT_staging_directory is not None:
            warnings.warn(
                "VCD43NRT_staging_directory is deprecated; use VCD43NRT_staging_directory.",
                DeprecationWarning,
                stacklevel=2,
            )
        if working_directory is None:
            working_directory = VNP09GA.DEFAULT_WORKING_DIRECTORY

        working_directory = abspath(expanduser(working_directory))

        if VCD43NRT_staging_directory is None:
            VCD43NRT_staging_directory = VNP43NRT_staging_directory
        if VCD43NRT_staging_directory is None:
            VCD43NRT_staging_directory = join(working_directory, "VCD43NRT_staging")

        normalized_mission = normalize_mission(mission)
        normalized_priority = normalize_mission_priority(
            mission_priority=mission_priority,
            mission=normalized_mission,
            fallback_mode=bool(fallback_mode),
        )
        primary_mission = normalized_priority[0] if fallback_mode else normalized_mission
        client_map = {
            "SNPP": VNP09GA,
            "JPSS1": VJ109GA,
            "JPSS2": VJ209GA,
        }
        product_class = client_map[primary_mission]

        if VNP09GA_directory is None:
            default_products_dir = getattr(
                product_class,
                "DEFAULT_PRODUCTS_DIRECTORY",
                self.DEFAULT_VNP09GA_DIRECTORY,
            )
            VNP09GA_directory = join(working_directory, default_products_dir)

        VNP09GA_directory = abspath(expanduser(VNP09GA_directory))

        if VCD43NRT_directory is None:
            VCD43NRT_directory = VNP43NRT_directory
        if VCD43NRT_directory is None:
            VCD43NRT_directory = join(working_directory, self.DEFAULT_VCD43NRT_DIRECTORY)

        VCD43NRT_directory = abspath(expanduser(VCD43NRT_directory))
        VCD43NRT_staging_directory = abspath(expanduser(VCD43NRT_staging_directory))

        self.client_id = client_id
        self.vnp09ga = product_class(
            working_directory=working_directory,
            download_directory=download_directory,
            products_directory=VNP09GA_directory,
            mosaic_directory=mosaic_directory,
            mission=mission,
            mission_priority=mission_priority,
            fallback_mode=fallback_mode,
            client_id=self.client_id,
            download_threads=download_threads,
            lock_timeout=lock_timeout,
        )

        if GEOS5FP_connection is None:
            geos5fp_kwargs = {"download_directory": GEOS5FP_download}
            if "client_id" in inspect.signature(GEOS5FP).parameters:
                geos5fp_kwargs["client_id"] = self.client_id
            try:
                GEOS5FP_connection = GEOS5FP(**geos5fp_kwargs)
            except TypeError:
                GEOS5FP_connection = GEOS5FP(download_directory=GEOS5FP_download)
        else:
            GEOS5FP_connection = _init_geos5fp(GEOS5FP_connection, self.client_id)

        self.VNP09GA_directory = VNP09GA_directory
        self.VCD43NRT_directory = VCD43NRT_directory
        self.VNP43NRT_directory = self.VCD43NRT_directory
        self.GEOS5FP = GEOS5FP_connection
        self.VCD43NRT_staging_directory = VCD43NRT_staging_directory
        self.VNP43NRT_staging_directory = self.VCD43NRT_staging_directory
        self.mission = self.vnp09ga.mission
        self.mission_priority = self.vnp09ga.mission_priority
        self.fallback_mode = self.vnp09ga.fallback_mode

    def __repr__(self):
        display_dict = {
            "download_directory": self.vnp09ga.download_directory,
            "VNP09GA_directory": self.VNP09GA_directory,
            "VCD43NRT_directory": self.VCD43NRT_directory,
            "mosaic_directory": self.vnp09ga.mosaic_directory
        }

        display_string = json.dumps(display_dict, indent=2)

        return display_string

    def VNP09GA(
            self,
            date_UTC: Union[date, str],
            tile: str) -> VNP09GAGranule:
        return self.vnp09ga.granule(
            date_UTC=date_UTC,
            tile=tile,
        )

    def prefetch_VNP09GA(
            self,
            start_date: Union[date, str],
            end_date: Union[date, str],
            geometry: Point or Polygon or RasterGeometry = None):
        self.vnp09ga.prefetch_VNP09GA(
            start_date,
            end_date,
            geometry,
        )

    def generate_staging_directory(self, tile: str, variable: str) -> str:
        return join(self.VCD43NRT_staging_directory, tile, variable)

    def generate_staging_filename(self, tile: str, processing_date, variable: str) -> str:
        return join(self.generate_staging_directory(tile, variable), f"{processing_date:%Y-%m-%d}_{variable}.tif")

    def BRDF_parameters(
            self,
            date_UTC: Union[date, str],
            tile: str,
            band: str):
        if isinstance(date_UTC, str):
            date_UTC = parser.parse(date_UTC).date()

        logger.info(f"processing BRDF for band {band} at tile {tile} on date {cl.time(date_UTC)}")

        end_date = date_UTC
        start_date = date_UTC - timedelta(days=16)

        band_type = band[0]

        h = int(tile[1:3])
        v = int(tile[4:6])

        if band_type == "I":
            tile_width_cells = 2400
        elif band_type == "M":
            tile_width_cells = 1200
        else:
            raise ValueError(f"invalid band: {band}")

        grid = generate_modland_grid(h, v, tile_width_cells)
        shape = grid.shape
        window_dates = [start_date + timedelta(days=i) for i in range((end_date - start_date).days + 1)]

        # Batch the 17-day CMR search and register granules before staging/downloading.
        search_with_fallback = getattr(self.vnp09ga, "_search_with_fallback", None)
        add_granules = getattr(self.vnp09ga, "add_granules", None)
        if callable(search_with_fallback):
            window_granules = search_with_fallback(
                start_date=start_date,
                end_date=end_date,
                tile=tile,
            )
            if callable(add_granules):
                add_granules(window_granules)

        granules_table = getattr(self.vnp09ga, "_granules", None)
        granule_by_date = {}
        if granules_table is not None and hasattr(granules_table, "iterrows"):
            for _, row in granules_table.iterrows():
                if row.get("tile") == tile and row.get("date_UTC") in window_dates:
                    granule_by_date[row["date_UTC"]] = row["granule"]

        # Download missing/invalid staged dates in one consolidated batch.
        missing_dates = []
        granules_to_download = []
        seen_granule_ids = set()
        for processing_date in window_dates:
            staged_files = [
                self.generate_staging_filename(tile, processing_date, band),
                self.generate_staging_filename(tile, processing_date, f"{band_type}_solar_zenith"),
                self.generate_staging_filename(tile, processing_date, f"{band_type}_sensor_zenith"),
                self.generate_staging_filename(tile, processing_date, f"{band_type}_relative_azimuth"),
            ]
            if all(_is_valid_staged_raster(path, expected_shape=shape) for path in staged_files):
                continue

            missing_dates.append(processing_date)
            record = granule_by_date.get(processing_date)
            if record is not None:
                marker = id(record)
                if marker not in seen_granule_ids:
                    seen_granule_ids.add(marker)
                    granules_to_download.append(record)

        downloaded_paths = {}
        download_granules = getattr(self.vnp09ga, "download_granules", None)
        if granules_to_download and callable(download_granules):
            for path in download_granules(granules_to_download):
                filename = basename(str(path))
                parts = filename.split(".")
                if len(parts) > 1 and parts[1].startswith("A") and len(parts[1]) == 8:
                    try:
                        doy_date = datetime.strptime(parts[1][1:], "%Y%j").date()
                        downloaded_paths[doy_date] = str(path)
                    except ValueError:
                        pass

        granule_class = getattr(self.vnp09ga, "GRANULE_CLASS", None)
        products_directory = getattr(self.vnp09ga, "products_directory", None)
        geometry = grid
        observation_dates = []

        for processing_date in window_dates:
            logger.info(f"retrieving {self.vnp09ga.PRODUCT_SHORT_NAME} for VCD43NRT at {cl.place(tile)} on {cl.time(date_UTC)}")

            reflectance_filename = self.generate_staging_filename(tile, processing_date, band)
            solar_zenith_filename = self.generate_staging_filename(tile, processing_date, f"{band_type}_solar_zenith")
            sensor_zenith_filename = self.generate_staging_filename(tile, processing_date, f"{band_type}_sensor_zenith")
            relative_azimuth_filename = self.generate_staging_filename(tile, processing_date, f"{band_type}_relative_azimuth")

            needs_reflectance = not _is_valid_staged_raster(reflectance_filename, expected_shape=shape)
            needs_solar_zenith = not _is_valid_staged_raster(solar_zenith_filename, expected_shape=shape)
            needs_sensor_zenith = not _is_valid_staged_raster(sensor_zenith_filename, expected_shape=shape)
            needs_relative_azimuth = not _is_valid_staged_raster(relative_azimuth_filename, expected_shape=shape)

            if not (needs_reflectance or needs_solar_zenith or needs_sensor_zenith or needs_relative_azimuth):
                observation_dates.append(processing_date)
                continue

            try:
                if processing_date in downloaded_paths and callable(granule_class):
                    granule = granule_class(
                        filename=downloaded_paths[processing_date],
                        products_directory=products_directory,
                    )
                else:
                    granule = self.VNP09GA(processing_date, tile)

                if processing_date == date_UTC:
                    geometry = granule.geometry(band)

                if needs_reflectance:
                    logger.info(f"generating {band} reflectance on {processing_date}")
                    reflectance_raster = granule.band(band)
                    logger.info(f"writing {band} reflectance on {processing_date}: {reflectance_filename}")
                    _atomic_write_geotiff(reflectance_raster, reflectance_filename)
                else:
                    logger.info(f"previously generated {band} reflectance on {processing_date}: {reflectance_filename}")

                if needs_solar_zenith:
                    logger.info(f"generating solar zenith on {processing_date}")
                    solar_zenith_raster = granule.solar_zenith(band)
                    logger.info(f"writing solar zenith on {processing_date}: {solar_zenith_filename}")
                    _atomic_write_geotiff(solar_zenith_raster, solar_zenith_filename)
                else:
                    logger.info(f"previously generated solar zenith on {processing_date}: {solar_zenith_filename}")

                if needs_sensor_zenith:
                    logger.info(f"generating sensor zenith on {processing_date}")
                    sensor_zenith_raster = granule.sensor_zenith(band)
                    logger.info(f"writing sensor zenith on {processing_date}: {sensor_zenith_filename}")
                    _atomic_write_geotiff(sensor_zenith_raster, sensor_zenith_filename)
                else:
                    logger.info(f"previously generated sensor zenith on {processing_date}: {sensor_zenith_filename}")

                if needs_relative_azimuth:
                    logger.info(f"generating relative azimuth on {processing_date}")
                    solar_azimuth = granule.solar_azimuth(band)
                    sensor_azimuth = granule.sensor_azimuth(band)
                    az_geometry = (
                        getattr(sensor_azimuth, "geometry", None)
                        or getattr(solar_azimuth, "geometry", None)
                        or geometry
                    )
                    relative_azimuth_raster = Raster(np.abs(solar_azimuth - sensor_azimuth), geometry=az_geometry)
                    logger.info(f"writing relative azimuth on {processing_date}: {relative_azimuth_filename}")
                    _atomic_write_geotiff(relative_azimuth_raster, relative_azimuth_filename)
                else:
                    logger.info(f"previously generated relative azimuth on {processing_date}: {relative_azimuth_filename}")

            except VIIRSUnavailableError as e:
                if (datetime.now(timezone.utc).date() - processing_date).days > 4:
                    logger.warning(e)
                    continue
                else:
                    raise e

            observation_dates.append(processing_date)

        # Calculate solar noon zenith angle for BRDF nadir normalization
        SZA_filename = self.generate_staging_filename(tile, date_UTC, f"{band_type}_solar_zenith_noon")

        if _is_valid_staged_raster(SZA_filename, expected_shape=shape):
            logger.info(f"solar zenith noon file already exists: {SZA_filename}")
        else:
            doy = date_UTC.timetuple().tm_yday
            SZA = _calculate_sza(doy, 12, grid)
            logger.info(f"writing solar zenith noon: {SZA_filename}")
            _atomic_write_geotiff(SZA, SZA_filename)

        logger.info(f"started processing VCD43NRT BRDF parameters at {cl.place(tile)} on {cl.time(date_UTC)}")
        timer = TicToc()
        timer.tic()
        if not observation_dates:
            raise BRDFRetrievalFailed(f"no reflectance/angle observations available for {tile} on {date_UTC}")

        reflectance_directory = self.generate_staging_directory(tile, band)
        solar_zenith_directory = self.generate_staging_directory(tile, f"{band_type}_solar_zenith")
        sensor_zenith_directory = self.generate_staging_directory(tile, f"{band_type}_sensor_zenith")
        relative_azimuth_directory = self.generate_staging_directory(tile, f"{band_type}_relative_azimuth")

        Y = _read_brdf_stack(reflectance_directory, observation_dates, band, shape)
        sz = _read_brdf_stack(solar_zenith_directory, observation_dates, f"{band_type}_solar_zenith", shape)
        vz = _read_brdf_stack(sensor_zenith_directory, observation_dates, f"{band_type}_sensor_zenith", shape)
        rz = _read_brdf_stack(relative_azimuth_directory, observation_dates, f"{band_type}_relative_azimuth", shape)
        solar_noon_raster = Raster.open(SZA_filename)
        if solar_noon_raster.shape != shape:
            raise ValueError(
                f"solar-noon raster has shape {solar_noon_raster.shape}; expected {shape}"
            )
        solar_noon = np.ascontiguousarray(
            np.asarray(solar_noon_raster, dtype=np.float64).reshape(-1)
        )

        try:
            results = nrt_brdf_all(
                Y,
                sz,
                vz,
                rz,
                solar_noon,
                weighted=DEFAULT_WEIGHTED,
                scale=DEFAULT_SCALE,
            )
        except ValueError as exc:
            if "singular BRDF fit" in str(exc):
                raise BRDFRetrievalFailed(
                    f"BRDF kernel inversion failed for {tile} band {band} on {date_UTC}: {exc}"
                ) from exc
            raise

        output_layers = [
            "WSA", "BSA", "NBAR", "WSA_SE", "BSA_SE", "NBAR_SE", "BRDF_SE", "BRDF_R2", "count"
        ]
        rasters_by_name = {
            name: Raster(np.asarray(results[:, index].reshape(shape), dtype=np.float32), geometry=geometry)
            for index, name in enumerate(output_layers)
        }
        WSA = rasters_by_name["WSA"]
        BSA = rasters_by_name["BSA"]
        NBAR = rasters_by_name["NBAR"]
        WSA_SE = rasters_by_name["WSA_SE"]
        BSA_SE = rasters_by_name["BSA_SE"]
        NBAR_SE = rasters_by_name["NBAR_SE"]
        BRDF_SE = rasters_by_name["BRDF_SE"]
        BRDF_R2 = rasters_by_name["BRDF_R2"]
        count = rasters_by_name["count"]

        logger.info(
            f"finished processing VCD43NRT BRDF parameters at {cl.place(tile)} on {cl.time(date_UTC)} "
            f"({cl.time(f'{timer.tocvalue():0.2f}')})")

        BRDF_parameters = BRDFParameters(
            WSA=WSA,
            BSA=BSA,
            NBAR=NBAR,
            NBAR_SE=NBAR_SE,
            WSA_SE=WSA_SE,
            BSA_SE=BSA_SE,
            BRDF_SE=BRDF_SE,
            BRDF_R2=BRDF_R2,
            count=count
        )

        return BRDF_parameters

    def granule_ID(
            self,
            date_UTC: Union[date, str],
            tile: str) -> str:
        if isinstance(date_UTC, str):
            date_UTC = parser.parse(date_UTC).date()

        granule_ID = f"VCD43NRT_A{date_UTC:%Y%j}_{tile}"

        if self.fallback_mode:
            granule_ID = f"{granule_ID}_JPSS"
        elif self.mission != "SNPP":
            granule_ID = f"{granule_ID}_{self.mission}"

        return granule_ID

    def granule_directory(
            self,
            date_UTC: Union[date, str],
            tile: str) -> str:
        return join(self.VCD43NRT_directory, self.granule_ID(date_UTC, tile))

    def AOT(self, time_UTC: datetime, geometry: RasterGeometry = None, resampling: str = None) -> Raster:
        try:
            return self.GEOS5FP.AOT(time_UTC=time_UTC, geometry=geometry, resampling=resampling)
        except FailedGEOS5FPDownload as e:
            raise AuxiliaryDownloadFailed("unable to retrieve AOT from GEOS5-FP for VCD43NRT") from e

    def VCD43NRT(
            self,
            date_UTC: Union[date, str],
            tile: str,
            diagnostics: bool = False) -> VCD43NRTGranule:
        if isinstance(date_UTC, str):
            date_UTC = parser.parse(date_UTC).date()

        logger.info(f"started processing VCD43NRT at {cl.place(tile)} on {cl.time(date_UTC)}")
        timer = TicToc()
        timer.tic()

        directory = self.granule_directory(
            date_UTC=date_UTC,
            tile=tile
        )

        granule = VCD43NRTGranule(directory)

        if granule.complete:
            logger.info(f"using existing complete VCD43NRT granule: {directory}")
            return granule

        os.makedirs(dirname(directory), exist_ok=True)
        temp_parent = join(dirname(directory), f".{basename(directory)}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        temp_directory = join(temp_parent, basename(directory))
        os.makedirs(temp_directory, exist_ok=True)
        staging_granule = VCD43NRTGranule(temp_directory)

        try:
            # Process I-bands at high resolution (375m)
            for i in (1, 2):
                BRDF_parameters = self.BRDF_parameters(
                    date_UTC=date_UTC,
                    tile=tile,
                    band=f"I{i}"
                )

                staging_granule.add_layer(f"NBAR_I{i}", BRDF_parameters.NBAR)

                if diagnostics:
                    staging_granule.add_layer(f"NBARSE_I{i}", BRDF_parameters.NBAR_SE)
                    staging_granule.add_layer(f"WSA_I{i}", BRDF_parameters.WSA)
                    staging_granule.add_layer(f"WSASE_I{i}", BRDF_parameters.WSA_SE)
                    staging_granule.add_layer(f"BSA_I{i}", BRDF_parameters.BSA)
                    staging_granule.add_layer(f"BSASE_I{i}", BRDF_parameters.BSA_SE)
                    staging_granule.add_layer(f"BRDFSE_I{i}", BRDF_parameters.BRDF_SE)
                    staging_granule.add_layer(f"count_I{i}", BRDF_parameters.count)

            # Compute NDVI from nadir reflectances
            NIR = staging_granule.variable("NBAR_I2")
            red = staging_granule.variable("NBAR_I1")
            denominator = NIR + red
            raw_ndvi = np.where(denominator == 0, np.nan, (NIR - red) / denominator)
            NDVI = Raster(rasters.clip(raw_ndvi, -1, 1), geometry=NIR.geometry)
            staging_granule.add_layer("NDVI", NDVI)

            # Retrieve aerosol optical thickness at acquisition time (10:30 UTC)
            time_UTC = datetime(date_UTC.year, date_UTC.month, date_UTC.day, 10, 30)
            geometry = generate_modland_grid(*parsehv(tile), 1200)
            AOT = self.AOT(time_UTC=time_UTC, geometry=geometry, resampling="cubic")

            if diagnostics:
                staging_granule.add_layer("AOT", AOT)

            # Calculate solar zenith angle at acquisition time
            doy = date_UTC.timetuple().tm_yday
            SZA = _calculate_sza(doy, 10.5, geometry)

            if diagnostics:
                staging_granule.add_layer("SZA", SZA)

            b = {}

            # Process M-bands at standard resolution (750m)
            for m in (1, 2, 3, 4, 5, 7, 8, 10, 11):
                BRDF_parameters = self.BRDF_parameters(
                    date_UTC=date_UTC,
                    tile=tile,
                    band=f"M{m}"
                )
                WSA = BRDF_parameters.WSA
                staging_granule.add_layer(f"WSA_M{m}", WSA)
                BSA = BRDF_parameters.BSA
                staging_granule.add_layer(f"BSA_M{m}", BSA)

                band_albedo = bidirectional_reflectance(
                    white_sky_albedo=WSA,
                    black_sky_albedo=BSA,
                    SZA=SZA,
                    AOT=AOT
                )

                b[m] = rasters.clip(band_albedo, 0, 1)

                if diagnostics:
                    staging_granule.add_layer(f"WSASE_M{m}", BRDF_parameters.WSA_SE)
                    staging_granule.add_layer(f"BSASE_M{m}", BRDF_parameters.BSA_SE)
                    staging_granule.add_layer(f"BRDFSE_M{m}", BRDF_parameters.BRDF_SE)
                    staging_granule.add_layer(f"NBAR_M{m}", BRDF_parameters.NBAR)
                    staging_granule.add_layer(f"NBARSE_M{m}", BRDF_parameters.NBAR_SE)
                    staging_granule.add_layer(f"count_M{m}", BRDF_parameters.count)

            # Compute broadband shortwave albedo (0.3-3.0 μm)
            albedo = (
                0.2418 * b[1]
                - 0.201 * b[2]
                + 0.2093 * b[3]
                + 0.1146 * b[4]
                + 0.1348 * b[5]
                + 0.2251 * b[7]
                + 0.1123 * b[8]
                + 0.0860 * b[10]
                + 0.0803 * b[11]
                - 0.0131
            )

            albedo = Raster(rasters.clip(albedo, 0, 1), geometry=b[1].geometry)
            staging_granule.add_layer("albedo", albedo)

            if not staging_granule.complete:
                raise BRDFRetrievalFailed(f"staged VCD43NRT granule is incomplete: {temp_directory}")

            lock_path = f"{directory}.lock"
            with SoftFileLock(lock_path, timeout=60):
                if granule.complete:
                    logger.info(f"peer worker completed VCD43NRT granule concurrently: {directory}")
                    return granule

                if exists(directory):
                    logger.warning(f"removing incomplete VCD43NRT granule output directory before promotion: {directory}")
                    shutil.rmtree(directory, ignore_errors=True)

                os.replace(temp_directory, directory)
        finally:
            shutil.rmtree(temp_parent, ignore_errors=True)

        logger.info(
            f"finished processing VCD43NRT at {cl.place(tile)} on {cl.time(date_UTC)} "
            f"({cl.time(f'{timer.tocvalue():0.2f}')})")

        return granule

    def VNP43NRT(
            self,
            date_UTC: Union[date, str],
            tile: str,
            diagnostics: bool = False) -> VCD43NRTGranule:
        warnings.warn(
            "VNP43NRT is deprecated; use VCD43NRT instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.VCD43NRT(date_UTC=date_UTC, tile=tile, diagnostics=diagnostics)

    def granule(
            self,
            date_UTC: Union[date, str],
            tile: str) -> VCD43NRTGranule:
        return self.VCD43NRT(
            date_UTC=date_UTC,
            tile=tile
        )

    def albedo(
            self,
            date_UTC: date or str,
            geometry: RasterGeometry,
            filename: str = None,
            save_preview: bool = True) -> Raster:
        if isinstance(date_UTC, str):
            date_UTC = parser.parse(date_UTC).date()

        if filename is not None and exists(filename):
            cached = open_validated_raster(
                Path(filename),
                open_fn=lambda p: Raster.open(str(p), cmap=ALBEDO_COLORMAP),
            )
            if cached is not None:
                return cached

        tiles = sorted(find_modland_tiles(geometry.boundary_latlon.geometry))

        if len(tiles) == 0:
            raise ValueError("no VIIRS tiles found covering target geometry")

        albedo = None

        for tile in tiles:
            granule = self.granule(date_UTC=date_UTC, tile=tile)
            granule_albedo = granule.albedo
            source_cell_size = granule_albedo.geometry.cell_size
            dest_cell_size = geometry.cell_size
            logger.info(f"projecting VIIRS albedo from {cl.val(f'{source_cell_size} m')} to {cl.val(f'{dest_cell_size} m')}")
            projected_albedo = granule_albedo.to_geometry(geometry)

            if albedo is None:
                albedo = projected_albedo
            else:
                albedo = rasters.where(np.isnan(albedo), projected_albedo, albedo)

        if albedo is None or np.all(np.isnan(albedo)):
            raise BRDFRetrievalFailed(f"VIIRS albedo mosaic contains no valid observations on {date_UTC}")

        albedo.cmap = ALBEDO_COLORMAP

        if filename is not None:
            logger.info(f"writing albedo mosaic: {cl.file(filename)}")
            _atomic_write_geotiff(albedo, filename)

            if save_preview:
                albedo.percentilecut.to_geojpeg(filename.replace(".tif", ".jpeg"))

        return albedo

    def NDVI(
            self,
            date_UTC: Union[date, str],
            geometry: RasterGeometry,
            filename: str = None,
            resampling: str = None) -> Raster:
        if isinstance(date_UTC, str):
            date_UTC = parser.parse(date_UTC).date()

        if filename is not None and exists(filename):
            cached = open_validated_raster(
                Path(filename),
                open_fn=lambda p: Raster.open(str(p), cmap=NDVI_COLORMAP),
            )
            if cached is not None:
                return cached

        if resampling is None:
            resampling = self.vnp09ga.resampling

        tiles = sorted(find_modland_tiles(geometry.boundary_latlon.geometry))

        if len(tiles) == 0:
            raise ValueError("no VIIRS tiles found covering target geometry")

        NDVI = None

        for tile in tiles:
            granule = self.granule(date_UTC=date_UTC, tile=tile)
            granule_NDVI = granule.NDVI
            projected_NDVI = granule_NDVI.to_geometry(geometry, resampling=resampling)

            if NDVI is None:
                NDVI = projected_NDVI
            else:
                NDVI = rasters.where(np.isnan(NDVI), projected_NDVI, NDVI)

        if NDVI is None or np.all(np.isnan(NDVI)):
            raise BRDFRetrievalFailed(f"VIIRS NDVI mosaic contains no valid observations on {date_UTC}")

        NDVI.cmap = NDVI_COLORMAP

        if filename is not None:
            logger.info(f"writing NDVI mosaic: {cl.file(filename)}")
            _atomic_write_geotiff(NDVI, filename)

        return NDVI


VNP43NRTGranule = VCD43NRTGranule


class VNP43NRT(VCD43NRT):
    def __init__(self, *args, **kwargs):
        warnings.warn(
            "VNP43NRT is deprecated; use VCD43NRT instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(*args, **kwargs)


def main(argv=sys.argv):
    cl.configure()

    parser = argparse.ArgumentParser(description="run the VCD43NRT BRDF/NDVI/albedo algorithm")

    parser.add_argument("--date", dest="date")
    parser.add_argument("--start", dest="start")
    parser.add_argument("--end", dest="end")
    parser.add_argument("--tile", dest="tile")
    parser.add_argument("--working-directory", dest="working_directory")
    parser.add_argument("--diagnostics", action="store_true")
    parser.add_argument(
        "--mission",
        dest="mission",
        default="SNPP",
        help="VIIRS mission key (SNPP, JPSS1, JPSS2)"
    )
    parser.add_argument(
        "--mission-priority",
        dest="mission_priority",
        default=None,
        help="Comma-separated fallback priority, e.g. SNPP,JPSS1,JPSS2"
    )
    parser.add_argument(
        "--fallback-mode",
        action="store_true",
        help="Try missions in priority order until matching data is found"
    )

    args = parser.parse_args(args=argv[1:])

    today = date.today().isoformat()
    if args.start is not None:
        start = args.start
    elif args.date is not None:
        start = args.date
    else:
        start = today

    end = args.end

    if end is None:
        end = args.date if args.start is None and args.date is not None else today

    if args.tile is None:
        raise ValueError("no tile given")
    else:
        tile = args.tile

    working_directory = args.working_directory
    diagnostics = args.diagnostics
    mission = args.mission
    mission_priority = args.mission_priority
    fallback_mode = args.fallback_mode

    date_message = f"on {cl.time(start)}" if start == end else f"from {cl.time(start)} to {cl.time(end)}"
    message = f"running VCD43NRT BRDF/NDVI/albedo at {cl.place(tile)} {date_message}"
    logger.info(message)

    vcd43nrt = VCD43NRT(
        working_directory=working_directory,
        mission=mission,
        mission_priority=mission_priority,
        fallback_mode=fallback_mode,
    )

    start = dateutil.parser.parse(start).date()
    end = dateutil.parser.parse(end).date()

    for date_UTC in [start + timedelta(days=i) for i in range((end - start).days + 1)]:
        granule = vcd43nrt.VCD43NRT(
            date_UTC=date_UTC,
            tile=tile,
            diagnostics=diagnostics
        )


if __name__ == "__main__":
    sys.exit(main(argv=sys.argv))