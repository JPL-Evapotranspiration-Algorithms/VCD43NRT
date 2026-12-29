import importlib
import logging
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pandas as pd
import pytest

from VCD43NRT.BRDF import bidirectional_reflectance
from VCD43NRT.exceptions import DownloadFailed

proc_mod = importlib.import_module("VCD43NRT.VCD43NRT")
viirs_mod = importlib.import_module("VCD43NRT.VIIRS")


class FakeGranuleRecord:
    def __init__(self, filename: str):
        self._filename = filename

    def data_links(self):
        return [f"https://example.org/{self._filename}"]

    def __getitem__(self, key):
        if key == "umm":
            return {"TemporalExtent": {"RangeDateTime": {"BeginningDateTime": "2024-10-30T10:30:00Z"}}}
        raise KeyError(key)


def _write_valid_hdf5(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as handle:
        handle.create_dataset("ok", data=np.array([1, 2, 3]))


def test_download_granules_validates_hdf5_and_retries(tmp_path, monkeypatch):
    monkeypatch.setattr(viirs_mod, "login", lambda: object())
    monkeypatch.setattr(viirs_mod, "RETRIES", 2)

    client = viirs_mod.VIIRS(working_directory=str(tmp_path))
    fname = "VNP09GA.A2024304.h08v05.002.2024305000000.h5"
    granule = FakeGranuleRecord(fname)

    attempts = {"count": 0}
    seen_threads = []

    def fake_download(granules, local_path, threads=None):
        attempts["count"] += 1
        seen_threads.append(threads)
        target = Path(local_path) / fname
        if attempts["count"] == 1:
            target.write_bytes(b"not-an-hdf5-file")
        else:
            _write_valid_hdf5(target)
        return [str(target)]

    monkeypatch.setattr(viirs_mod.earthaccess, "download", fake_download)

    paths = client.download_granules([granule])
    assert attempts["count"] == 2
    assert seen_threads == [client.download_threads, client.download_threads]
    assert len(paths) == 1
    assert Path(paths[0]).exists()
    quarantine_files = list((Path(client.download_directory) / ".quarantine").glob("*"))
    assert len(quarantine_files) == 1
    tmp_root = Path(client.download_directory) / "tmp"
    assert list(tmp_root.iterdir()) == []


def test_download_granules_quarantines_corrupt_cached_hdf5(tmp_path, monkeypatch):
    monkeypatch.setattr(viirs_mod, "login", lambda: object())

    client = viirs_mod.VIIRS(working_directory=str(tmp_path))
    fname = "VNP09GA.A2024304.h08v05.002.2024305000000.h5"
    granule = FakeGranuleRecord(fname)

    cached_path = Path(client._download_output_path(granule))
    cached_path.parent.mkdir(parents=True, exist_ok=True)
    cached_path.write_bytes(b"truncated-hdf5")

    calls = {"count": 0}

    def fake_download(granules, local_path, threads=None):
        calls["count"] += 1
        target = Path(local_path) / fname
        _write_valid_hdf5(target)
        return [str(target)]

    monkeypatch.setattr(viirs_mod.earthaccess, "download", fake_download)

    paths = client.download_granules([granule])
    assert calls["count"] == 1
    assert paths == [str(cached_path)]
    assert len(list((Path(client.download_directory) / ".quarantine").glob("*"))) == 1


def test_download_granules_deduplicates_concurrent_workers_with_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(viirs_mod, "login", lambda: object())

    fname = "VNP09GA.A2024304.h08v05.002.2024305000000.h5"
    granule = FakeGranuleRecord(fname)

    download_calls = {"count": 0}
    call_lock = threading.Lock()

    def fake_download(granules, local_path, threads=None):
        with call_lock:
            download_calls["count"] += 1
        time.sleep(0.05)
        target = Path(local_path) / fname
        _write_valid_hdf5(target)
        return [str(target)]

    monkeypatch.setattr(viirs_mod.earthaccess, "download", fake_download)

    results = []
    errors = []
    results_lock = threading.Lock()

    def worker():
        try:
            client = viirs_mod.VIIRS(working_directory=str(tmp_path), download_threads=1)
            paths = client.download_granules([granule])
            with results_lock:
                results.append(paths)
        except Exception as exc:
            with results_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(results) == 4
    assert download_calls["count"] == 1
    expected_path = viirs_mod.VIIRS(working_directory=str(tmp_path))._download_output_path(granule)
    assert all(paths == [expected_path] for paths in results)


def test_download_granules_cleans_up_nonempty_temp_dir_on_failure(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(viirs_mod, "login", lambda: object())
    monkeypatch.setattr(viirs_mod, "RETRIES", 1)

    client = viirs_mod.VIIRS(working_directory=str(tmp_path))
    fname = "VNP09GA.A2024304.h08v05.002.2024305000000.h5"
    granule = FakeGranuleRecord(fname)

    def fake_download(granules, local_path, threads=None):
        leftover = Path(local_path) / "partial.tmp"
        leftover.write_bytes(b"partial")
        return [TimeoutError("read timed out")]

    monkeypatch.setattr(viirs_mod.earthaccess, "download", fake_download)

    with caplog.at_level(logging.WARNING, logger=viirs_mod.__name__):
        with pytest.raises(DownloadFailed, match="read timed out"):
            client.download_granules([granule])

    assert "socket_timeout" in caplog.text
    tmp_root = Path(client.download_directory) / "tmp"
    assert list(tmp_root.iterdir()) == []


def test_call_earthaccess_download_timeout_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(viirs_mod, "login", lambda: object())
    client = viirs_mod.VIIRS(working_directory=str(tmp_path), download_timeout=15.0)
    fname = "VNP09GA.A2024304.h08v05.002.2024305000000.h5"
    granule = FakeGranuleRecord(fname)

    calls = []

    def legacy_download(granules, local_path, threads=None):
        calls.append({"threads": threads})
        target = Path(local_path) / fname
        _write_valid_hdf5(target)
        return [str(target)]

    monkeypatch.setattr(viirs_mod.earthaccess, "download", legacy_download)
    result = client._call_earthaccess_download([granule], local_path=str(tmp_path))
    assert len(result) == 1
    assert calls == [{"threads": client.download_threads}]

    calls.clear()

    def timeout_aware_download(granules, local_path, threads=None, timeout=None, **kwargs):
        calls.append({"threads": threads, "timeout": timeout, "kwargs": kwargs})
        target = Path(local_path) / fname
        _write_valid_hdf5(target)
        return [str(target)]

    monkeypatch.setattr(viirs_mod.earthaccess, "download", timeout_aware_download)
    result = client._call_earthaccess_download([granule], local_path=str(tmp_path))
    assert len(result) == 1
    assert calls == [{"threads": client.download_threads, "timeout": 15.0, "kwargs": {}}]


def test_vcd43nrt_skips_reprocessing_when_granule_complete(tmp_path, monkeypatch):
    class FakeVIIRS:
        mission = "SNPP"
        mission_priority = ("SNPP",)
        fallback_mode = False

    monkeypatch.setattr(proc_mod, "VNP09GA", lambda **kwargs: FakeVIIRS())
    processor = proc_mod.VCD43NRT(
        working_directory=str(tmp_path),
        GEOS5FP_connection=object(),
    )

    target_date = date(2024, 10, 30)
    tile = "h08v05"
    granule_dir = Path(processor.granule_directory(target_date, tile))
    granule_dir.mkdir(parents=True, exist_ok=True)

    granule_id = processor.granule_ID(target_date, tile)
    required = ["NDVI", "NBAR_I1", "NBAR_I2", "albedo"] + [
        f"{prefix}_M{b}" for b in [1, 2, 3, 4, 5, 7, 8, 10, 11] for prefix in ("BSA", "WSA")
    ]
    for var in required:
        (granule_dir / f"{granule_id}_{var}.tif").touch()

    monkeypatch.setattr(
        processor,
        "BRDF_parameters",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not recompute complete granule")),
    )

    result = processor.VCD43NRT(date_UTC=target_date, tile=tile)
    assert result.complete is True
    assert Path(result.directory) == granule_dir


def test_vcd43nrt_stages_atomically_in_temp_directory(tmp_path, monkeypatch):
    class FakeVIIRS:
        mission = "SNPP"
        mission_priority = ("SNPP",)
        fallback_mode = False

    monkeypatch.setattr(proc_mod, "VNP09GA", lambda **kwargs: FakeVIIRS())
    processor = proc_mod.VCD43NRT(
        working_directory=str(tmp_path),
        GEOS5FP_connection=object(),
    )

    class FakeRaster(np.ndarray):
        def __new__(cls, input_array, geometry=None):
            obj = np.asarray(input_array, dtype=np.float32).view(cls)
            obj.geometry = SimpleNamespace(shape=obj.shape, cell_size=500.0)
            return obj

    monkeypatch.setattr(proc_mod, "Raster", FakeRaster)
    monkeypatch.setattr(proc_mod, "_calculate_sza", lambda doy, hour, geom: FakeRaster(np.full((2, 2), 30.0)))
    monkeypatch.setattr(proc_mod.rasters, "clip", lambda arr, lo, hi: FakeRaster(np.clip(arr, lo, hi)))

    def fake_atomic_write(image, filename, use_cog=False):
        Path(filename).parent.mkdir(parents=True, exist_ok=True)
        Path(filename).touch()

    monkeypatch.setattr(proc_mod, "_atomic_write_geotiff", fake_atomic_write)
    monkeypatch.setattr(
        proc_mod.VCD43NRTGranule,
        "variable",
        lambda self, name, geometry=None, cmap=None: FakeRaster(np.full((2, 2), 0.5)),
    )
    monkeypatch.setattr(processor, "AOT", lambda **kwargs: FakeRaster(np.full((2, 2), 0.1)))

    seen_temp_dirs = []
    original_add_layer = proc_mod.VCD43NRTGranule.add_layer

    def spy_add_layer(self, variable_name, image):
        seen_temp_dirs.append(self.directory)
        return original_add_layer(self, variable_name, image)

    monkeypatch.setattr(proc_mod.VCD43NRTGranule, "add_layer", spy_add_layer)

    def fake_brdf_params(date_UTC, tile, band):
        r = FakeRaster(np.full((2, 2), 0.25))
        return proc_mod.BRDFParameters(
            WSA=r, BSA=r, NBAR=r, WSA_SE=r, BSA_SE=r, NBAR_SE=r, BRDF_SE=r, BRDF_R2=r, count=r, filter_invalid=False
        )

    monkeypatch.setattr(processor, "BRDF_parameters", fake_brdf_params)

    target_date = date(2024, 10, 30)
    tile = "h08v05"
    granule = processor.VCD43NRT(date_UTC=target_date, tile=tile)

    assert granule.complete is True
    assert len(seen_temp_dirs) > 0
    assert all(".tmp" in d for d in seen_temp_dirs)
    products_dir = Path(processor.VCD43NRT_directory)
    names = sorted(p.name for p in products_dir.iterdir())
    assert processor.granule_ID(target_date, tile) in names
    assert not any(".tmp" in n for n in names)


def test_corrupted_staged_raster_is_removed_and_detected(tmp_path, monkeypatch):
    bad_tif = tmp_path / "2024-10-30_M1.tif"
    bad_tif.write_bytes(b"corrupt-tiff-header")

    def fake_open(filename):
        raise OSError("not recognized as being in a supported file format")

    monkeypatch.setattr(proc_mod.Raster, "open", staticmethod(fake_open))

    assert proc_mod._is_valid_staged_raster(str(bad_tif), expected_shape=(2, 2)) is False
    assert not bad_tif.exists()


def test_albedo_and_ndvi_quarantine_corrupt_cached_mosaic(tmp_path, monkeypatch):
    class FakeVIIRS:
        mission = "SNPP"
        mission_priority = ("SNPP",)
        fallback_mode = False
        resampling = "nearest"

    monkeypatch.setattr(proc_mod, "VNP09GA", lambda **kwargs: FakeVIIRS())
    processor = proc_mod.VCD43NRT(
        working_directory=str(tmp_path),
        GEOS5FP_connection=object(),
    )

    bad_albedo = tmp_path / "albedo_cache.tif"
    bad_ndvi = tmp_path / "ndvi_cache.tif"
    bad_albedo.write_bytes(b"corrupt-albedo")
    bad_ndvi.write_bytes(b"corrupt-ndvi")

    monkeypatch.setattr(
        proc_mod.Raster,
        "open",
        staticmethod(lambda *args, **kwargs: (_ for _ in ()).throw(OSError("bad raster"))),
    )
    monkeypatch.setattr(proc_mod, "find_modland_tiles", lambda geom: [])

    fake_geom = SimpleNamespace(
        boundary_latlon=SimpleNamespace(geometry=object()),
        cell_size=500.0,
    )

    with pytest.raises(ValueError, match="no VIIRS tiles found"):
        processor.albedo(date_UTC=date(2024, 10, 30), geometry=fake_geom, filename=str(bad_albedo))

    with pytest.raises(ValueError, match="no VIIRS tiles found"):
        processor.NDVI(date_UTC=date(2024, 10, 30), geometry=fake_geom, filename=str(bad_ndvi))

    assert not bad_albedo.exists()
    assert not bad_ndvi.exists()
    assert any((tmp_path / ".quarantine").iterdir())


def test_bidirectional_reflectance_handles_all_nan_inputs():
    wsa = np.array([[0.3, 0.3]])
    bsa = np.array([[0.2, 0.2]])
    sza = np.array([[np.nan, np.nan]])
    aot = np.array([[np.nan, np.nan]])
    out = bidirectional_reflectance(wsa, bsa, sza, aot)
    assert out.shape == (1, 2)
    assert np.isfinite(out).all()


def test_vcd43nrt_forwards_client_id_and_geos5fp(tmp_path, monkeypatch):
    captured = {}

    class FakeVIIRS:
        mission = "SNPP"
        mission_priority = ("SNPP",)
        fallback_mode = False

        def __init__(self, **kwargs):
            captured["viirs_kwargs"] = kwargs

    class FakeGEOS5FP:
        def __init__(self, client_id=None, download_directory=None):
            captured["geos5fp_init"] = {"client_id": client_id, "download_directory": download_directory}

    monkeypatch.setattr(proc_mod, "VNP09GA", FakeVIIRS)
    monkeypatch.setattr(proc_mod, "GEOS5FP", FakeGEOS5FP)

    processor = proc_mod.VCD43NRT(
        working_directory=str(tmp_path),
        client_id="JPL-VCD43NRT-TEST",
        download_threads=1,
        lock_timeout=45.0,
    )

    assert processor.client_id == "JPL-VCD43NRT-TEST"
    assert captured["viirs_kwargs"]["client_id"] == "JPL-VCD43NRT-TEST"
    assert captured["viirs_kwargs"]["download_threads"] == 1
    assert captured["viirs_kwargs"]["lock_timeout"] == 45.0
    assert captured["geos5fp_init"]["client_id"] == "JPL-VCD43NRT-TEST"

    sentinel = object()
    assert proc_mod._init_geos5fp(sentinel, "JPL-VCD43NRT-TEST") is sentinel


def test_brdf_parameters_batches_17_day_window_search_and_download(tmp_path, monkeypatch):
    target_date = date(2024, 10, 30)
    window_dates = [target_date - timedelta(days=i) for i in range(16, -1, -1)]
    tile = "h08v05"
    shape = (2, 2)

    search_calls = []
    download_calls = []

    class FakeGranuleObj:
        def __init__(self, filename, products_directory=None):
            self.filename = filename

        def geometry(self, band):
            return SimpleNamespace(shape=shape)

        def band(self, band):
            return np.full(shape, 0.2, dtype=np.float32)

        def solar_zenith(self, band):
            return np.full(shape, 30.0, dtype=np.float32)

        def sensor_zenith(self, band):
            return np.full(shape, 10.0, dtype=np.float32)

        def solar_azimuth(self, band):
            return np.full(shape, 120.0, dtype=np.float32)

        def sensor_azimuth(self, band):
            return np.full(shape, 60.0, dtype=np.float32)

    class FakeVIIRS:
        PRODUCT_SHORT_NAME = "VNP09GA"
        GRANULE_CLASS = FakeGranuleObj
        mission = "SNPP"
        mission_priority = ("SNPP",)
        fallback_mode = False

        def __init__(self, **kwargs):
            self.products_directory = str(tmp_path / "products")
            self._granules = pd.DataFrame(columns=["date_UTC", "tile", "mission", "granule"])

        def _search_with_fallback(self, start_date, end_date, geometry=None, tile=None):
            search_calls.append((start_date, end_date, tile))
            return [
                {"id": f"VNP09GA.A{d:%Y%j}.{tile}.002.h5", "date_UTC": d}
                for d in window_dates
            ]

        def add_granules(self, granules):
            self._granules = pd.DataFrame(
                [
                    {"date_UTC": g["date_UTC"], "tile": tile, "mission": "SNPP", "granule": g}
                    for g in granules
                ]
            )

        def download_granules(self, granules):
            download_calls.append(list(granules))
            return [f"/tmp/VNP09GA.A{g['date_UTC']:%Y%j}.{tile}.002.h5" for g in granules]

        def granule(self, date_UTC, tile):
            raise AssertionError("per-day granule() fallback should not be called when batched")

    class FakeRaster(np.ndarray):
        def __new__(cls, arr, geometry=None):
            obj = np.asarray(arr, dtype=np.float32).view(cls)
            obj.geometry = geometry
            return obj

        def __array_wrap__(self, out_arr, context=None, return_scalar=None):
            if return_scalar:
                return out_arr.item()
            wrapped = np.asarray(out_arr).view(type(self))
            wrapped.geometry = getattr(self, "geometry", None)
            return wrapped

        @staticmethod
        def open(filename):
            return SimpleNamespace(
                shape=shape,
                __array__=lambda self, dtype=None: np.full(shape, 30.0, dtype=np.float64),
            )

    monkeypatch.setattr(proc_mod, "VNP09GA", FakeVIIRS)
    monkeypatch.setattr(
        proc_mod,
        "generate_modland_grid",
        lambda h, v, cells: SimpleNamespace(
            shape=shape,
            lat=np.full(shape, 35.0, dtype=np.float64),
        ),
    )
    monkeypatch.setattr(
        proc_mod,
        "_atomic_write_geotiff",
        lambda img, path, use_cog=False: Path(path).parent.mkdir(parents=True, exist_ok=True) or Path(path).touch(),
    )
    monkeypatch.setattr(
        proc_mod,
        "_read_brdf_stack",
        lambda directory, dates, variable, shp: np.full((4, len(dates)), 0.25, dtype=np.float64),
    )
    monkeypatch.setattr(proc_mod, "nrt_brdf_all", lambda *args, **kwargs: np.full((4, 9), 0.25, dtype=np.float64))
    monkeypatch.setattr(proc_mod, "Raster", FakeRaster)
    monkeypatch.setattr(proc_mod.rasters, "where", lambda cond, a, b: FakeRaster(np.where(cond, a, b), geometry=getattr(b, "geometry", None)))

    processor = proc_mod.VCD43NRT(working_directory=str(tmp_path), GEOS5FP_connection=object())
    result = processor.BRDF_parameters(date_UTC=target_date, tile=tile, band="M1")

    assert result is not None
    assert len(search_calls) == 1
    assert search_calls[0] == (target_date - timedelta(days=16), target_date, tile)
    assert len(download_calls) == 1
    assert len(download_calls[0]) == 17


def test_brdf_parameters_overlapping_17_day_batches_deduplicate_downloads(tmp_path, monkeypatch):
    day1 = date(2024, 10, 30)
    day2 = date(2024, 10, 31)
    tile = "h08v05"
    shape = (2, 2)

    downloaded_dates = []

    class FakeGranuleObj:
        def __init__(self, filename, products_directory=None):
            self.filename = filename

        def geometry(self, band):
            return SimpleNamespace(shape=shape)

        def band(self, band):
            return np.full(shape, 0.2, dtype=np.float32)

        def solar_zenith(self, band):
            return np.full(shape, 30.0, dtype=np.float32)

        def sensor_zenith(self, band):
            return np.full(shape, 10.0, dtype=np.float32)

        def solar_azimuth(self, band):
            return np.full(shape, 120.0, dtype=np.float32)

        def sensor_azimuth(self, band):
            return np.full(shape, 60.0, dtype=np.float32)

    class FakeVIIRS:
        PRODUCT_SHORT_NAME = "VNP09GA"
        GRANULE_CLASS = FakeGranuleObj
        mission = "SNPP"
        mission_priority = ("SNPP",)
        fallback_mode = False

        def __init__(self, **kwargs):
            self.products_directory = str(tmp_path / "products")
            self._granules = pd.DataFrame(columns=["date_UTC", "tile", "mission", "granule"])

        def _search_with_fallback(self, start_date, end_date, geometry=None, tile=None):
            span = (end_date - start_date).days + 1
            return [
                {"id": f"VNP09GA.A{(start_date + timedelta(days=i)):%Y%j}.{tile}.002.h5", "date_UTC": start_date + timedelta(days=i)}
                for i in range(span)
            ]

        def add_granules(self, granules):
            self._granules = pd.DataFrame(
                [
                    {"date_UTC": g["date_UTC"], "tile": tile, "mission": "SNPP", "granule": g}
                    for g in granules
                ]
            )

        def download_granules(self, granules):
            out = []
            for g in granules:
                d = g["date_UTC"]
                downloaded_dates.append(d)
                out.append(str(tmp_path / f"VNP09GA.A{d:%Y%j}.{tile}.002.h5"))
            return out

    class FakeRaster(np.ndarray):
        def __new__(cls, arr, geometry=None):
            obj = np.asarray(arr, dtype=np.float32).view(cls)
            obj.geometry = geometry
            return obj

        def __array_wrap__(self, out_arr, context=None, return_scalar=None):
            if return_scalar:
                return out_arr.item()
            wrapped = np.asarray(out_arr).view(type(self))
            wrapped.geometry = getattr(self, "geometry", None)
            return wrapped

        @staticmethod
        def open(filename):
            return SimpleNamespace(
                shape=shape,
                __array__=lambda self, dtype=None: np.full(shape, 30.0, dtype=np.float64),
            )

    monkeypatch.setattr(proc_mod, "VNP09GA", FakeVIIRS)
    monkeypatch.setattr(
        proc_mod,
        "generate_modland_grid",
        lambda h, v, cells: SimpleNamespace(shape=shape, lat=np.full(shape, 35.0, dtype=np.float64)),
    )
    monkeypatch.setattr(
        proc_mod,
        "_atomic_write_geotiff",
        lambda img, path, use_cog=False: Path(path).parent.mkdir(parents=True, exist_ok=True) or Path(path).touch(),
    )
    monkeypatch.setattr(
        proc_mod,
        "_read_brdf_stack",
        lambda directory, dates, variable, shp: np.full((4, len(dates)), 0.25, dtype=np.float64),
    )
    monkeypatch.setattr(proc_mod, "nrt_brdf_all", lambda *args, **kwargs: np.full((4, 9), 0.25, dtype=np.float64))
    monkeypatch.setattr(proc_mod, "Raster", FakeRaster)
    monkeypatch.setattr(
        proc_mod.rasters,
        "where",
        lambda cond, a, b: FakeRaster(np.where(cond, a, b), geometry=getattr(b, "geometry", None)),
    )

    processor = proc_mod.VCD43NRT(working_directory=str(tmp_path), GEOS5FP_connection=object())
    processor.BRDF_parameters(date_UTC=day1, tile=tile, band="M1")
    first_batch_count = len(downloaded_dates)
    processor.BRDF_parameters(date_UTC=day2, tile=tile, band="M1")

    assert first_batch_count == 17
    assert len(downloaded_dates) == 18
    assert downloaded_dates[-1] == day2