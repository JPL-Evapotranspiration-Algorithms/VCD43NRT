# Multi-Package Performance, Concurrency & LOM Scaling Plan (`v2.6.0` / `v1.7.0`)

**Primary Ingestion Package:** `harmonized-landsat-sentinel` (`v2.6.0` baseline on `concurrency_fixes`)  
**Target Packages:** `VCD43NRT`, `GEOS5FP`, `harmonized-landsat-sentinel`, `ECOv003-L2T-STARS`, `JET3`, `ECOv003-L3T-L4T-JET`, `ecostress-level-2-3-4`  
**Runtime Platform:** `linux/amd64` container (`eco-level-2-3-4-application`)  
**Author:** Gregory H. Halverson (NASA Jet Propulsion Laboratory)  
**Updated:** December 22, 2026

---

## 1. Objective & Invariants

Coordinate concurrency, CMR/Earthdata request pacing, caching, locking, dependency pins, and I/O staging across all ECOSTRESS Collection 3 packages so the fleet can scale safely from the `11x` baseline toward **`14–16x`** (~820–910 concurrent jobs) for **June 2027 Life-of-Mission (LOM)** completion while preserving:

* **Output invariance:** `np.array_equal(..., equal_nan=True)` and `BuildID == "0700"` metadata parity.
* **Account-agnostic quotas:** No hardcoded account-specific quota constants inside library code; use explicit parameters and environment overrides.
* **Safe shared-volume semantics:** Lock-free read/existence checks before locking, atomic temp-file writes + `os.replace()`, and stale-lease recovery.

---

## 2. Package-by-Package Drop-In Requirements

### 2.1 `VCD43NRT` (Wave 1 — `v1.7.0` on `performance_improvements` / `f19eb8c`)

