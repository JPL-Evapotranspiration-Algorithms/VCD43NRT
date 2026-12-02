# VCD43NRT CMR & Earthdata Cloud Concurrency Analysis

**Issue Name:** Unbatched Per-Day CMR Queries and Single-Granule `earthaccess` Downloads Causing Connection Exhaustion and URS/LP DAAC Rate-Limiting at High Concurrency  
**Affected Component:** `VCD43NRT` (`v1.6.0`) — `VIIRS_query.py`, `VIIRS.py`, `VCD43NRT.py`, `login.py`  
**Date:** December 2, 2026  

---

## 1. Executive Summary

During large-scale Collection 3 reprocessing (~100 concurrent workflow workers), tasks downloading VIIRS surface reflectance granules (`VNP09GA`, `VJ109GA`, `VJ209GA`) stall or spend excessive time waiting on network I/O.

Two compounding factors explain the behavior:
1. **Request Amplification (`17×` per task):** A single `VCD43NRT` tile/date retrieval executes **17 sequential single-day CMR API searches** and **17 separate single-granule `earthaccess.download([granule])` calls** across a 17-day window (`date_UTC - 16 days` through `date_UTC`), rather than batching the window into one search and one bulk download.
2. **Connection & Auth Handshake Multiplication:** `earthaccess.download()` spawns an internal thread pool per invocation (`threads=8` by default in `earthaccess`) and performs OAuth redirect handshakes against NASA Earthdata Login (`urs.earthdata.nasa.gov`) before streaming from LP DAAC Earthdata Cloud (`data.lpdaac.earthdatacloud.nasa.gov`). At ~100 concurrent workers, this produces hundreds of simultaneous outbound HTTP sessions and URS redirects, hitting concurrent connection limits, triggering HTTP `429`/`5xx` throttling, or hanging on socket reads.

---

## 2. Direct Answers to CMR Operations (Isaac Allison)

### 2.1 Client Library & Endpoints Hit
* **Client Library:** Official NASA Python library `earthaccess` (`>=0.9.0`), wrapped by `VCD43NRT`.
* **Authentication Endpoint:** `https://urs.earthdata.nasa.gov` (authenticated once per worker process via `earthaccess.login(strategy="environment" | "netrc")` using account `jpldatabot` in `VCD43NRT/login.py`).
* **Search Endpoint:** `https://cmr.earthdata.nasa.gov/search/granules.umm_json` via `earthaccess.granule_query().get()` in `VCD43NRT/VIIRS_query.py`.
* **Download Endpoint:** LP DAAC Earthdata Cloud (`https://data.lpdaac.earthdatacloud.nasa.gov/...`) via `earthaccess.download(granules, local_path=...)` in `VCD43NRT/VIIRS.py`.

### 2.2 Exact CMR Search Parameters
Every call to `VIIRS_CMR_query()` (`VCD43NRT/VIIRS_query.py`) constructs an `earthaccess.granule_query()` with the following parameters:

| Parameter | Value / Format | Source in Codebase |
| :--- | :--- | :--- |
| **Collection (`concept_id` or `short_name`)** | **SNPP:** `concept_id=C2631841556-LPCLOUD`<br>**JPSS-1:** `concept_id=C2631841524-LPCLOUD`<br>**JPSS-2:** `short_name=VJ209GA` | `VCD43NRT/VIIRS_missions.py` (`VIIRS_MISSIONS`) |
| **`temporal`** | Single UTC day: `(YYYY-MM-DDT00:00:00Z, YYYY-MM-DDT23:59:59Z)` | `VIIRS_query.py` (`earliest_datetime`, `latest_datetime`) |
| **`readable_granule_name`** | `*.{tile}.*` (e.g., `*.h08v05.*`) | `VIIRS_query.py` (`query.readable_granule_name`) |
| **Spatial (`point` / `polygon`)** | Used only during spatial `prefetch()`, not tile processing | `VIIRS_query.py` |
| **`page_size`** | Not explicitly set (uses `earthaccess` default of `2000`; each single-day tile query returns `0` or `1` granule) | `VIIRS_query.py` |
| **`Client-Id` Header** | Not explicitly set (uses `earthaccess` default headers) | `VIIRS_query.py` / `login.py` |

#### Example Equivalent CMR GET Request
For SNPP (`VNP09GA`) on `2024-10-30` for tile `h08v05`:
```text
GET https://cmr.earthdata.nasa.gov/search/granules.umm_json?concept_id=C2631841556-LPCLOUD&temporal=2024-10-30T00%3A00%3A00Z%2C2024-10-30T23%3A59%3A59Z&readable_granule_name=*.h08v05.*&options[readable_granule_name][pattern]=true&page_size=2000
```

