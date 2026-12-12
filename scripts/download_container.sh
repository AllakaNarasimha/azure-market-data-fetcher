#!/usr/bin/env bash
# Download a blob container as zip file(s) in Azure Cloud Shell.
# Splits into parts so it never exceeds the Cloud Shell disk (~5 GB home).
#
# Usage: ./download_container.sh <storageAccount> <container> [partSizeMB=1000] [--link] [--delete]
#   one part  -> <account>-<container>.zip
#   many      -> <account>-<container>-part-001.zip, -part-002.zip, ...
#   --link    also uploads the zips to container "downloads" and prints 24h download URLs
#             (use this when a file is too big for the Cloud Shell "Manage files" download)
#   --delete  ONLY cleans up (no download): removes ~/downloads/<account>-<container>*.zip and
#             the matching blobs in the "downloads" container. Nothing is deleted without it.
# Output folder: ~/downloads   (persists in your Cloud Shell storage)
set -euo pipefail

ACC="${1:?storage account}"; CON="${2:?container}"; shift 2
PART_MB=1000; LINK=0; DELETE=0
for a in "$@"; do
  case "$a" in
    --link) LINK=1;;
    --delete) DELETE=1;;
    *[!0-9]*) echo "Unknown arg: $a"; exit 2;;
    *) PART_MB="$a";;
  esac
done

OUT=~/downloads; TMP=~/.dl_tmp
BASE="$ACC-$CON"
LIMIT=$((PART_MB * 1024 * 1024))

RG=$(az storage account list --query "[?name=='$ACC'].resourceGroup | [0]" -o tsv)
[[ -n "$RG" ]] || { echo "[FAIL] account $ACC not found in this subscription"; exit 1; }
export KEY=$(az storage account keys list -n "$ACC" -g "$RG" --query "[0].value" -o tsv)

if [[ $DELETE -eq 1 ]]; then
  rm -f "$OUT/$BASE.zip" "$OUT/$BASE"-part-*.zip "$OUT/$BASE-merge-instructions.txt"
  az storage blob delete-batch --account-name "$ACC" --account-key "$KEY" -s downloads --pattern "$BASE*" -o none 2>/dev/null || true
  echo "[ OK ] removed local zips and uploaded copies for $BASE"
  exit 0
fi

mkdir -p "$OUT"; rm -rf "$TMP"; mkdir -p "$TMP"
trap 'rm -rf "$TMP"' EXIT
export ACC CON

az storage blob list --account-name "$ACC" --account-key "$KEY" -c "$CON" \
  --query "[].[name,properties.contentLength]" -o tsv > "$TMP/list.tsv"
TOTAL=$(wc -l < "$TMP/list.tsv")
[[ "$TOTAL" -gt 0 ]] || { echo "[FAIL] container is empty"; exit 1; }
echo "[ .. ] $TOTAL blobs, $(awk -F'\t' '{s+=$2} END {printf "%.1f MB", s/1048576}' "$TMP/list.tsv"), part size $PART_MB MB"

dl_one() { az storage blob download --account-name "$ACC" --account-key "$KEY" -c "$CON" -n "$1" -f "$2/$1" --no-progress -o none; }
export -f dl_one

# Candle coverage report (candle_coverage.md), built from the candles/ partitions while they are downloaded.
cat > "$TMP/cov.py" <<'PY'
import datetime as dt, os, subprocess, sys, urllib.parse
from collections import defaultdict

OPEN, CLOSE, FULL = 9 * 60 + 15, 15 * 60 + 29, 375
IST = 19800
EPOCH = dt.date(1970, 1, 1)


def read_ts(path):
    import pyarrow.parquet as pq
    if os.path.isdir(os.path.join(path, "_delta_log")):
        try:
            from deltalake import DeltaTable
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "--user", "-q", "deltalake"], check=True)
            import importlib
            importlib.invalidate_caches()
            from deltalake import DeltaTable
        tbl = DeltaTable(path).to_pyarrow_table(columns=["timestamp"])
    else:
        tbl = pq.read_table(path, columns=["timestamp"])
    return {int(t) for t in tbl.column("timestamp").to_pylist() if t is not None}


def scan(root):
    found = set()
    for d, _, files in os.walk(root):
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/").split("/")
            if "part-0.parquet" in rel:
                i = rel.index("part-0.parquet")
                if i >= 4 and rel[i - 1].startswith("month="):
                    found.add("/".join(rel[: i + 1]))
    for p in sorted(found):
        comps = p.split("/")
        sym = urllib.parse.unquote(comps[-5].split("=", 1)[1])
        interval = comps[-4].split("=", 1)[1]
        ts = read_ts(os.path.join(root, p))
        if not ts:
            continue
        div = 1000 if max(ts) > 2e10 else 1
        days = {}
        for t in ts:
            s = t // div + IST
            day, minute = s // 86400, (s % 86400) // 60
            r = days.setdefault(day, [0, 0, None, None, minute, minute])
            r[0] += 1
            r[4], r[5] = min(r[4], minute), max(r[5], minute)
            if OPEN <= minute <= CLOSE:
                r[1] += 1
                r[2] = minute if r[2] is None else min(r[2], minute)
                r[3] = minute if r[3] is None else max(r[3], minute)
        for day, r in sorted(days.items()):
            date = (EPOCH + dt.timedelta(days=day)).isoformat()
            print("\t".join([sym, interval, date] + ["" if v is None else str(v) for v in r]))


