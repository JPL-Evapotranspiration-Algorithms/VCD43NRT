# v1.7.0 Release Notes & Citation Additions (Draft)

## Highlights
- Batched 17-day CMR searches and downloads in BRDF_parameters().
- Shared TTL-bounded .cmr_cache/ with FileLock and Client-Id attribution.
- HDF5 cache-hit validation and quarantine for corrupt granules.
- Native Rust unit test coverage (5 tests passing) and 66 Python tests passing.

## Contributors & Citations
- Add BibTeX entry for VCD43NRT and Crystal Schaaf's BRDF/albedo publications.
- Verify and record LP DAAC V002 dataset DOIs (VNP09GA, VJ109GA, VJ209GA).

## Backlog & Status (#18-#23)
- #22: Closed under code-and-unit-test criteria.
- #18: Opt-in cross-process CMR concurrency quota and narrower SoftFileLock scope.
- #19: Quarantine/recompute guards on Raster.open() fast paths and get_albedo() preview parity.
- #20: Explicit socket-timeout / diagnostic logging in VIIRS.download_granules().
- #21: JPSS2 (VJ209GA) concept-ID verification.
- #23: Retargeted to v1.7.0 package wiring and unit test suite verification.
