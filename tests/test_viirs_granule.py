import h5py
import numpy as np
import pytest

from VCD43NRT.VIIRS_granule import VIIRSGranule


def test_dataset_missing_fill_value_casing_raises_key_error(tmp_path, monkeypatch):
    h5_path = tmp_path / "VNP09GA.A2026283.h08v05.002.2026284000000.h5"
    ds_name = "HDFEOS/GRIDS/VIIRS_Grid_1km_2D/Data Fields/SurfReflect_M1_1"
    with h5py.File(h5_path, "w") as handle:
        handle.create_dataset(ds_name, data=np.ones((4, 4), dtype=np.int16))

    monkeypatch.setattr(
        "VCD43NRT.VIIRS_granule.generate_modland_grid",
        lambda h, v, cells: type("G", (), {"shape": (4, 4), "cell_size": 500.0})(),
    )
    granule = VIIRSGranule(filename=str(h5_path), working_directory=str(tmp_path))
    with pytest.raises(KeyError, match="_FillValue"):
        granule.dataset(str(h5_path), ds_name, scale_factor=0.0001, apply_cloud_mask=False)
