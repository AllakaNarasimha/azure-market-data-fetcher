# local_runner

Runs the function app's timer jobs on your machine against the real Fyers API, so you
can implement and verify locally, then deploy the unchanged `function_app.py`.

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py daily    # history + option chain prefetch
.\.venv\Scripts\python.exe local_runner\run_local.py chain    # option-chain fetcher (all batches, one minute)
.\.venv\Scripts\python.exe local_runner\run_local.py all
.\.venv\Scripts\python.exe local_runner\run_local.py backup
```

- `run_local.py` imports `function_app` and calls the same functions the Azure timers call.
- Runs with `TEST_MODE=true` by default (use `--prod` to turn it off). Output goes to
  `test_mode_data/market_data_cache/...`. Blob upload is off because `WEBSITE_SITE_NAME` is cleared.
- Settings come from `local.settings.json` (`//` comment lines are fine); variables already set in
  the shell win.
- `chain` only collects during market hours on a trading day (the `LiveScheduler` check applies
  in test mode too); outside them it logs "Collection window closed" and exits.
- If a proxy causes SSL certificate errors: `pip install truststore` in the venv.
