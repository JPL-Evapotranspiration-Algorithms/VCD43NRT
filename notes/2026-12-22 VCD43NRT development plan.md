# VCD43NRT Diagnostic Report & `v1.7.0` Development Plan

**Context:** ECOSTRESS Collection 3 High-Concurrency Scaling & Cross-Package I&T Readiness (Issues `#14` and `#16` closed; follow-up issues `#18`–`#23` opened)
**Repository:** `JPL-Evapotranspiration-Algorithms/VCD43NRT`
**Branch / Baseline:** `performance_improvements` (`59f7e5c`, pushed to `upstream/performance_improvements`; working tree clean)
**Current Baseline Version:** `v1.6.0` (2026-11-17)
**Target Release:** `v1.7.0` (December 2026 — Wave 1 implementation & local verification complete; pending tag/release & I&T parity soak)

---

## 1. Executive Summary

Issues `#14` and `#16` are closed ahead of I&T, and follow-up issues `#18`–`#23` are tracked on GitHub to cover remaining scaling, cache-integrity, packaging, and release-verification items. Wave 1 scaling changes on `performance_improvements` (`59f7e5c`) are pushed to `upstream/performance_improvements`, with all 66 Python unit tests and 5 Rust unit tests passing locally.

## 2. Issue Triage & Post-`v1.7.0` Backlog (`#18`–`#23`)

- `#14` (Closed): Granule promotion & staged raster races resolved.
- `#16` (Closed): CMR batching, `.cmr_cache/`, `Client-Id`, and `download_threads` shipped.
- `#23` (Open — Gate 1): Finalize `v1.7.0` docs commit/tag and record `11x` -> `14–16x` I&T parity results.
- `#19` (Open — Gate 2): Harden `Raster.open()` fast-path cache hits with quarantine/recompute guards and align albedo previews.
- `#21` (Open — Gate 2): Evaluate default CMR concept ID for `JPSS2` (`VJ209GA`) in `VIIRS_MISSIONS`.
- `#22` (Open — Gate 2): Clean up legacy paths/docstrings in `examples/` and review CI branch triggers.
- `#20` (Open — Gate 3): Add explicit socket timeout handling and download-side attribution visibility in `VIIRS.download_granules()`.
- `#18` (Open — Gate 3): Add optional cross-process CMR concurrency quota and narrow `SoftFileLock` scope in `download_granules()`.

## 3. Verification Checklist

- Native Rust Unit Tests: `cargo test --locked --manifest-path rust/Cargo.toml` — 5 passed
- Local `VCD43NRT` Suite: `make install` + `make test` — 66 passed
- Git Sync: `performance_improvements` at `59f7e5c` pushed to `upstream/performance_improvements`
