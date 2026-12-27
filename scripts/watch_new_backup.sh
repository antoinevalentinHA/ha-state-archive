#!/bin/bash

# ---------------------------------------------------------------------------
# ha-state-archive — watcher
#
# Starts the pipeline when something new and stable is available:
#   - a backup in HSA_BACKUP_DIR, when this variable is set;
#   - otherwise a version in HSA_VERSIONS_DIR, for installations where another
#     tool performs the extraction and HSA_PIPELINE_SCRIPT only audits.
#
# Only names, sizes and dates are observed: the watcher needs no secret (I-2).
# ---------------------------------------------------------------------------

set -u

BASE_DIR="${HSA_BASE_DIR:-/opt/ha-state-archive}"
BACKUP_DIR="${HSA_BACKUP_DIR:-}"
VERSIONS_DIR="${HSA_VERSIONS_DIR:-$BASE_DIR/versions}"
RUNTIME_DIR="${HSA_RUNTIME_DIR:-$BASE_DIR/runtime}"
PIPELINE_SCRIPT="${HSA_PIPELINE_SCRIPT:-$BASE_DIR/scripts/run_pipeline.sh}"
STABILIZATION_DELAY="${HSA_STABILIZATION_DELAY:-60}"

LOCK_FILE="$RUNTIME_DIR/watch_new_backup.lock"
LOG_FILE="$RUNTIME_DIR/watch_new_backup.log"

if [ -n "$BACKUP_DIR" ]; then
  LAST_FILE="$RUNTIME_DIR/last_processed_backup.txt"
else
  LAST_FILE="$RUNTIME_DIR/last_processed_version.txt"
fi

mkdir -p "$RUNTIME_DIR"

log() {
  echo "[$(date '+%F %T')] $*" | tee -a "$LOG_FILE"
}

fail() {
  log "ERROR: $*"
  exit 1
}

# Identity of the most recent item: any later change makes it new again.
latest_item() {
  if [ -n "$BACKUP_DIR" ]; then
    find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f -name '*.tar' \
      -printf '%T@ %s %f\n' | LC_ALL=C sort -n | tail -1
  else
    find "$VERSIONS_DIR" -mindepth 1 -maxdepth 1 -type d \
      -name '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_*' \
      -printf '%f\n' | LC_ALL=C sort | tail -1
  fi
}

stability_marker() {
  if [ -n "$BACKUP_DIR" ]; then
    latest_item
  else
    du -s "$VERSIONS_DIR/$LATEST" | awk '{print $1}'
  fi
}

if [ -f "$LOCK_FILE" ]; then
  OLD_PID="$(cat "$LOCK_FILE" 2>/dev/null || true)"

  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    log "Watcher already running (PID=$OLD_PID)"
    exit 0
  fi

  log "Orphan lockfile detected"
  rm -f "$LOCK_FILE"
fi

trap 'rm -f "$LOCK_FILE"' EXIT

echo $$ > "$LOCK_FILE"

LATEST="$(latest_item)"

[ -n "$LATEST" ] || fail "Nothing to process in ${BACKUP_DIR:-$VERSIONS_DIR}"

log "Latest item detected: $LATEST"

LAST_PROCESSED=""

if [ -f "$LAST_FILE" ]; then
  LAST_PROCESSED="$(cat "$LAST_FILE")"
fi

if [ "$LATEST" = "$LAST_PROCESSED" ]; then
  log "Nothing new"
  exit 0
fi

MARKER_1="$(stability_marker)"

sleep "$STABILIZATION_DELAY"

MARKER_2="$(stability_marker)"

if [ "$MARKER_1" != "$MARKER_2" ]; then
  log "Item still unstable — it changed during the stabilization delay"
  exit 0
fi

log "Stable item confirmed"
log "Starting pipeline"

# Stability has just been established, the pipeline does not wait again.
HSA_STABILIZATION_DELAY=0 "$PIPELINE_SCRIPT"
PIPELINE_RC=$?

log "Pipeline finished with exit code $PIPELINE_RC"

case "$PIPELINE_RC" in
  # 4: an older backup failed. 40: the audit could not conclude. In both cases
  # this item is archived, and running again would change nothing.
  0|4|30|40)
    echo "$LATEST" > "$LAST_FILE"
    log "Item marked as processed"
    ;;
  75)
    log "Pipeline postponed, it will be retried"
    ;;
  *)
    fail "Pipeline failed ($PIPELINE_RC)"
    ;;
esac

exit 0
