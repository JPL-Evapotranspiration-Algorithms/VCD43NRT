# VCD43NRT Diagnostic Report & v1.7.0 Development Plan

**Repository:** JPL-Evapotranspiration-Algorithms/VCD43NRT
**Branch:** performance_improvements (pushed to upstream/performance_improvements)
**Version:** 1.7.0 (December 2026)

## Backlog Status (#18-#23)
- #22: Closed under code-and-unit-test criteria.
- #23: Retargeted to package wiring and unit test suite verification.
- #19: Harden Raster.open() fast-path cache hits and align get_albedo() previews.
- #21: Verify JPSS2 (VJ209GA) concept-ID precedence.
- #20: Add explicit socket-timeout / error-type diagnostics in VIIRS.download_granules().
- #18: Add opt-in cross-process CMR concurrency quota and narrow SoftFileLock lifetimes.

## Verification Baseline
- Rust: cargo test --locked --manifest-path rust/Cargo.toml (5 passed)
- Python: SKIP_EARTHDATA_LOGIN=true PYTHONPATH=. pytest -vv -p no:warnings (66 passed)
