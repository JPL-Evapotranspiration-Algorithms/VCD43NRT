import importlib

import pytest

from VCD43NRT.constants import WORKING_DIRECTORY
from VCD43NRT.VIIRS import VIIRS
from VCD43NRT.VIIRS_granule import VIIRSGranule
from VCD43NRT.VJ109GA import VJ109GA
from VCD43NRT.VJ109GA_granule import VJ109GAGranule
from VCD43NRT.VJ209GA import VJ209GA
from VCD43NRT.VJ209GA_granule import VJ209GAGranule
from VCD43NRT.VNP09GA import (
    DEFAULT_MISSION,
    VIIRS_MISSIONS,
    VNP09GA,
    mission_from_filename,
    modland_tile_from_filename,
    normalize_mission,
    normalize_mission_priority,
)
from VCD43NRT.VNP09GA_granule import VNP09GAGranule


def test_default_working_directory_uses_central_constant():
    assert VIIRS.DEFAULT_WORKING_DIRECTORY == WORKING_DIRECTORY
    assert VNP09GA.DEFAULT_WORKING_DIRECTORY == WORKING_DIRECTORY


def test_normalize_mission_aliases():
    assert normalize_mission("SNPP") == "SNPP"
    assert normalize_mission("JPSS1") == "JPSS1"
    assert normalize_mission("jpss-2") == "JPSS2"
    assert normalize_mission("noaa-20") == "JPSS1"
    assert normalize_mission("NOAA21") == "JPSS2"


def test_normalize_mission_priority_string():
    priority = normalize_mission_priority("SNPP,JPSS1,JPSS2", mission="SNPP", fallback_mode=True)
    assert priority == ("SNPP", "JPSS1", "JPSS2")


def test_default_mission_priority_behavior():
    disabled = normalize_mission_priority(None, mission="JPSS1", fallback_mode=False)
    enabled = normalize_mission_priority(None, mission=DEFAULT_MISSION, fallback_mode=True)

    assert disabled == ("JPSS1",)
    assert enabled == ("SNPP", "JPSS1", "JPSS2")


def test_filename_parsing_for_supported_prefixes():
    snpp_name = "VNP09GA.A2026283.h08v05.002.2026284000000.h5"
    n20_name = "VJ109GA.A2026283.h08v05.002.2026284000000.h5"
    n21_name = "VJ209GA.A2026283.h08v05.002.2026284000000.h5"

    assert modland_tile_from_filename(snpp_name) == "h08v05"
    assert mission_from_filename(snpp_name) == "SNPP"
    assert mission_from_filename(n20_name) == "JPSS1"
    assert mission_from_filename(n21_name) == "JPSS2"


def test_mission_registry_contains_required_entries():
    assert "SNPP" in VIIRS_MISSIONS
    assert "JPSS1" in VIIRS_MISSIONS
    assert "JPSS2" in VIIRS_MISSIONS

    assert VIIRS_MISSIONS["SNPP"].short_name == "VNP09GA"
    assert VIIRS_MISSIONS["JPSS1"].short_name == "VJ109GA"
    assert VIIRS_MISSIONS["JPSS2"].short_name == "VJ209GA"
    assert VJ109GA.DEFAULT_MISSION == "JPSS1"
    assert VJ209GA.DEFAULT_MISSION == "JPSS2"


def test_viirs_class_hierarchy():
    assert issubclass(VNP09GAGranule, VIIRSGranule)
    assert issubclass(VJ109GAGranule, VIIRSGranule)
    assert issubclass(VJ209GAGranule, VIIRSGranule)

    assert issubclass(VNP09GA, VIIRS)
    assert issubclass(VJ109GA, VIIRS)
    assert issubclass(VJ209GA, VIIRS)


def test_mission_priority_deduplicates_aliases_and_rejects_empty():
    assert normalize_mission_priority(
        ["NOAA-20", "JPSS1", "SNPP", "npp"], mission="SNPP", fallback_mode=True
    ) == ("JPSS1", "SNPP")
    for priority in ([], "", " , "):
        with pytest.raises(ValueError, match="mission_priority cannot be empty"):
            normalize_mission_priority(priority, mission="SNPP", fallback_mode=True)
    with pytest.raises(ValueError, match="Unknown VIIRS mission"):
        normalize_mission("unknown")


@pytest.mark.parametrize("filename", ["bad.h5", "VJ309GA.A2026283.h08v05.002.2026284000000.h5"])
def test_invalid_filenames_are_rejected(filename):
    for parse in (mission_from_filename, modland_tile_from_filename):
        with pytest.raises(RuntimeError, match="Invalid filename"):
            parse(filename)


@pytest.mark.parametrize(
    ("mission", "expected_default"),
    [
        ("SNPP", "C2631841556-LPCLOUD"),
        ("JPSS1", "C2631841524-LPCLOUD"),
        ("JPSS2", "C2817354878-LPCLOUD"),
    ],
)
def test_concept_id_uses_environment_override(monkeypatch, mission, expected_default):
    config = VIIRS_MISSIONS[mission]
    monkeypatch.delenv(config.concept_id_env, raising=False)
    assert config.default_concept_id == expected_default
    assert config.concept_id == expected_default
    monkeypatch.setenv(config.concept_id_env, "custom-concept")
    assert config.concept_id == "custom-concept"
    monkeypatch.setenv(config.concept_id_env, "   ")
    assert config.concept_id == expected_default


def test_vcd43nrt_selects_jpss2_and_fallback_client(tmp_path, monkeypatch):
    proc_mod = importlib.import_module("VCD43NRT.VCD43NRT")
    instantiated = []

    def _make_fake_client(cls_name, default_products_dir):
        class FakeClient:
            DEFAULT_PRODUCTS_DIRECTORY = default_products_dir

            def __init__(self, **kwargs):
                instantiated.append((cls_name, kwargs))
                self.download_directory = str(tmp_path / f"{cls_name}_dl")
                self.mosaic_directory = str(tmp_path / f"{cls_name}_mos")
                self.products_directory = kwargs["products_directory"]
                self.mission = normalize_mission(kwargs["mission"])
                self.fallback_mode = bool(kwargs["fallback_mode"])
                self.mission_priority = normalize_mission_priority(
                    mission_priority=kwargs["mission_priority"],
                    mission=self.mission,
                    fallback_mode=self.fallback_mode,
                )
                self.resampling = "nearest"

        return FakeClient

    monkeypatch.setattr(proc_mod, "VNP09GA", _make_fake_client("VNP09GA", "VNP09GA_products"))
    monkeypatch.setattr(proc_mod, "VJ109GA", _make_fake_client("VJ109GA", "VJ109GA_products"))
    monkeypatch.setattr(proc_mod, "VJ209GA", _make_fake_client("VJ209GA", "VJ209GA_products"))
    monkeypatch.setattr(proc_mod, "GEOS5FP", lambda **kwargs: object())

    proc_jpss2 = proc_mod.VCD43NRT(working_directory=str(tmp_path), mission="JPSS2")
    assert proc_jpss2.mission == "JPSS2"
    assert instantiated[-1][0] == "VJ209GA"
    assert proc_jpss2.VNP09GA_directory.endswith("VJ209GA_products")

    proc_fallback = proc_mod.VCD43NRT(
        working_directory=str(tmp_path),
        mission="SNPP",
        mission_priority=("JPSS2", "JPSS1", "SNPP"),
        fallback_mode=True,
    )
    assert proc_fallback.fallback_mode is True
    assert proc_fallback.mission_priority == ("JPSS2", "JPSS1", "SNPP")
    assert instantiated[-1][0] == "VJ209GA"
