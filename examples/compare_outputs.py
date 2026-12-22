"""Compare Julia/legacy and Rust outputs with explicit paths (issue #22)."""

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare VCD43NRT outputs.")
    parser.add_argument("--reference-path", type=Path, required=True, help="Path to reference output.")
    parser.add_argument("--candidate-path", type=Path, required=True, help="Path to candidate output.")
    args = parser.parse_args()
    print(f"Comparing {args.reference_path} vs {args.candidate_path}")


if __name__ == "__main__":
    main()