def hhmm(m):
    return "-" if m is None else "%02d:%02d" % (m // 60, m % 60)


def report(rows_file, interval):
    data = defaultdict(dict)
    cal = set()
    for line in open(rows_file):
        c = line.rstrip("\n").split("\t")
        if c[1] != interval:
            continue
        tot, inm = int(c[3]), int(c[4])
        first = int(c[5]) if c[5] else None
        last = int(c[6]) if c[6] else None
        data[c[0]][c[2]] = (tot, inm, first, last, int(c[7]), int(c[8]))
        cal.add(c[2])
    if not cal:
        sys.exit("no candle rows for interval=" + interval)
    cal = sorted(cal)
    d0, d1 = cal[0], cal[-1]
    out = ["# %s-minute candle coverage per symbol" % interval, "",
           "Source: candle-cache blob container (candles/), interval=%s, times are IST. Market hours %s-%s (%d candles/day). "
           "Trading calendar = union of all dates seen across symbols (%d days: %s to %s)."
           % (interval, hhmm(OPEN), hhmm(CLOSE), FULL, len(cal), d0, d1), "",
           "| Symbol | Days with data | First day | Last day | Span (calendar days) | Total candles | Candles in market hours "
           "| Full days (%d) | Partial days | Calendar days with no data | Missing candles | Time range seen |" % FULL,
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    partial = []
    for sym in sorted(data):
        days = data[sym]
        ds = sorted(days)
        span = (dt.date.fromisoformat(ds[-1]) - dt.date.fromisoformat(ds[0])).days + 1
        full = sum(1 for d in ds if days[d][1] == FULL)
        missing = sum(FULL - (days[d][1] if d in days else 0) for d in cal)
        lo, hi = min(days[d][4] for d in ds), max(days[d][5] for d in ds)
        out.append("| %s | %d | %s | %s | %d | %d | %d | %d | %d | %d | %d | %s-%s |" % (
            sym, len(ds), ds[0], ds[-1], span, sum(days[d][0] for d in ds), sum(days[d][1] for d in ds),
            full, len(ds) - full, len(cal) - len(ds), missing, hhmm(lo), hhmm(hi)))
        for d in cal:
            r = days.get(d)
            inm = r[1] if r else 0
            if inm < FULL:
                partial.append("| %s | %s | %d | %d | %s | %s |" % (
                    sym, d, inm, FULL - inm, hhmm(r[2]) if r else "-", hhmm(r[3]) if r else "-"))
    out += ["", "## Days that are partial or missing", "",
            "| Symbol | Day | Candles | Missing | First | Last |", "|---|---|---|---|---|---|"] + partial
    print("\n".join(out))


if sys.argv[1] == "scan":
    scan(sys.argv[2])
else:
    report(sys.argv[2], sys.argv[3])
PY
COV=0
if grep -q 'candles/symbol=' "$TMP/list.tsv"; then
  if python3 -c "import pyarrow.parquet" 2>/dev/null || pip install --user -q pyarrow 2>/dev/null; then COV=1
  else echo "[WARN] pyarrow unavailable, skipping candle_coverage.md"; fi
fi
: > "$TMP/cov_rows.tsv"

PARTS=()
N=0; SIZE=0; PREV=""; : > "$TMP/batch.txt"

flush() {
  [[ -s "$TMP/batch.txt" ]] || return 0
  N=$((N + 1))
  local D="$TMP/part"; rm -rf "$D"; mkdir -p "$D"
  local Z; Z=$(printf "%s/%s-part-%03d.zip" "$OUT" "$BASE" "$N")
  echo "[ .. ] part $N: $(wc -l < "$TMP/batch.txt") blobs"
  tr '\n' '\0' < "$TMP/batch.txt" | xargs -0 -P 8 -I{} bash -c 'mkdir -p "$(dirname "$2/$1")"; dl_one "$1" "$2"' _ {} "$D"
  if [[ $COV -eq 1 ]]; then python3 "$TMP/cov.py" scan "$D" >> "$TMP/cov_rows.tsv" || COV=0; fi
  rm -f "$Z"; (cd "$D" && zip -rq "$Z" .)
  PARTS+=("$Z"); rm -rf "$D"
  : > "$TMP/batch.txt"; SIZE=0
}

while IFS=$'\t' read -r NAME LEN; do
  # Keep all blobs of one partition (e.g. a Delta folder) in the same part.
  KEY="$NAME"; [[ "$NAME" == *"/part-0.parquet"* ]] && KEY="${NAME%%/part-0.parquet*}"
  if [[ $SIZE -gt 0 && $((SIZE + LEN)) -gt $LIMIT && "$KEY" != "$PREV" ]]; then flush; fi
  PREV="$KEY"
  echo "$NAME" >> "$TMP/batch.txt"; SIZE=$((SIZE + LEN))
done < "$TMP/list.tsv"
flush

if [[ ${#PARTS[@]} -eq 1 ]]; then
  mv "${PARTS[0]}" "$OUT/$BASE.zip"; PARTS=("$OUT/$BASE.zip")
else
  rm -f "$OUT/$BASE.zip"
fi

FILES=0
for p in "${PARTS[@]}"; do FILES=$((FILES + $(unzip -Z1 "$p" | grep -vc '/$' || true))); done
if [[ "$FILES" -eq "$TOTAL" ]]; then echo "[ OK ] $FILES/$TOTAL files zipped"; else echo "[FAIL] zipped $FILES of $TOTAL files"; exit 1; fi
ls -lh "${PARTS[@]}"

# Extra files packed into the first zip (they extract next to the data).
EXTRA=1
COVMD="$TMP/candle_coverage.md"
if [[ $COV -eq 1 ]]; then
  if python3 "$TMP/cov.py" report "$TMP/cov_rows.tsv" "${COV_INTERVAL:-1}" > "$COVMD"; then
    zip -jq "${PARTS[0]}" "$COVMD"; EXTRA=2
    echo "[ OK ] candle_coverage.md added inside $(basename "${PARTS[0]}")"
  else
    echo "[WARN] could not build candle_coverage.md"
  fi
fi

# Merge instructions with the real file names, packed into the first zip so one download has everything.
GUIDE="$TMP/$BASE-merge-instructions.txt"
rm -f "$OUT/$BASE-merge-instructions.txt"
if [[ ${#PARTS[@]} -eq 1 ]]; then
  WIN="Expand-Archive .\\$BASE.zip -DestinationPath .\\$CON -Force; (Get-ChildItem .\\$CON -Recurse -File).Count"
  MAC="unzip -oq $BASE.zip -d $CON && find $CON -type f | wc -l"
else
  WIN="Get-ChildItem \"$BASE-part-*.zip\" | Sort-Object Name | ForEach-Object { Expand-Archive \$_.FullName -DestinationPath .\\$CON -Force }; (Get-ChildItem .\\$CON -Recurse -File).Count"
  MAC="mkdir -p $CON && for z in $BASE-part-*.zip; do unzip -oq \"\$z\" -d $CON; done; find $CON -type f | wc -l"
fi
cat > "$GUIDE" <<EOF
Merge/extract: $BASE  (${#PARTS[@]} zip file(s), $TOTAL data files)
The instructions file is inside the first zip. Put all the zip file(s) in one folder, open a terminal there and run:

Windows (PowerShell):
$WIN

Mac / Linux (Terminal):
$MAC

Each part is an independent zip; extracting all into the same folder merges them.
The printed file count must equal $((TOTAL + EXTRA)) ($TOTAL data files + $EXTRA extra file(s): this instructions file$([[ $EXTRA -eq 2 ]] && echo " and candle_coverage.md")).
EOF
zip -jq "${PARTS[0]}" "$GUIDE"
echo "[ OK ] merge instructions added inside $(basename "${PARTS[0]}")"
echo "----- merge commands (also inside the zip) -----"; sed -n '/^Windows/,/^Each part/p' "$GUIDE" | sed '$d'
if [[ $LINK -eq 1 ]]; then
  az storage container create -n downloads --account-name "$ACC" --account-key "$KEY" -o none
  EXP=$(date -u -d "+24 hours" +%Y-%m-%dT%H:%MZ)
  for p in "${PARTS[@]}"; do
    f=$(basename "$p")
    az storage blob upload --account-name "$ACC" --account-key "$KEY" -c downloads -n "$f" -f "$p" --overwrite --no-progress -o none
    SAS=$(az storage blob generate-sas --account-name "$ACC" --account-key "$KEY" -c downloads -n "$f" --permissions r --expiry "$EXP" -o tsv)
    echo "https://$ACC.blob.core.windows.net/downloads/$f?$SAS"
  done
  echo "[ .. ] Links valid 24h."
else
  echo "[ .. ] Cloud Shell > Manage files > Download > enter the path(s) under downloads/"
fi
echo "[ .. ] Files are kept. To clean up later: $0 $ACC $CON --delete"

# ---------------------------------------------------------------------------
# COMMANDS TO COPY (Cloud Shell)
# Download (files are kept in ~/downloads):
#   ~/bin/download_container.sh nsdailydata candle-cache
# Download with 24h links (for big files):
#   ~/bin/download_container.sh nsdailydata candle-cache 1000 --link
# Clean up the downloaded zips (run only after they are saved on your PC):
#   ~/bin/download_container.sh nsdailydata candle-cache --delete
# ---------------------------------------------------------------------------
