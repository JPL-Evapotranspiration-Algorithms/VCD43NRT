#!/usr/bin/env python3
"""Example VCD43NRT workflow using the Rust backend and Earthdata credentials."""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import colored_logging as cl


def _import_vcd43nrt_class():
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from VCD43NRT.VCD43NRT import VCD43NRT
    return VCD43NRT


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tile", default="h08v05", help="MODLAND tile, e.g. h09v05")
    parser.add_argument(
        "--date",
        default=(date.today() - timedelta(days=1)).isoformat(),
        help="UTC date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--working-directory",
        default="~/data/VCD43NRT",
        help="Working/output directory",
    )
    parser.add_argument("--mission", default="SNPP", help="VIIRS mission: SNPP, JPSS1, or JPSS2")
    parser.add_argument("--mission-priority", default=None, help="Comma-separated fallback order")
    parser.add_argument("--fallback-mode", action="store_true", help="Enable mission fallback")
    parser.add_argument("--diagnostics", action="store_true", help="Write diagnostic layers")
    return parser


def main(argv: list[str] | None = None) -> int:
    cl.configure()
    args = build_parser().parse_args(argv)
    VCD43NRT = _import_vcd43nrt_class()

    processor = VCD43NRT(
        working_directory=args.working_directory,
        mission=args.mission,
        mission_priority=args.mission_priority,
        fallback_mode=args.fallback_mode,
    )
    granule = processor.VCD43NRT(
        date_UTC=args.date,
        tile=args.tile,
        diagnostics=args.diagnostics,
    )
    print(f"Generated granule: {granule.granule_ID} -> {granule.directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