* **Current status:** 17-day batched `[date_UTC - 16 days .. date_UTC]` search/registration and download consolidation, shared TTL CMR cache, `Client-Id` header, HDF5 validation/quarantine, per-granule locks, `download_threads` / `lock_timeout`, `GEOS5FP` `client_id` forwarding, and 66 Python + 5 Rust unit tests are verified on `performance_improvements` (`f19eb8c`).
* **Required actions:**
  * Commit `README.md` (with **Citing this Package** BibTeX for the package, Crystal Schaaf's BRDF/albedo paper, and LP DAAC V002 dataset DOIs) and the updated development plan, then cut/tag `v1.7.0`.
  * Keep `_atomic_write_geotiff` staging and `SoftFileLock` promotion guards intact for overlapping 17-day windows.
  * Keep `rasters` `v1.21.0` contracts in mind in tests and callers (strict `RasterGeometry` checks, no reliance on `Raster.origin` or `Raster.rescale` target-shape resizing).
* **Acceptance criteria:** `cargo test --locked --manifest-path rust/Cargo.toml` (5 passed) and `make test` (66 passed); single `BRDF_parameters()` window issues 1 range search and 1 batched download.

### 2.2 `GEOS5FP` (Wave 1 — `>=2.28.0`)

* **Required actions:**
  * Accept and propagate `client_id` cleanly where session/request attribution is supported.
  * Perform lock-free existence and non-zero size checks before acquiring `.nc4` file locks.
  * Keep per-instance raster/dataset caching bounded under worker reuse and avoid leaking open file descriptors across retries.
* **Acceptance criteria:** Zero duplicate `.nc4` downloads under concurrent multi-worker tests; bounded RSS across repeated tile/date calls.

### 2.3 `harmonized-landsat-sentinel` (Wave 1 — `v2.6.0` on `concurrency_fixes`)

* **Required actions:**
  * Expose `concurrency_quota` (env-backed by `HLS_CONCURRENCY_QUOTA`, default `30`) and `enable_cross_process_gate` on `HLS2Connection.__init__()`.
  * Forward `collections`, `granule_ids=IDs`, `concurrency_quota`, and `enable_cross_process_gate` inside `HLS2Connection.search()`.
  * Finalize and document the contention fallback policy for `_CrossProcessConcurrencyGate` (`.cmr_slots/` leases) and `_FileLock` (warning + jittered backoff vs. strict fail-fast).
  * Add pass-through unit tests in `tests/test_concurrency_quota_param.py`, reconcile `README.md` / `docs/`, merge `concurrency_fixes`, and tag `v2.6.0`.
* **Acceptance criteria:** SHA-256 `.cmr_cache/` hits across overlapping queries; `Client-Id` sent on UMM-JSON requests; pass-through tests green.

### 2.4 `ECOv003-L2T-STARS` (Wave 2)

* **Required actions:**
  * Pin `harmonized-landsat-sentinel>=2.6.0`, `VCD43NRT>=1.7.0`, and `GEOS5FP>=2.28.0`.
  * Propagate `concurrency_quota` and `HLS_CONCURRENCY_QUOTA` from scheduler/job configs into `ECOv003_DL` and `L2T_STARS` so aggregate in-flight slots across `downloader`, `STARS`, and `JET` stay within approved CMR/LP DAAC limits.
  * Preserve cgroup-aware `rayon` thread sizing and stage intermediate outputs on local scratch before moving final granules.
* **Acceptance criteria:** No `429` storm regressions at `11x`; clean scratch cleanup on worker failure.

### 2.5 `JET3` (Wave 2)

* **Required actions:**
  * Memoize repeated `GEOS5FP_connection` warps within a single `JET(...)` invocation so redundant re-wrapping and metadata lookups do not repeat per band/variable.
  * Preserve `client_id` and cache-directory settings on memoized connections.
* **Acceptance criteria:** Identical `JET` outputs with reduced connection/warp call counts in profiling.

### 2.6 `ECOv003-L3T-L4T-JET` (Wave 2)

* **Required actions:**
  * Pin `harmonized-landsat-sentinel>=2.6.0`, `VCD43NRT>=1.7.0`, and `GEOS5FP>=2.28.0` (and aligned `JET3`).
  * Reuse opened archive/dataset handles across layers where safe.
  * Skip log-only distribution scans when disabled, and parallelize independent product writers.
* **Acceptance criteria:** Lower wall-clock per tile with zero missing or partial output layers.

### 2.7 `ecostress-level-2-3-4` (Wave 3 — Container & I&T Gate)

* **Required actions:**
  * Build the `linux/amd64` container with published `harmonized-landsat-sentinel>=2.6.0`, `GEOS5FP>=2.28.0`, `VCD43NRT>=1.7.0`, and updated Wave 2 PGE releases.
  * Mount a shared, writable cache/slot volume (or explicitly isolate per-job if cross-node locking is unsupported on the filesystem) and verify `HLS_CONCURRENCY_QUOTA` + `Client-Id` in container logs.
  * Run pilot-tile parity checks (`np.array_equal(..., equal_nan=True)` and `BuildID == "0700"`) and monitor `429`/socket-retry rates at `11x` before ramping to `14–16x`.
* **Acceptance criteria:** Exact parity on pilot tiles; no stale-slot deadlocks or `429` saturation during ramp.

---

## 3. Shared Parameter & Reference Table

| Setting | Default | Scope | Notes |
| :--- | :---: | :--- | :--- |
| `HLS_CONCURRENCY_QUOTA` / `concurrency_quota` | `30` | Fleet / cross-process | Lease cap via `<cache_dir>/.cmr_slots/slot_NNN.lease`. |
| `HLS_MAX_CONCURRENT_REQUESTS` / `semaphore` | `8` | Per-process | Local `threading.Semaphore` bound. |
| `HLS_CROSS_PROCESS_GATE_TIMEOUT_SECONDS` | `30.0` | Cross-process gate | Wait threshold before warning + jittered backoff. |
| `HLS_CROSS_PROCESS_SLOT_TTL_SECONDS` | `120.0` | Cross-process gate | Stale lease eviction age after crashed workers. |
| `HLS_SESSION_POOL_SIZE` | `16` | Per-thread HTTP | Pooled `requests.Session` adapter size. |
| `Client-Id` | Package-specific | HTTP header | CMR attribution (`VCD43NRT` / `harmonized-landsat-sentinel`). |

---

## 4. Release Sequence & Rollback Guardrails

1. **Publish Wave 1 artifacts:** `VCD43NRT v1.7.0` -> `harmonized-landsat-sentinel v2.6.0` (with `GEOS5FP>=2.28.0` verified).
2. **Update Wave 2 PGEs:** `JET3` -> `ECOv003-L2T-STARS` & `ECOv003-L3T-L4T-JET` pins and quota wiring.
3. **Container I&T & staged ramp:** `ecostress-level-2-3-4` (`linux/amd64`) -> parity check -> `11x` soak -> `14–16x` ramp.
4. **Rollback trigger:** Any `BuildID != "0700"`, array mismatch under `equal_nan=True`, or sustained `429`/lock-timeout spike reverts `HLS_CONCURRENCY_QUOTA` and holds the affected package pin.