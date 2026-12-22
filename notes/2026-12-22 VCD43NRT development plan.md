# VCD43NRT Diagnostic Report & `v1.7.0` Development Plan

**Context:** ECOSTRESS Collection 3 High-Concurrency Scaling & Cross-Package I&T Readiness (Issue `#16`, post-`#14` / `v1.6.0`)
**Repository:** `JPL-Evapotranspiration-Algorithms/VCD43NRT`
**Branch / Baseline:** `performance_improvements` (`f19eb8c`, pushed; working tree clean prior to docs updates)
**Current Baseline Version:** `v1.6.0` (2026-11-17)
**Target Release:** `v1.7.0` (December 2026 — implementation & verification complete; pending final docs commit & tag)

---

## 1. Executive Summary

While `v1.5.0` and `v1.6.0` resolved the output-directory and staging-raster race conditions tracked under Issue `#14` (PID/UUID atomic GeoTIFF writes, `SoftFileLock` granule promotion, CMR query retry backoff, and corrupt-staging recovery), the Wave 1 scaling work for `v1.7.0` (Issue `#16`) is now implemented and verified locally on `performance_improvements` (`f19eb8c`), with all 66 Python unit tests and 5 Rust unit tests passing.

Status across the original `v1.7.0` focus areas:

* **17-Day CMR & Download Batching (`17x`):** **Implemented & verified** — `BRDF_parameters()` performs a single `[start_date, end_date]` `_search_with_fallback()` + `add_granules()` call and a single batched `download_granules()` call per window.
* **Shared CMR Disk Cache & `Client-Id` Attribution:** **Implemented & verified** — TTL-bounded SHA-256 disk cache, `Client-Id` header attribution, and concurrency tests are in place (`tests/test_viirs_query.py`).
* **`.h5` Cache-Hit Validation & Per-Granule Locking:** **Implemented & verified** — HDF5 validation, quarantine of corrupt files, and lock deduplication are covered in `tests/test_concurrency_and_downloads.py`.
* **Connection Controls & Downstream Forwarding:** **Implemented & verified** — configurable `download_threads`, `lock_timeout`, and `GEOS5FP` `client_id` forwarding are in place.
* **Native Rust Unit Tests (`cargo test`):** **Resolved** — 5 Rust unit tests in `rust/src/lib.rs` pass under `cargo test --locked --manifest-path rust/Cargo.toml`.
* **Test Suite & `rasters` v1.21.0 Alignment:** **Resolved** — test stubs in `tests/test_concurrency_and_downloads.py` and `tests/test_exceptions.py` match strict `Raster` / `RasterGeometry` contracts and `_atomic_write_geotiff` staging.

---

## 2. Issue Triage Matrix (`v1.6.0` vs. `v1.7.0`)

| Area / Defect | Baseline (`v1.6.0`) | Current Status (`performance_improvements` / `v1.7.0`) |
| :--- | :--- | :--- |
| **Granule Promotion & Staged Raster Races (`#14`)** | Resolved | **Verified**; covered alongside batched `BRDF_parameters()` tests |
| **Unbatched 17-Day Window in `BRDF_parameters()` (`#16`)** | Open | **Implemented & verified** (`f19eb8c`) |
| **Shared TTL CMR Disk Cache & `Client-Id`** | Open | **Implemented & verified** (`tests/test_viirs_query.py`) |
| **`.h5` Cache-Hit Validation & Per-Granule Locking** | Open | **Implemented & verified** (`tests/test_concurrency_and_downloads.py`) |
| **Download Thread Cap & Socket Timeouts** | Open | **Implemented & verified** (`download_threads`, `lock_timeout`) |
| **`GEOS5FP` Forwarding & Mosaic Fast Paths** | Open | **Implemented & verified** (`client_id` forwarding; verify mosaic integrity in I&T) |
| **Native Rust Unit Tests (`cargo test`)** | Open (`0` tests) | **Resolved** (5 unit tests passing) |
| **Documentation, Citations & Skill Hygiene** | Open | **In progress** (`README.md` BibTeX/DOIs, `clean-code-blocks` skill updated, plan updated) |

---

## 3. Generic-by-Default & ECOSTRESS 100+ Concurrency Strategy

To remain a safe, mission-agnostic utility out of the box while scaling cleanly to ECOSTRESS 100+ worker fleets, `VCD43NRT` should layer **opt-in fleet/query gating** on top of its existing **per-granule** and **per-query** protections rather than hardcoding ECOSTRESS limits into defaults:

