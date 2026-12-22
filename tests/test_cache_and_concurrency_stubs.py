from pathlib import Path
from VCD43NRT._v1_7_0_hardening import (
    classify_download_error,
    cmr_concurrency_slot,
    open_validated_raster,
    resolve_vj209ga_concept_id,
    validate_and_promote_granule,
)


def test_quarantine_corrupt_raster(tmp_path: Path):
    corrupt = tmp_path / "ndvi.tif"
    corrupt.write_bytes(b"not-a-geotiff")

    def fail_open(_p):
        raise RuntimeError("corrupt")

    result = open_validated_raster(corrupt, open_fn=fail_open, quarantine_dir=tmp_path / "q")
    assert result is None
    assert not corrupt.exists()
    assert any((tmp_path / "q").iterdir())


def test_vj209ga_env_override(monkeypatch):
    monkeypatch.setenv("VCD43NRT_VJ209GA_CONCEPT_ID", "C123456789-LPDAAC")
    assert resolve_vj209ga_concept_id(None) == "C123456789-LPDAAC"


def test_cmr_slot_and_error_classification(tmp_path: Path):
    with cmr_concurrency_slot(tmp_path / "slots", quota=2) as slot:
        assert slot is not None
        assert slot.exists()
    assert classify_download_error(TimeoutError("timed out")) == "socket_timeout"
    assert classify_download_error(ValueError("bad hdf5")) == "hdf5_or_client_error"


def test_validate_and_promote_granule(tmp_path: Path):
    staged = tmp_path / "staged.h5"
    staged.write_bytes(b"HDF5-PAYLOAD")
    target = tmp_path / "out" / "granule.h5"
    promoted = validate_and_promote_granule(staged, target)
    assert promoted == target
    assert target.exists()
    assert not staged.exists()
