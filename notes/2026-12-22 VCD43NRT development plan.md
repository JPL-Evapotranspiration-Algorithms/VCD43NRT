# VCD43NRT Diagnostic Report & `v1.7.0` Development Plan

**Context:** ECOSTRESS Collection 3 High-Concurrency Scaling & Cross-Package I&T Readiness (Issue `#16`, post-`#14` / `v1.6.0`)
**Repository:** `JPL-Evapotranspiration-Algorithms/VCD43NRT`
**Current Baseline Version:** `v1.6.0` (2026-11-17)
**Target Release:** `v1.7.0` (December 2026)

---

## 1. Executive Summary

While `v1.5.0` and `v1.6.0` resolved the output-directory and staging-raster race conditions tracked under Issue `#14` (PID/UUID atomic GeoTIFF writes, `SoftFileLock` granule promotion, CMR query retry backoff, and corrupt-staging recovery), large-scale ECOSTRESS Collection 3 reprocessing (~100 concurrent workers) still experiences severe I/O stalls and throttling under Issue `#16`.

The primary remaining bottlenecks and verification gaps in `VCD43NRT v1.6.0` / `v1.7.0` are:

* **Unbatched 17-Day CMR & Download Amplification (`17×`):** `BRDF_parameters()` loops day-by-day over `[date_UTC - 16 days .. date_UTC]`, triggering separate per-day CMR searches and per-granule `earthaccess.download()` sessions
* **Missing Shared CMR Disk Cache & `Client-Id` Attribution:** `VIIRS_CMR_query()` has no TTL-backed on-disk cache (unlike `GEOS5FP` and `harmonized-landsat-sentinel`) and sends no explicit `Client-Id` header for CMR Operations log attribution
* **Unvalidated `.h5` Cache Hits & Missing Cross-Worker Download Locks:** `VIIRS.download_granules()` skips existing `.h5` files on `Path.exists()` without `_validate_hdf5_file()` and without per-granule locking across overlapping 17-day windows
* **Unbounded Connection Fan-Out & Missing Downstream Forwarding:** `earthaccess.download()` threads/timeouts are not explicitly constrained for multi-worker batch jobs, `GEOS5FP` is instantiated without forwarding `client_id`, and `albedo()`/`NDVI()` mosaic fast paths lack integrity checks
* **Empty Native Rust Unit Test Suite:** `cargo test` in `make test` currently executes `0` Rust unit tests because `rust/src/lib.rs` has no `#[cfg(test)]` module

---

## 2. Issue Triage Matrix (`v1.6.0` vs. `v1.7.0`)

| Area / Defect | Current Status in `v1.6.0` | Target Action for `v1.7.0` |
| :--- | :--- | :--- |
| **Granule Promotion & Staged Raster Races (`#14`)** | **Resolved** (`SoftFileLock`, `_atomic_write_geotiff`, `_is_valid_staged_raster`) | Retain; add regression coverage for concurrent overlap with batched downloads |
| **Unbatched 17-Day Window in `BRDF_parameters()` (`#16`)** | **Open** (sequential per-day search/download) | Batch `[start_date, end_date]` search via `_search_with_fallback()` + `add_granules()` and download missing granules once |
| **Shared TTL CMR Disk Cache & `Client-Id`** | **Open** (in-memory only; no `Client-Id` header) | Add SHA-256 `.cache/cmr/` TTL cache with atomic writes/locking and `DEFAULT_CLIENT_ID = "JPL-VCD43NRT"` |
| **`.h5` Cache-Hit Validation & Per-Granule Locking** | **Open** (`exists()` only; no lock on `.h5` targets) | Validate cached `.h5` files with `_validate_hdf5_file()`, quarantine corrupt files, and guard downloads with per-granule locks |
| **Download Thread Cap & Socket Timeouts** | **Open** (`earthaccess` defaults) | Expose configurable `download_threads` (conservative batch default) and timeout handling in `VIIRS.download_granules()` |
| **`GEOS5FP` Forwarding & Mosaic Fast Paths** | **Open** (no `client_id` forwarding; raw `Raster.open` hit) | Forward `client_id` to `GEOS5FP(...)` (floor `GEOS5FP>=2.28.0` if required by I&T) and guard `albedo()`/`NDVI()` cache hits |
| **Native Rust Unit Tests (`cargo test`)** | **Open** (`0` tests in `rust/src/lib.rs`) | Restore a `#[cfg(test)]` module in `rust/src/lib.rs` covering `kvol`, `kgeo`, `inverse_3x3`, and `process_chunk` |
| **Repo & Packaging Hygiene** | **Open** (`.gitignore` `repomix-output.xml`, hardcoded path in `compare_outputs.py`) | Align `.gitignore` with `*-repomix*.xml` and keep `makefile` aligned with cross-repo conventions |

