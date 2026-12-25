"""Install pinned identity/PAD detector models; device requests never download models."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/device/cv/code"))
from model_manifest import MODELS, PAD_DETECTOR_MODELS, install_model_files, verify_model_files

ALL_MODELS = {**MODELS, **PAD_DETECTOR_MODELS}


def prepare(directory):
    install_model_files(directory, ALL_MODELS, repair_permissions=True)
    verify_model_files(directory, ALL_MODELS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=Path(__file__).resolve().parent / "device/models"
    )
    parser.add_argument(
        "--download", action="store_true", help="Explicitly download missing pinned files"
    )
    args = parser.parse_args()
    try:
        if args.download:
            prepare(args.directory)
        else:
            verify_model_files(args.directory, ALL_MODELS)
        print("Pinned identity and PAD detector models verified.")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Model preparation failed: {exc}\n")
