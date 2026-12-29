# VCD43NRT

VIIRS Near Real-Time (NRT) BRDF, albedo, and NDVI processing across Suomi NPP (SNPP) and JPSS (NOAA-20 / JPSS-1, NOAA-21 / JPSS-2) missions, backed by a Rust/PyO3 RTLSR kernel solver.

## Mission Priority, Cutoff Dates & Attribution

- **Post-SNPP VIIRS priority & fallback order:** `DEFAULT_MISSION_PRIORITY` is `("SNPP", "JPSS1", "JPSS2")` (`VNP09GA` -> `VJ109GA` -> `VJ209GA`). After Suomi NPP coverage ends, NOAA-20 (`VJ109GA`) serves as the primary JPSS source with NOAA-21 (`VJ209GA`) for fallback/gap-fill where configured. In `v1.7.0`, verify `mission_priority` and `fallback_mode` explicitly when initializing `VCD43NRT` with `JPSS2` (`VJ209GA`) inputs.
- **Switch-date definition:** Distinguish the **last Suomi NPP acquisition** (`VNP09GA.002` ending **2 November 2026**) from the **first JPSS-backed production run** (the first UTC processing date/window whose inputs are supplied by `VJ109GA` or `VJ209GA`).
- **Per-granule mission attribution:** Output GeoTIFF granules and embedded raster metadata do not currently record per-observation satellite provenance (`SNPP` vs. `JPSS1` vs. `JPSS2`). Track source attribution externally via run manifests/logs and `granule_ID` suffixes (`_JPSS`, `_JPSS1`, `_JPSS2`).
- **Collection 2 / Version 2 scope:** Version 2 (`VNP43NRT` / Suomi NPP) ended with the **31 October 2026** acquisitions, with no planned JPSS reprocessing.

## Quick Verification

```bash
cargo test --locked --manifest-path rust/Cargo.toml
env SKIP_EARTHDATA_LOGIN=true PYTHONPATH=. pytest -vv -p no:warnings
```
