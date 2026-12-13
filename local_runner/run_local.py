"""Run the function app's timer jobs locally against the real Fyers API.

Imports the real `function_app` module and calls the same user functions the Azure
timers call (`daily_job`, `option_chain_fetcher`, `daily_market_backup`), so what you
verify here is what gets deployed.

    python local_runner/run_local.py daily            # history + option chain prefetch
    python local_runner/run_local.py chain            # one option-chain minute (all batches)
    python local_runner/run_local.py all              # daily, then chain
    python local_runner/run_local.py backup           # daily_market_backup

Defaults to TEST_MODE=true, so data lands in test_mode_data/market_data_cache.
Pass --prod to run without TEST_MODE. Any variable already set in the shell wins over
local.settings.json.
"""
import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)  # cache paths and local.settings.json are relative to the repo root
sys.path.insert(0, str(ROOT))

try:  # use the OS certificate store when a corporate proxy re-signs HTTPS
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass


def load_local_settings() -> None:
    """Load local.settings.json (which may contain // comment lines) into os.environ."""
    text = (ROOT / "local.settings.json").read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    for key, value in json.loads(text).get("Values", {}).items():
        os.environ.setdefault(key, str(value))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", choices=["daily", "chain", "all", "backup"])
    parser.add_argument("--prod", action="store_true", help="run without TEST_MODE")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_local_settings()
    os.environ.pop("WEBSITE_SITE_NAME", None)  # guarantees the local code path (no blob upload)
    os.environ["TEST_MODE"] = "false" if args.prod else "true"

    # Import after the environment is ready: app_settings reads it at import time.
    import function_app

    jobs = {
        "daily": ["daily_job"],
        "chain": ["option_chain_fetcher"],
        "all": ["daily_job", "option_chain_fetcher"],
        "backup": ["daily_market_backup"],
    }[args.job]

    for name in jobs:
        trigger = getattr(function_app, name, None)
        if trigger is None:
            logging.warning("%s is not registered with the current settings; skipping", name)
            continue
        logging.info("=== running %s ===", name)
        trigger._function.get_user_function()(None)  # the timer argument is unused by these jobs
    return 0


if __name__ == "__main__":
    sys.exit(main())
