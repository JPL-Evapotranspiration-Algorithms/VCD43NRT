#!/usr/bin/env fish
# Apply v1.7.0 hardening helpers and test stubs from a self-contained zip bundle.
# Usage:
#   fish scripts/apply_code_fixes.fish --zip /path/to/bundle.zip --dry-run
#   VCD43NRT_FIXES_ZIP=/path/to/bundle.zip fish scripts/apply_code_fixes.fish

set -l dry_run 0
set -l zip_path ""
if set -q VCD43NRT_FIXES_ZIP
    set zip_path "$VCD43NRT_FIXES_ZIP"
end

set -l i 1
while test $i -le (count $argv)
    switch $argv[$i]
        case --dry-run
            set dry_run 1
        case --zip
            set i (math $i + 1)
            if test $i -le (count $argv)
                set zip_path $argv[$i]
            end
    end
    set i (math $i + 1)
end

if test -z "$zip_path"
    echo "Error: specify --zip <path> or set VCD43NRT_FIXES_ZIP (external ~/Downloads defaults are no longer assumed)." >&2
    exit 2
end

if not test -f "$zip_path"
    echo "Error: zip bundle not found: $zip_path" >&2
    exit 1
end

set -l tmp_dir (mktemp -d)
or exit 1

unzip -q "$zip_path" -d "$tmp_dir"
or begin
    rm -rf "$tmp_dir"
    exit 1
end

if test $dry_run -eq 1
    echo "[dry-run] would copy VCD43NRT/_v1_7_0_hardening.py and tests/test_cache_and_concurrency_stubs.py from $zip_path"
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
