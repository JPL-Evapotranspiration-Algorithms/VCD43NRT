#!/usr/bin/env fish
# Apply v1.7.0 hardening helpers and test stubs, then run Rust + Python tests.
# Usage:
#   fish scripts/apply_code_fixes.fish --dry-run
#   fish scripts/apply_code_fixes.fish

set -l dry_run 0
if contains -- --dry-run $argv
    set dry_run 1
end

set -l zip_path "$HOME/Downloads/VCD43NRT-v1.7.0-code-fixes-v5.zip"
set -l tmp_dir (mktemp -d)
or exit 1

unzip -q "$zip_path" -d "$tmp_dir"
or begin
    rm -rf "$tmp_dir"
    exit 1
end

if test $dry_run -eq 1
    echo "[dry-run] would copy VCD43NRT/_v1_7_0_hardening.py and tests/test_cache_and_concurrency_stubs.py"
    rm -rf "$tmp_dir"
    exit 0
end

mkdir -p VCD43NRT tests
and cp "$tmp_dir/VCD43NRT/_v1_7_0_hardening.py" "VCD43NRT/_v1_7_0_hardening.py"
and cp "$tmp_dir/tests/test_cache_and_concurrency_stubs.py" "tests/test_cache_and_concurrency_stubs.py"
set -l copy_status $status

rm -rf "$tmp_dir"
if test $copy_status -ne 0
    exit $copy_status
end

git status --short
and cargo test --locked --manifest-path rust/Cargo.toml
and env SKIP_EARTHDATA_LOGIN=true PYTHONPATH=. pytest -vv -p no:warnings