* **Safe generic defaults:** Retain `DEFAULT_CONCURRENCY_QUOTA = 30` (when opting into a cross-process quota model aligned with `harmonized-landsat-sentinel`), `DEFAULT_DOWNLOAD_THREADS = 2`, `CMR_CACHE_TTL_SECONDS = 600.0`, and `DEFAULT_CLIENT_ID = "JPL-VCD43NRT"` so standalone users avoid `429` bursts and do not assume a shared cluster filesystem.
* **Explicit ECOSTRESS scaling knobs:** Expose `concurrency_quota` (env-backed, e.g., `VCD43NRT_CONCURRENCY_QUOTA` with fleet-budget awareness), `enable_cross_process_gate`, `cache_ttl_seconds`, and `download_threads` through `VCD43NRT` -> `VIIRS` -> `VIIRS_CMR_query` so operators can raise limits to 100+ only when CMR/LP DAAC allowances and storage mounts support it.
* **Two-tier locking (no lock-order inversions):** Keep `FileLock` on `.cmr_cache/<sha256>.lock` for query deduplication and `SoftFileLock` on `<granule>.h5.lock` for download deduplication, placing any cross-process CMR slot gate outside inner granule locks.
* **Layered operating profiles:**
  * **CMR query gating:** Generic batched 17-day window + per-key `.cmr_cache/` lock; ECOSTRESS 100+ adds a shared `.cmr_slots/` lease pool with stale-lease TTL and jittered backoff (mitigating query fan-out and `429` throttling).
  * **Granule downloads:** Generic `download_threads=2` + per-`.h5` `SoftFileLock` + HDF5 validation/quarantine; ECOSTRESS 100+ keeps per-worker threads capped (1–2) and bounds `ExitStack` lock lifetimes (mitigating duplicate fetches, corrupt cache hits, and FD/lock exhaustion).
  * **Staging & promotion:** Per-run temp staging + `_atomic_write_geotiff` + `SoftFileLock` on final granule directories; ECOSTRESS 100+ stages on local NVMe/scratch before `os.replace` to shared storage (mitigating half-written GeoTIFFs and races).
  * **Auxiliary & mosaics:** `client_id` forwarded to `GEOS5FP`; ECOSTRESS 100+ pairs shared `GEOS5FP` caches with non-empty/integrity checks on `NDVI`/`albedo` fast paths (mitigating redundant AOT pulls and corrupt mosaic reuse).
* **Fleet co-budgeting:** In `ECOv003-L2T-STARS` and `ecostress-level-2-3-4`, partition the aggregate CMR/Earthdata budget across `harmonized-landsat-sentinel` (`HLS_CONCURRENCY_QUOTA`), `VCD43NRT`, and `GEOS5FP` rather than setting 100+ independently in every package, then gate the `11x` -> `14–16x` ramp on `429` rates, `equal_nan=True` array checks, and `BuildID == "0700"`.

---

## 4. Milestone Status & Remaining Handoff Items

### Milestone 1: CMR Batching, Caching & Attribution (Complete)

* **Task 1.1 (`VCD43NRT/constants.py`):** `DEFAULT_CLIENT_ID` and CMR cache TTL constants in place.
* **Task 1.2 (`VCD43NRT/VIIRS_query.py`):** TTL-backed SHA-256 disk cache with locking and `Client-Id` attribution in place.
* **Task 1.3 (`VCD43NRT/VCD43NRT.py`):** Batched 17-day search/registration and consolidated `download_granules()` committed in `f19eb8c`.

### Milestone 2: HDF5 Cache Integrity, Locking & Connection Controls (Complete)

* **Task 2.1–2.3 (`VCD43NRT/VIIRS.py`):** HDF5 validation, quarantine, per-granule lock deduplication, and `download_threads` / `lock_timeout` controls verified.

### Milestone 3: Downstream Wiring, Rust Unit Tests & Docs/Hygiene (In Progress)

* **Task 3.1 (`VCD43NRT/VCD43NRT.py`):** `client_id` forwarding to `GEOS5FP` verified.
* **Task 3.2 (`rust/src/lib.rs`):** 5 native Rust unit tests passing (`cargo fmt --check` and `cargo test`).
* **Task 3.3 (`README.md`, `clean-code-blocks` skill, plan):** Update `README.md` (Citing this Package BibTeX under Contributors including Crystal Schaaf's BRDF/albedo paper and LP DAAC V002 dataset DOIs, plus `v1.7.0` release notes), commit docs changes, and keep `rasters` v1.21.0 edge cases (`Raster.origin`, `Raster.rescale`, `mosaic` iterators, `to_COG`) in mind during I&T.

### Milestone 4: Cross-Repo I&T Handoff (Pending Release)

* **Task 4.1–4.2 (`tests/test_viirs_query.py`, `tests/test_concurrency_and_downloads.py`, `tests/test_exceptions.py`):** All 66 Python tests passing.
* **Task 4.3 (Wave 1 -> Wave 3 Coordination):**
  * Commit and push `README.md` and this development plan update, then tag/release `VCD43NRT v1.7.0`.
  * Complete post-`VCD43NRT` `harmonized-landsat-sentinel v2.6.0` `HLS2Connection.search()` wiring.
  * Pin updated packages in `ECOv003-L2T-STARS`, `JET3`, and `ECOv003-L3T-L4T-JET` with `HLS_CONCURRENCY_QUOTA` propagation and co-budgeted `VCD43NRT` quota controls.
  * Build the `linux/amd64` `ecostress-level-2-3-4` I&T container and verify `np.array_equal(..., equal_nan=True)` and `BuildID == "0700"` parity before ramping beyond `11x`.

---

## 5. Verification Checklist

* **Native Rust Unit Tests:** `cargo test --locked --manifest-path rust/Cargo.toml` — **5 passed**
* **Local `VCD43NRT` Suite:** `make install` + `make test` — **66 passed** (Python 3.14.11)
* **Git Sync:** `performance_improvements` at `f19eb8c` pushed to `origin`
* **Remaining:** Commit `README.md` and development plan updates, tag `v1.7.0`, and run pilot I&T parity checks[cite: 8]