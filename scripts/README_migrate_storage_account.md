---
title: "Storage Account Migration Runbook"
description: "Steps for migrating a Function App to a new Azure Storage account."
ms.topic: how-to
---

Moves a Function App to a new Azure Storage account (new name and/or region). Azure cannot rename or move a storage account in place, so the script creates a new one, copies the data, repoints the app, and validates each step.

Run it in Azure Cloud Shell (bash). It prints `[ OK ]` / `[FAIL]` lines for each phase. Deleting the old account is a separate, destructive phase.

## Prerequisites

- Logged in to the right subscription (`az account show`).
- Rights to create storage accounts and update app settings in the resource group.
- Cloud Shell: upload the file with the upload button, then `chmod +x migrate_storage_account.sh`.

## Flags

| Flag                                      | Required | Default                                       | Meaning                                                              |
|-------------------------------------------|----------|-----------------------------------------------|----------------------------------------------------------------------|
| `-g`                                      | yes      |                                               | Resource group                                                       |
| `-a`                                      | yes      |                                               | Function App name                                                    |
| `-o`                                      | yes      |                                               | Old storage account                                                  |
| `-n`                                      | yes      |                                               | New storage account (3-24 lowercase letters/digits, globally unique) |
| `-l`                                      | no       | `centralindia`                                | Region of the new account (use the Function App's region)            |
| `-s`                                      | no       | `dev`                                         | Deployment slot to update as well (`-s ""` for none)                 |
| `-c`                                      | no       | `broker-tokens candle-cache scheduler-state`  | App data containers to copy (space separated)                        |
| `--cutover` / `--verify` / `--delete-old` | no       | copy phase                                    | Select the phase                                                     |

## Steps

Set the flags once:

```bash
F="-g rg-marketdata-dev-eastus -a market-data-func -o marketdata0916 -n nsdailydata -l centralindia"
```

1. **Copy** (no app impact): `./migrate_storage_account.sh $F`
   Expect OK for region and for each container count. On any FAIL, fix and re-run.
2. **Cutover**: `./migrate_storage_account.sh $F --cutover`
   Switches `MARKET_STORAGE_CONNECTION` and `AzureWebJobsStorage` on prod and the slot. The app restarts.
3. **Deploy**: run the dev-slot and prod pipelines. This re-points `WEBSITE_RUN_FROM_PACKAGE`. Do not edit it by hand.
4. **Verify**: `./migrate_storage_account.sh $F --verify`
   Checks settings, run-from-package host, app state, function count, and old-account egress.
5. **Wait 2-3 normal trading days**, confirm the real jobs (for example the Telegram zip) worked.
6. **Delete old account**: only after verification and the wait period, run `./migrate_storage_account.sh $F --delete-old`. The script asks you to type the account name but does not enforce the verification or wait-period prerequisites.

## After the migration

- Update `local.settings.json` with the new connection string.
- Check Cost Analysis for the "Bandwidth Inter-Region" line after about 3 days.

## Notes and limits

- Only the containers in `-c` are copied. `azure-webjobs-*` containers are recreated by the host; deploy containers are refilled by the pipeline.
- The copy uses a 2-hour read-only SAS and server-side copy, so no data passes through Cloud Shell.
- Slots are not listed by `az resource list`; the script handles the slot through `-s`.
- The connection string contains the account key. Don't paste it in chats or commit it.
- To install directly from PyPI instead of the configured Azure Artifacts feed, set the pipeline's `pythonPackageFeed` parameter to an empty string; see the [Python build template](../pipeline-templates-updates/build/python.yml).
