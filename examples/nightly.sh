#!/usr/bin/env bash
# A scheduled script (cron, a CI schedule): check last night's file, keep the report, load only when it passed.
#
#   0 6 * * *  /opt/jobs/nightly.sh
#
# batchgate check exits with 0 when the batch passes, 1 when it is blocked, 2 when the check could not run
# (a file not found, a wrong option ...). The three are handled apart. Paths are examples: change them to yours.
set -u

DAY=$(date +%F)
BATCH="/data/incoming/invoices-$DAY.csv"
REPORTS="/data/reports"

batchgate check "$BATCH" -r /data/rules/invoices.json --ref stores=/data/stores.csv:store_id --day "$DAY" \
  --previous "/data/loaded/latest.csv" --report "$REPORTS/$DAY.json" --report "$REPORTS/$DAY.md"
code=$?

case $code in
  0)
    echo "batch of $DAY passed: loading it"
    cp "$BATCH" /data/loaded/latest.csv
    # your load step here
    ;;
  1)
    echo "batch of $DAY BLOCKED: not loaded; see $REPORTS/$DAY.md" >&2
    exit 1
    ;;
  *)
    echo "the check of $DAY could not run (exit $code): nothing loaded; see $REPORTS/$DAY.json" >&2
    exit 2
    ;;
esac
