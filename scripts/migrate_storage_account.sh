#!/usr/bin/env bash
# Migrate a Function App's storage to a new storage account (new name and/or region).
# Run in Azure Cloud Shell (bash). Idempotent: safe to re-run after a failure.
#
# Usage:
#   ./migrate_storage_account.sh -g <rg> -a <app> -o <oldAccount> -n <newAccount> \
#       [-l centralindia] [-s dev] [-c "broker-tokens candle-cache scheduler-state"] \
#       [--cutover] [--verify] [--delete-old]
#
# Phases (run in order, each is separate so you control when the app is touched):
#   (default)      create new account + copy data + compare counts  (no app impact)
#   --cutover      switch MARKET_STORAGE_CONNECTION / AzureWebJobsStorage on prod and slot
#   --verify       check run-from-package target, app state, functions, old-account egress
#   --delete-old   delete the old account (only after verify passes and 2-3 normal days)
set -euo pipefail

LOC=centralindia
SLOT=dev
CONTAINERS="broker-tokens candle-cache scheduler-state"
PHASE=copy
RG=""; APP=""; OLD=""; NEW=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -g) RG="$2"; shift 2;;
    -a) APP="$2"; shift 2;;
    -o) OLD="$2"; shift 2;;
    -n) NEW="$2"; shift 2;;
    -l) LOC="$2"; shift 2;;
    -s) SLOT="$2"; shift 2;;
    -c) CONTAINERS="$2"; shift 2;;
    --cutover) PHASE=cutover; shift;;
    --verify) PHASE=verify; shift;;
    --delete-old) PHASE=delete; shift;;
    *) echo "Unknown arg: $1"; exit 2;;
  esac
done
for v in RG APP OLD NEW; do [[ -n "${!v}" ]] || { echo "Missing -${v}"; exit 2; }; done

FAIL=0
ok()   { echo "[ OK ] $*"; }
bad()  { echo "[FAIL] $*"; FAIL=1; }
info() { echo "[ .. ] $*"; }

targets() { echo ""; [[ -n "$SLOT" ]] && echo "--slot $SLOT"; }
app_setting() { # $1 = slot args, $2 = setting name
  az functionapp config appsettings list -n "$APP" -g "$RG" $1 -o json 2>/dev/null |
    python3 -c "import sys,json; n='$2'; print(next((x['value'] for x in json.load(sys.stdin) if x['name']==n),''))"
}
count() { az storage blob list --account-name "$1" --account-key "$2" -c "$3" --query "length(@)" -o tsv; }

case "$PHASE" in
copy)
  info "Settings that reference $OLD (prod + slot):"
  while read -r t; do
    az functionapp config appsettings list -n "$APP" -g "$RG" $t -o json 2>/dev/null |
      python3 -c "import sys,json; [print('   ',x['name']) for x in json.load(sys.stdin) if '$OLD' in x['value']]"
  done < <(targets)

  if az storage account show -n "$NEW" -g "$RG" >/dev/null 2>&1; then
    info "$NEW already exists, reusing"
  else
    az storage account create -n "$NEW" -g "$RG" -l "$LOC" --sku Standard_LRS --kind StorageV2 \
      --access-tier Hot --min-tls-version TLS1_2 --allow-blob-public-access false -o none
    ok "created $NEW in $LOC"
  fi
  LOC_ACTUAL=$(az storage account show -n "$NEW" -g "$RG" --query location -o tsv)
  [[ "$LOC_ACTUAL" == "$LOC" ]] && ok "region is $LOC" || bad "region is $LOC_ACTUAL, expected $LOC"

  OLDKEY=$(az storage account keys list -n "$OLD" -g "$RG" --query "[0].value" -o tsv)
  NEWKEY=$(az storage account keys list -n "$NEW" -g "$RG" --query "[0].value" -o tsv)
  EXP=$(date -u -d "+2 hours" +%Y-%m-%dT%H:%MZ)
  SAS=$(az storage account generate-sas --account-name "$OLD" --account-key "$OLDKEY" \
        --services b --resource-types sco --permissions rl --expiry "$EXP" -o tsv)

  for c in $CONTAINERS; do
    az storage container create -n "$c" --account-name "$NEW" --account-key "$NEWKEY" -o none
    az storage blob copy start-batch --account-name "$NEW" --account-key "$NEWKEY" \
      --destination-container "$c" --source-account-name "$OLD" --source-container "$c" \
      --source-sas "$SAS" -o none
  done

  info "Waiting for copies (max ~10 min)..."
  for i in $(seq 1 30); do
    PENDING=0
    for c in $CONTAINERS; do
      P=$(az storage blob list --account-name "$NEW" --account-key "$NEWKEY" -c "$c" \
          --query "length([?properties.copy.status=='pending'])" -o tsv)
      PENDING=$((PENDING + P))
    done
    [[ "$PENDING" -eq 0 ]] && break
    sleep 20
  done

  for c in $CONTAINERS; do
    O=$(count "$OLD" "$OLDKEY" "$c"); N=$(count "$NEW" "$NEWKEY" "$c")
    [[ "$O" == "$N" ]] && ok "$c: $O blobs copied" || bad "$c: old=$O new=$N"
  done
  [[ $FAIL -eq 0 ]] && info "Next: re-run with --cutover" || info "Fix the failures, then re-run (idempotent)"
  ;;

