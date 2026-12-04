"""Register a locally reviewed source for scheduled Shorts, without uploading."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from app.services.registered_media import register_media


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--title", required=True)
    parser.add_argument("--subject", required=True, action="append")
    parser.add_argument("--keyword", action="append", default=[])
    parser.add_argument("--source", required=True)
    parser.add_argument("--credit", required=True)
    parser.add_argument("--license", required=True)
    parser.add_argument("--license-url", default="")
    parser.add_argument("--opening", action="store_true", help="Verified real depiction of the exact subject")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("DATA_DIR", ROOT / "data")))
    args = parser.parse_args()
    try:
        result = register_media(
            args.data_dir, args.file, subjects=args.subject, keywords=args.keyword,
            title=args.title, source_url=args.source, credit=args.credit, license_name=args.license,
            license_url=args.license_url, opening=args.opening, ffprobe=args.ffprobe,
        )
    except (ValueError, OSError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Registration failed: {type(exc).__name__}\n")
    print(f"Registered {result['kind']}: {result['asset_id']}")


if __name__ == "__main__":
    main()
