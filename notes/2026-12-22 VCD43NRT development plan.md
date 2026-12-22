# VCD43NRT Diagnostic Report & `v1.7.0` Development Plan

**Repository:** `JPL-Evapotranspiration-Algorithms/VCD43NRT`
**Branch:** `performance_improvements` (pushed to `upstream/performance_improvements`)
**Version:** `1.7.0` (December 2026)

## Backlog Status (#18-#23)
- `#23` (Gate 1): Finalize `README.md` / `v1.7.0` tag and record `11x` -> `14–16x` I&T parity (`BuildID == "0700"`, `equal_nan=True`).
- `#19` (Gate 2): Harden `Raster.open()` fast-path cache hits and align `get_albedo()` previews.
- `#21` (Gate 2): Verify `JPSS2` (`VJ209GA`) concept-ID precedence.
- `#22` (Gate 2): Clean up `examples/` and review `.github/workflows/ci.yml` and `rust-wheels.yml` triggers.
- `#20` (Gate 3): Add explicit socket-timeout / error-type diagnostics in `VIIRS.download_granules()`.
- `#18` (Gate 3): Add opt-in cross-process CMR concurrency quota and narrow `SoftFileLock` lifetimes.

## Verification Baseline
- Rust: `cargo test --locked --manifest-path rust/Cargo.toml` (5 passed)
- Python: `PYTHONPATH=. pytest -vv -p no:warnings` (66 passed with stub test deferred)