---

## 3. Detailed `v1.7.0` Implementation Plan

### Milestone 1: CMR Batching, Caching & Attribution

* **Task 1.1 (`VCD43NRT/constants.py`):** Add `DEFAULT_CLIENT_ID = "JPL-VCD43NRT"` and `CMR_CACHE_TTL_SECONDS = 600.0`
* **Task 1.2 (`VCD43NRT/VIIRS_query.py`):** Add a TTL-backed SHA-256 on-disk cache (`<cache_dir>/.cmr_cache/`) with double-checked locking and atomic temp-file writes, plus `client_id` propagation where supported by `earthaccess` / session hooks
* **Task 1.3 (`VCD43NRT/VCD43NRT.py`):** In `BRDF_parameters()`, issue a single `[start_date, end_date]` `_search_with_fallback()` + `add_granules()` call for `tile`, collect missing granules across the window, and call `download_granules()` once before the staging loop (preserving the `> 4`-day `VIIRSUnavailableError` guard)

### Milestone 2: HDF5 Cache Integrity, Locking & Connection Controls

* **Task 2.1 (`VCD43NRT/VIIRS.py`):** Validate pre-existing `.h5` files with `_validate_hdf5_file()` before skipping; quarantine/remove unreadable or truncated files
* **Task 2.2 (`VCD43NRT/VIIRS.py`):** Guard per-granule target downloads with a file lock and re-check existence/validity inside the lock so adjacent dates (`t` and `t+1`, sharing 16 of 17 days) deduplicate downloads
* **Task 2.3 (`VCD43NRT/VIIRS.py`):** Accept `client_id` and optional `download_threads` (defaulting conservatively for batch workers) and pass them cleanly when supported by `earthaccess.download()`

### Milestone 3: Downstream Wiring, Rust Unit Tests & Repo Hygiene

* **Task 3.1 (`VCD43NRT/VCD43NRT.py`):** Forward `client_id` when constructing `GEOS5FP`, and verify `albedo()`/`NDVI()` cache-hit files are non-empty and readable before returning
* **Task 3.2 (`rust/src/lib.rs`):** Add a `#[cfg(test)]` unit test module covering `kvol` and `kgeo` nadir normalization, `inverse_3x3` singular/non-finite rejection, `process_chunk` weighted vs. unweighted finite fits, `< 7` observation `NaN` rows, and chunk-global `Err(first_pixel + pixel)` reporting aligned with `tests/test_brdf_rust.py`
* **Task 3.3 (`pyproject.toml`, `.gitignore`, `makefile`):** Keep `version = "1.7.0"`, evaluate bumping `GEOS5FP>=2.28.0` for the I&T wheel, ignore `*-repomix*.xml`, and verify `rust/Cargo.toml` remains clean (`cargo fmt`, `cargo clippy -D warnings`, `cargo test`)

### Milestone 4: Tests & Cross-Repo I&T Handoff

* **Task 4.1 (`tests/test_viirs_query.py`):** Add unit tests for CMR disk-cache hits, TTL expiration, and concurrent cache deduplication
* **Task 4.2 (`tests/test_concurrency_and_downloads.py`):** Add unit tests for corrupt cached `.h5` quarantine/re-download, cross-worker lock deduplication, and batched 17-day `BRDF_parameters()` retrieval
* **Task 4.3 (Wave 1 → Wave 3 Coordination)**
  * Release `VCD43NRT v1.7.0` and complete the post-`VCD43NRT` `harmonized-landsat-sentinel v2.6.0` `HLS2Connection.search()` wiring
  * Pin updated packages in `ECOv003-L2T-STARS`, `JET3`, and `ECOv003-L3T-L4T-JET` with `HLS_CONCURRENCY_QUOTA` propagation
  * Build the `linux/amd64` `ecostress-level-2-3-4` I&T container and verify `np.array_equal(..., equal_nan=True)` and `BuildID == "0700"` parity before ramping beyond `11x`

---

## 4. Verification Checklist

* **Native Rust Unit Tests:** `cargo test --locked --manifest-path rust/Cargo.toml` passes with a non-zero test count (no `running 0 tests`)
* **Local `VCD43NRT` Suite:** `make test` and `make smoke-test` pass with `SKIP_EARTHDATA_LOGIN=true` inside the activated `VCD43NRT` environment
* **Request Reduction Check:** Confirm a single `BRDF_parameters()` call over a 17-day window performs 1 range query and 1 batched download call instead of 17 sequential day/granule calls
* **I&T Parity & Throttling:** Confirm reduced `429`/socket-stall retries and exact `BuildID 0700` output parity on pilot tiles before scaling toward `14–16x`