### 2.3 Observed Failure Modes & Retry Behavior
1. **CMR Query Failures (`VCD43NRT/VIIRS_query.py`):**
   * Any exception from `query.get()` (e.g., HTTP `500`/`502`/`503`/`504`, HTTP `429` rate limits, or connection timeouts) triggers exponential backoff:
     $$\text{delay} = 5.0 \times 2^{(\text{attempt} - 1)} + \text{Uniform}(0, 1)\text{ s}$$
     across `CMR_RETRIES = 4` attempts (up to ~40 seconds of sleep per failed day query), raising `CMRServerUnreachable` if all attempts fail.
2. **Granule Download Stalls & Failures (`VCD43NRT/VIIRS.py`):**
   * `VIIRS.download_granules()` invokes `earthaccess.download([granule], local_path=...)` with no explicit socket timeout override and `threads` left at `earthaccess`'s default.
   * When LP DAAC Cloud or URS throttles/drops connections under load, `earthaccess.download()` either blocks waiting on socket reads (causing workers to appear frozen) or returns an `Exception` / truncated `.h5` file (caught by `_validate_hdf5_file()`).
   * `download_granules()` retries up to `RETRIES = 6` times before raising `DownloadFailed`.

---

## 3. Codebase Root Causes of Connection Churn

### 3.1 Sequential Day-by-Day Loop in `BRDF_parameters()`
In `VCD43NRT/VCD43NRT.py` (lines 480–547), `BRDF_parameters()` iterates through `[date_UTC - 16 days .. date_UTC]` one day at a time:
* Calls `self.VNP09GA(processing_date, tile)` inside the loop.
* Each call executes `VIIRS.search()` $\rightarrow$ `VIIRS_CMR_query()` (1 HTTP GET to CMR) followed immediately by `VIIRS.download_granules([granule])` (1 `earthaccess.download()` session for 1 file).
* In `fallback_mode=True`, each missing day triggers up to 3 sequential CMR queries (`SNPP`, `JPSS1`, `JPSS2`).
* **Total network overhead per tile/date:** Up to **18–52 CMR HTTP requests** and **17 separate `earthaccess.download()` invocations** (when all 11 bands are processed, staged `.tif` files prevent re-downloading on bands 2–11, but the initial band pays the full unbatched network penalty, and concurrent workers processing adjacent dates/tiles overlap on the same 17-day windows).

### 3.2 Concurrency Amplification Across Workers
* With **100 concurrent workflow workers** running simultaneously:
  * Each worker invoking `earthaccess.download()` opens multiple parallel HTTP connections (up to `earthaccess`'s default thread pool size) to `urs.earthdata.nasa.gov` and `data.lpdaac.earthdatacloud.nasa.gov`.
  * Effective concurrent connection count to LP DAAC / URS can easily reach **300–800 simultaneous connections**, exceeding per-account or per-IP connection/rate ceilings (~100 concurrent connections) and causing global queueing/stalls across all active jobs.

---

## 4. Recommendations

### 4.1 Immediate Operational / CMR Coordination
1. **Provide CMR Ops (`Isaac Allison`) & LP DAAC (`Matt Martens`) with:**
   * The exact endpoint (`https://cmr.earthdata.nasa.gov/search/granules.umm_json`), collection concept IDs (`C2631841556-LPCLOUD`, `C2631841524-LPCLOUD`, `VJ209GA`), and Earthdata account (`jpldatabot`).
   * Confirmation of whether the ~100 concurrent connection ceiling is enforced at `urs.earthdata.nasa.gov` (OAuth token/redirect rate limit) or `data.lpdaac.earthdatacloud.nasa.gov` (NGAP/CloudFront egress limit).
2. **Throttle Concurrent Download Tasks at the Workflow Scheduler Level:**
   * Cap concurrent download-capable tasks (or use a shared semaphore/pool) below the ~100 connection threshold while reprocessing Campaign 3.

### 4.2 Code Improvements in `VCD43NRT`
1. **Batch the 17-Day Window in `BRDF_parameters()`:**
   * Issue **one** range query (`start_date` to `end_date`, `tile=tile`) via `_search_with_fallback()`, populate `self._granules` via `add_granules()`, and pass all missing granules for the 17-day window to a **single** `download_granules(granules)` call. This reduces CMR queries per tile/date by **~17×** and consolidates `earthaccess.download()` session setup.
2. **Add a Descriptive `Client-Id` Header & Configurable Download Threads:**
   * Pass a `Client-Id` header (e.g., `JPL-VCD43NRT`) in CMR requests so CMR Operations can distinguish `VCD43NRT` traffic in logs, and expose `threads=1` or `2` in `earthaccess.download()` when running inside multi-worker batch pipelines so `N` workers map predictably to `N` connections.
3. **Cross-Worker Download Locking:**
   * Guard shared `VIIRS_download` target paths with `SoftFileLock` (similar to `VCD43NRT` granule promotion) so overlapping 17-day windows across adjacent dates (`t` and `t+1` share 16 of 17 days) do not race to download the same `.h5` file concurrently.