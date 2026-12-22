# Changelog

## [1.7.0] - 2026-12-22
### Added
- Batched 17-day CMR queries and granule downloads.
- TTL-bounded `.cmr_cache/` disk caching with `Client-Id` attribution.
- HDF5 validation and quarantine on cache hits.
- Native Rust unit tests in `rust/src/lib.rs`.

### Planned Follow-Ups (#18-#23)
- Opt-in cross-process CMR concurrency quota and narrower `SoftFileLock` scope (#18).
- Quarantine/recompute guards on `Raster.open()` fast paths and `get_albedo()` preview parity (#19).
- Timeout vs. HDF5-validation diagnostics in `VIIRS.download_granules()` (#20).
- `JPSS2` (`VJ209GA`) concept-ID verification (#21).
- Examples and CI trigger hygiene (#22).
- `v1.7.0` tag and `11x` -> `14–16x` I&T parity soak (#23).