cutover)
  CS=$(az storage account show-connection-string -n "$NEW" -g "$RG" --query connectionString -o tsv)
  while read -r t; do
    az functionapp config appsettings set -n "$APP" -g "$RG" $t \
      --settings MARKET_STORAGE_CONNECTION="$CS" AzureWebJobsStorage="$CS" -o none
    ok "switched settings (${t:-prod})"
  done < <(targets)
  info "Next: run the dev-slot and prod deploy pipelines (re-points WEBSITE_RUN_FROM_PACKAGE), then --verify"
  ;;

verify)
  while read -r t; do
    L="${t:-prod}"
    for s in MARKET_STORAGE_CONNECTION AzureWebJobsStorage; do
      V=$(app_setting "$t" "$s")
      [[ "$V" == *"AccountName=$NEW;"* ]] && ok "$L $s -> $NEW" || bad "$L $s does not point to $NEW"
    done
    HOST=$(app_setting "$t" WEBSITE_RUN_FROM_PACKAGE | python3 -c "import sys; v=sys.stdin.read().strip(); print(v.split('?')[0].split('/')[2] if v.startswith('http') else v)")
    [[ "$HOST" == "$NEW.blob.core.windows.net" ]] && ok "$L run-from-package -> $NEW" \
      || bad "$L run-from-package is '$HOST' (run the deploy pipeline)"
  done < <(targets)

  STATE=$(az functionapp show -n "$APP" -g "$RG" --query state -o tsv)
  [[ "$STATE" == "Running" ]] && ok "app state Running" || bad "app state $STATE"
  FN=$(az functionapp function list -n "$APP" -g "$RG" --query "length(@)" -o tsv)
  [[ "$FN" -gt 0 ]] && ok "$FN functions loaded" || bad "no functions loaded"

  OLDID=$(az storage account show -n "$OLD" -g "$RG" --query id -o tsv 2>/dev/null || true)
  if [[ -n "$OLDID" ]]; then
    info "Old account Egress per day (last 3d) - should trend to ~0:"
    az monitor metrics list --resource "$OLDID/blobServices/default" --metric Egress \
      --interval P1D --aggregation Total --offset 3d -o table || true
  fi
  [[ $FAIL -eq 0 ]] && info "All checks passed. After 2-3 normal trading days: --delete-old"
  ;;

delete)
  read -r -p "Delete $OLD permanently? type the account name to confirm: " ANS
  [[ "$ANS" == "$OLD" ]] || { echo "Aborted"; exit 1; }
  az storage account delete -n "$OLD" -g "$RG" --yes
  ok "deleted $OLD"
  ;;
esac

exit $FAIL
