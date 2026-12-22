#!/usr/bin/env fish
# Apply v6 runtime hardening updates across VCD43NRT modules and run tests.

set -l zip_path "$HOME/Downloads/VCD43NRT-v1.7.0-full-code-fixes-v6.zip"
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
