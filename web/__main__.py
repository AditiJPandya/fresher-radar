"""Start the dashboard:

  python -m web              # your own data folder (JSEARCH_DATA_DIR), the jobs the CLI scraped
  python -m web --demo       # sample jobs; every visitor gets a private sample profile; touches none of your data
  python -m web --multi-user # your scraped jobs, one private profile per visitor
"""
import argparse
import logging
import os
from pathlib import Path

import uvicorn

from jsearch.config import ROOT, ConfigError, load_config
from web.app import create_app

SAMPLE_DIR = Path(__file__).resolve().parent / "sample"
DEMO_DIR = ROOT / "data" / "demo"  # inside the git-ignored data folder


def main() -> None:
    ap = argparse.ArgumentParser(description="fresher-radar web dashboard")
    ap.add_argument("--demo", action="store_true", help="use the bundled sample jobs; implies --multi-user")
    ap.add_argument("--multi-user", action="store_true", help="one private profile per visitor (cookie)")
    ap.add_argument("--secure-cookies", action="store_true", help="mark the visitor cookie HTTPS-only (use behind HTTPS)")
    ap.add_argument("--host", default="127.0.0.1", help="default 127.0.0.1: only this computer can open it")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if args.demo:
        os.environ["JSEARCH_DATA_DIR"] = str(DEMO_DIR)  # before load_config, so every path points at the demo folder
    try:
        cfg = load_config()
    except ConfigError as e:
        raise SystemExit(str(e)) from None
    data_dir: Path = cfg["env"]["data_dir"]
    data_dir.mkdir(parents=True, exist_ok=True)
    raw_path = SAMPLE_DIR / "raw_jobs.csv" if args.demo else cfg["paths"]["raw"]
    app = create_app(cfg, data_dir, raw_path, demo=args.demo, multi_user=args.demo or args.multi_user,
                     seed_profile=SAMPLE_DIR / "profile.yaml" if args.demo else None,
                     secure_cookies=args.secure_cookies)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
