#!/usr/bin/env fish
# Apply v6 runtime hardening updates from a user-supplied zip bundle.
# Usage:
#   fish scripts/apply_v6_fixes.fish --zip /path/to/bundle.zip
#   VCD43NRT_V6_ZIP=/path/to/bundle.zip fish scripts/apply_v6_fixes.fish

set -l zip_path ""
if set -q VCD43NRT_V6_ZIP
    set zip_path "$VCD43NRT_V6_ZIP"
end

set -l i 1
while test $i -le (count $argv)
    switch $argv[$i]
        case --zip
            set i (math $i + 1)
            if test $i -le (count $argv)
                set zip_path $argv[$i]
            end
    end
    set i (math $i + 1)
end

if test -z "$zip_path"
    echo "Error: specify --zip <path> or set VCD43NRT_V6_ZIP (external ~/Downloads defaults are no longer assumed)." >&2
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

for rel in VCD43NRT/constants.py VCD43NRT/VIIRS_missions.py VCD43NRT/VIIRS_query.py VCD43NRT/VIIRS_granule.py
    mkdir -p (dirname "$rel")
    and cp "$tmp_dir/$rel" "$rel"
    or begin
        rm -rf "$tmp_dir"
        exit 1
    end
end

rm -rf "$tmp_dir"
git status --short
and cargo test --locked --manifest-path rust/Cargo.toml
and env SKIP_EARTHDATA_LOGIN=true PYTHONPATH=. pytest -vv -p no:warnings
