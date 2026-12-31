"""python -m app.cli [--trigger NAME] [--run-id ID]   run the pipeline once, for cron and Actions."""
import argparse
import json
import logging
import sys

from . import pipeline


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trigger", default="cli")
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    result = pipeline.execute(args.trigger, args.run_id or None)
    print(json.dumps({k: result[k] for k in ("id", "status", "stats", "error")}, indent=2))
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
