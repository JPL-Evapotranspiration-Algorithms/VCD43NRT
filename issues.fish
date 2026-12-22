#!/usr/bin/env fish
# Sync GitHub issues #18-#23 for VCD43NRT under code-and-unit-test success criteria.
# Usage:
#   fish scripts/sync_issues_v1_7_0.fish --dry-run
#   fish scripts/sync_issues_v1_7_0.fish

set -l dry_run 0
if contains -- --dry-run $argv
    set dry_run 1
end

if not command -q gh
    echo "error: gh CLI not found in PATH" >&2
    exit 1
end

set -l tmp_dir (mktemp -d)
or exit 1

function cleanup --inherit-variable tmp_dir
    rm -rf "$tmp_dir"
end

function apply_issue_body --inherit-variable dry_run --inherit-variable tmp_dir
    set -l issue_num $argv[1]
    set -l title $argv[2]
    set -l body_file "$tmp_dir/issue_$issue_num.md"

    if test $dry_run -eq 1
        echo "[dry-run] gh issue edit $issue_num --title \"$title\" --body-file $body_file"
        cat "$body_file"
        echo "---"
        return 0
    end

    gh issue edit $issue_num --title "$title" --body-file "$body_file"
end

function close_issue --inherit-variable dry_run --inherit-variable tmp_dir
    set -l issue_num $argv[1]
    set -l comment_file "$tmp_dir/close_$issue_num.md"
    set -l comment_text (string collect < "$comment_file")

    if test $dry_run -eq 1
        echo "[dry-run] gh issue close $issue_num --reason completed --comment \"$comment_text\""
        echo "---"
        return 0
    end

    gh issue close $issue_num --reason completed --comment "$comment_text"
end

# #22: Examples are already cleaned up and Rust/Python unit tests pass -> close.
printf '%s\n' \
    'Examples (`examples/compare_outputs.py` and `examples/example_VCD43NRT.py`) no longer carry hardcoded legacy paths or Julia setup notes, and the Rust (5) and Python (66) unit tests pass. Closing under code-and-unit-test criteria.' \
    > "$tmp_dir/close_22.md"
close_issue 22
or begin
    cleanup
    exit 1
end

# #18: Cross-process CMR quota + SoftFileLock scoping (code + unit tests only).
printf '%s\n' \
    '## Scope (Code & Unit Tests Only)' \
    '- Add an opt-in, env-backed cross-process CMR concurrency quota in `VCD43NRT/constants.py` and `VCD43NRT/VIIRS_query.py` with stale-lease recovery and safe standalone defaults.' \
    '- Narrow `SoftFileLock` lifetimes in `VCD43NRT/VIIRS.py` around validation/quarantine/promotion instead of holding all batch locks across retries in one `ExitStack`.' \
    '' \
    '## Acceptance Criteria' \
    '- Unit tests in `tests/test_viirs_query.py` and `tests/test_concurrency_and_downloads.py` pass for default behavior, quota enforcement, stale-lease recovery, and overlapping 17-day batches.' \
    '- `cargo test --locked --manifest-path rust/Cargo.toml` and `pytest` pass.' \
    > "$tmp_dir/issue_18.md"
apply_issue_body 18 \
    "Add optional cross-process CMR concurrency quota and scope SoftFileLock in download_granules()"
or begin
    cleanup
    exit 1
end

# #19: Fast-path Raster.open() guards + get_albedo() preview parity (code + unit tests only).
printf '%s\n' \
    '## Scope (Code & Unit Tests Only)' \
    '- Add and export `open_validated_raster` in `VCD43NRT/VIIRS_granule.py` and guard fast-path `Raster.open()` calls in `get_NDVI()`, `get_albedo()`, and `VCD43NRT` mosaic lookups (`NDVI()`, `albedo()`).' \
    '- Align `get_albedo()` preview generation with `get_NDVI()` when `save_preview=True`.' \
    '' \
    '## Acceptance Criteria' \
    '- Unit tests (including `tests/test_cache_and_concurrency_stubs.py` and granule/mosaic corruption tests) verify corrupt cached `NDVI` and `albedo` files are quarantined/removed and recomputed.' \
    '- `cargo test --locked --manifest-path rust/Cargo.toml` and `pytest` pass.' \
    > "$tmp_dir/issue_19.md"
apply_issue_body 19 \
    "Harden Raster.open() fast-path cache hits with quarantine/recompute guards and align albedo previews"
or begin
    cleanup
    exit 1
end

# #20: Socket timeouts & download diagnostics (code + unit tests only).
printf '%s\n' \
    '## Scope (Code & Unit Tests Only)' \
    '- Wire explicit timeout/session controls where supported in `VIIRS._call_earthaccess_download()` while keeping the `threads` `TypeError` fallback.' \
    '- Classify and log timeout vs. HDF5-validation errors during retries and keep temp-directory cleanup intact on failure.' \
    '' \
    '## Acceptance Criteria' \
    '- Unit tests in `tests/test_concurrency_and_downloads.py` cover timeout/error classification, retry diagnostics, and empty `tmp/` cleanup.' \
    '- `cargo test --locked --manifest-path rust/Cargo.toml` and `pytest` pass.' \
    > "$tmp_dir/issue_20.md"
apply_issue_body 20 \
    "Add explicit socket timeout handling and download-side attribution visibility in VIIRS.download_granules()"
or begin
    cleanup
    exit 1
end

# #21: JPSS2 (VJ209GA) concept-ID resolution (code + unit tests only).
printf '%s\n' \
    '## Scope (Code & Unit Tests Only)' \
    '- Update `VIIRS_MISSIONS["JPSS2"]` / concept-ID resolution in `VCD43NRT/VIIRS_missions.py` while preserving `VCD43NRT_VJ209GA_CONCEPT_ID` overrides.' \
    '' \
    '## Acceptance Criteria' \
    '- Unit tests in `tests/test_vnp09ga_missions.py` and `tests/test_viirs_query.py` pass for both env-overridden and default/fallback `JPSS2` resolution.' \
    '- `cargo test --locked --manifest-path rust/Cargo.toml` and `pytest` pass.' \
    > "$tmp_dir/issue_21.md"
apply_issue_body 21 \
    "Evaluate default CMR concept ID for JPSS2 (VJ209GA) in VIIRS_MISSIONS"
or begin
    cleanup
    exit 1
end

# #23: Retargeted to code + unit-test verification only (docs/tags/containers/I&T removed).
printf '%s\n' \
    '## Scope (Code & Unit Tests Only)' \
    '- Verify package version/import wiring (`1.7.0`), Rust solver bindings, and unit-test suite health without blocking on docs commits, git tags, container rebuilds, or live I&T soaks.' \
    '' \
    '## Acceptance Criteria' \
    '- `cargo test --locked --manifest-path rust/Cargo.toml` passes.' \
    '- `SKIP_EARTHDATA_LOGIN=true PYTHONPATH=. pytest -vv -p no:warnings` passes.' \
    > "$tmp_dir/issue_23.md"
apply_issue_body 23 \
    "Verify v1.7.0 package wiring and unit test suite"
or begin
    cleanup
    exit 1
end

cleanup