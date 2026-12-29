import logging
import os
import uuid
import warnings
from datetime import datetime
from os import remove
from os.path import abspath, dirname, exists, expanduser, join
from pathlib import Path

import h5py
import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from skimage.transform import resize

import colored_logging as cl
import rasters
from modland import generate_modland_grid, parsehv
from rasters import Raster, RasterGeometry, RasterGrid

from ._v1_7_0_hardening import open_validated_raster
from .constants import WORKING_DIRECTORY

logger = logging.getLogger(__name__)

NDVI_COLORMAP = LinearSegmentedColormap.from_list(
    name="NDVI",
    colors=["#0000ff", "#000000", "#745d1a", "#e1dea2", "#45ff01", "#325e32"],
)
ALBEDO_COLORMAP = "gray"


def _atomic_write_geotiff(image: Raster, filename: str, use_cog: bool = False) -> None:
    os.makedirs(dirname(abspath(filename)), exist_ok=True)
    temp_filename = f"{filename}.{os.getpid()}.{uuid.uuid4().hex}.tmp.tif"
    try:
        if use_cog:
            image.to_COG(temp_filename)
        else:
            image.to_geotiff(temp_filename)
        os.replace(temp_filename, filename)
    finally:
        if exists(temp_filename):
            try:
                remove(temp_filename)
            except OSError:
                pass


class VIIRSGranule:
    PRODUCT_SHORT_NAME = "VIIRS"
    CLOUD_DATASET_NAME = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SurfReflect_QF1_1"

    SENSOR_ZENITH_DATASET = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SensorZenith_1"
    SENSOR_AZIMUTH_DATASET = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SensorAzimuth_1"
    SOLAR_ZENITH_DATASET = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SolarZenith_1"
    SOLAR_AZIMUTH_DATASET = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SolarAzimuth_1"

    M_BAND_TEMPLATE = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SurfReflect_M{band}_1"
    I_BAND_TEMPLATE = "HDFEOS/GRIDS/VIIRS_Grid_500m_2D/Data Fields/SurfReflect_I{band}_1"

    M_BAND_CELLS = 1200
    I_BAND_CELLS = 2400

    def __init__(self, filename: str, working_directory: str = None, products_directory: str = None):
        if working_directory is None:
            working_directory = WORKING_DIRECTORY
        working_directory = abspath(expanduser(working_directory))
        if products_directory is None:
            products_directory = join(working_directory, "VIIRS_products")
        products_directory = abspath(expanduser(products_directory))

        self._filename = abspath(filename)
        self._cloud_mask = None
        self.working_directory = working_directory
        self.products_directory = products_directory

    @property
    def filename(self):
        return self._filename

    @property
    def filename_base(self):
        return Path(self.filename).name

    @property
    def tile(self):
        return self.filename_base.split(".")[2]

    @property
    def hv(self):
        return parsehv(self.tile)

    @property
    def date_UTC(self):
        return datetime.strptime(self.filename_base.split(".")[1][1:], "%Y%j")

    def get_cloud_mask(self, target_shape: tuple = None) -> Raster:
        h, v = self.hv
        if self._cloud_mask is None:
            with h5py.File(self.filename, "r") as f:
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore")
                    qf1 = np.array(f[self.CLOUD_DATASET_NAME])
                cloud_mask = ((qf1 >> 2) & 3) > 0
                self._cloud_mask = cloud_mask
        else:
            cloud_mask = self._cloud_mask

        if target_shape is not None:
            cloud_mask = resize(cloud_mask, target_shape, order=0).astype(bool)
        geometry = generate_modland_grid(h, v, cloud_mask.shape[0])
        return Raster(cloud_mask, geometry=geometry)

    def dataset(
        self,
        filename: str,
        dataset_name: str,
        scale_factor: float,
        cloud_mask: Raster = None,
        apply_cloud_mask: bool = True,
        geometry: RasterGeometry = None,
        resampling: str = None,
    ) -> Raster:
        with h5py.File(filename, "r") as f:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore")
                dataset = f[dataset_name]
                dn = np.array(dataset)

            fill_value = dataset.attrs.get("_FillValue")
            if fill_value is None:
                fill_value = dataset.attrs.get("_Fillvalue")
            if fill_value is None:
                raise KeyError(
                    f"Missing _FillValue/_Fillvalue attribute in {dataset_name} ({self.filename})"
                )

            h, v = self.hv
            grid = generate_modland_grid(h, v, dn.shape[0])
            logger.info(f"opening VIIRS file: {cl.file(self.filename)}")
            dn = np.where(dn == fill_value, np.nan, dn)
            dn = Raster(dn, geometry=grid)

        data = dn * scale_factor
        if apply_cloud_mask:
            if cloud_mask is None:
                cloud_mask = self.get_cloud_mask(target_shape=dn.shape)
            data = rasters.where(cloud_mask, np.nan, data)
        if geometry is not None:
            data = data.to_geometry(geometry, resampling=resampling)
        return data
