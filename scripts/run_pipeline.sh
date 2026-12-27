#!/bin/sh

set -eu

# ---------------------------------------------------------------------------
# ha-state-archive — main pipeline
#
# Runs the full ingestion → audit → MQTT publication sequence.
#
#   HSA_BASE_DIR          Base directory of the ha-state-archive installation.
#                         Default: /opt/ha-state-archive
#
#   HSA_BACKUP_DIR        Required. Directory containing Home Assistant .tar
#                         backup files. Never written to.
#
#   HASSIO_PASSWORD       Home Assistant backup encryption key. Required for
#   HASSIO_PASSWORD_FILE  encrypted backups, directly or as a file to read.
#                         Only visible to the extraction step.
#
#   HSA_PROFILE           Archived file set: 'standard' (any configuration
#                         layout) or 'numbered' (00_* to 19_* directories).
#                         Default: numbered
#
#   HSA_SCOPE_FILE        Custom archived file set. Replaces HSA_PROFILE.
#
#   HSA_LIMIT             Number of most recent backups to consider. Default: 1
#
#   HSA_STABILIZATION_DELAY  Seconds during which a new backup must not change
#                         before being read. Default: 60
#
#   HSA_HASSIO_TAR        Path to a hassio-tar binary. When not set, backups
#                         are decrypted by the 'decrypt' extra of the package.
#
#   HSA_AUDIT_CONFIG      Optional audit configuration YAML file.
#
#   HSA_MQTT_ENV          MQTT credentials env file. When neither this variable
#                         nor MQTT_HOST is set, nothing is published.
#
#   HSA_MQTT_TOPIC        MQTT topic. Default: ha_state_archive/audit/state
#
#   HSA_VERSIONS_DIR      Default: $HSA_BASE_DIR/versions
#   HSA_TEMP_DIR          Default: $HSA_BASE_DIR/temp
#                         Must be on the same filesystem as the versions.
#   HSA_STATE_FILE        Default: $HSA_BASE_DIR/state/processed_backups.json
#   HSA_REPORTS_DIR       Default: $HSA_BASE_DIR/reports
#   HSA_VERDICT_DIR       Default: $HSA_BASE_DIR/verdicts
#
#   HSA_LOG_STDOUT        Set to 1 to log to the standard output (containers)
#                         instead of $HSA_BASE_DIR/logs/pipeline.
#
#   HSA_PYTHON            Python interpreter. Default: python3
#
# Exit codes: 0 audit without anomaly, 4 the same but an older backup could not
# be extracted, 30 actionable anomalies, 40 audit that could not conclude, 31 audit
# failure, 75 another run is in progress, other values: extraction or
# configuration failure.
# ---------------------------------------------------------------------------

BASE_DIR="${HSA_BASE_DIR:-/opt/ha-state-archive}"

BACKUP_DIR="${HSA_BACKUP_DIR:-}"
VERSIONS_DIR="${HSA_VERSIONS_DIR:-$BASE_DIR/versions}"
TEMP_DIR="${HSA_TEMP_DIR:-$BASE_DIR/temp}"
STATE_FILE="${HSA_STATE_FILE:-$BASE_DIR/state/processed_backups.json}"
AUDIT_CONFIG="${HSA_AUDIT_CONFIG:-}"
REPORTS_DIR="${HSA_REPORTS_DIR:-$BASE_DIR/reports}"
VERDICT_DIR="${HSA_VERDICT_DIR:-$BASE_DIR/verdicts}"
HASSIO_TAR="${HSA_HASSIO_TAR:-}"
PROFILE="${HSA_PROFILE:-numbered}"
SCOPE_FILE="${HSA_SCOPE_FILE:-}"
LIMIT="${HSA_LIMIT:-1}"
STABILIZATION_DELAY="${HSA_STABILIZATION_DELAY:-60}"
MQTT_ENV="${HSA_MQTT_ENV:-}"
MQTT_TOPIC="${HSA_MQTT_TOPIC:-ha_state_archive/audit/state}"
PYTHON="${HSA_PYTHON:-python3}"

# Source checkout: usable without installing the package.
if [ -d "$BASE_DIR/src/ha_state_archive" ]; then
  PYTHONPATH="$BASE_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi

TS="$(date '+%Y-%m-%d_%H-%M-%S')"

if [ "${HSA_LOG_STDOUT:-0}" != "1" ]; then
  LOG_DIR="$BASE_DIR/logs/pipeline"
  mkdir -p "$LOG_DIR"
  exec >> "$LOG_DIR/pipeline_$TS.log" 2>&1
fi

log() {
  echo "[$(date '+%F %T')] $*"
}

finish() {
  log "=== PIPELINE END ==="
  exit "$1"
}

publish() {
  if [ -z "$MQTT_ENV" ] && [ -z "${MQTT_HOST:-}" ]; then
    log "MQTT not configured: nothing published"
    return 0
  fi
  if [ -n "$MQTT_ENV" ]; then
    set -- "$@" --mqtt-env "$MQTT_ENV"
  fi
  PUBLISH_RC=0
  "$PYTHON" -m ha_state_archive.mqtt.publish_audit_mqtt \
    --topic "$MQTT_TOPIC" "$@" || PUBLISH_RC=$?
  log "Publish RC=$PUBLISH_RC"
  if [ "$PUBLISH_RC" -ne 0 ]; then
    log "WARNING: MQTT publication failed"
  fi
}

# ---------------------------------------------------------------------------
# Pre-flight checks
# ---------------------------------------------------------------------------

if [ -z "$BACKUP_DIR" ]; then
  log "ERROR: HSA_BACKUP_DIR is not set"
  exit 1
fi

mkdir -p "$VERSIONS_DIR" "$TEMP_DIR" "$REPORTS_DIR" "$VERDICT_DIR" \
         "$(dirname "$STATE_FILE")"

REPORT_PATH="$REPORTS_DIR/audit_$TS.md"
VERDICT_PATH="$VERDICT_DIR/latest.verdict.json"

# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

log "=== PIPELINE START ==="

# The whole run, not the extraction alone: a slower run must not publish an
# older verdict last. Released by the kernel, whatever happens.
if command -v flock > /dev/null 2>&1; then
  exec 9> "$STATE_FILE.pipeline.lock"
  if ! flock -n 9; then
    log "Pipeline postponed: another pipeline is running"
    finish 75
  fi
fi

LATEST_FILE="$STATE_FILE.latest"
MANIFESTS_DIR="$(dirname "$STATE_FILE")/manifests"

# --- Ingestion --------------------------------------------------------------

set -- \
  --backup-dir   "$BACKUP_DIR"   \
  --versions-dir "$VERSIONS_DIR" \
  --temp-dir     "$TEMP_DIR"     \
  --state        "$STATE_FILE"   \
  --limit        "$LIMIT"        \
  --stabilization-delay "$STABILIZATION_DELAY" \
  --latest-version-file "$LATEST_FILE"

if [ -n "$SCOPE_FILE" ]; then
  set -- "$@" --scope "$SCOPE_FILE"
else
  set -- "$@" --profile "$PROFILE"
fi

if [ -n "$HASSIO_TAR" ]; then
  set -- "$@" --hassio-tar "$HASSIO_TAR"
fi

EXTRACT_RC=0
"$PYTHON" -m ha_state_archive.ingestion.extract "$@" || EXTRACT_RC=$?

# No later step needs the backup key.
unset HASSIO_PASSWORD HASSIO_PASSWORD_FILE

log "Extraction RC=$EXTRACT_RC"

if [ "$EXTRACT_RC" -eq 75 ]; then
  log "Pipeline postponed: another extraction is running"
  finish 75
fi

if [ "$EXTRACT_RC" -eq 4 ]; then
  log "WARNING: an older backup could not be extracted; the most recent one is audited"
elif [ "$EXTRACT_RC" -ne 0 ]; then
  log "Pipeline abort: extraction failed"
  # The previous verdict is retained by the broker: leaving it in place would
  # present a broken pipeline as a healthy one.
  publish --error-reason extraction_failed --error-detail "exit_code=$EXTRACT_RC"
  finish "$EXTRACT_RC"
fi

# The version made from the most recent backup, named by the extraction. The
# last directory would do for an older one when that backup has no version.
LATEST_VERSION=""
if [ -f "$LATEST_FILE" ]; then
  LATEST_VERSION="$(cat "$LATEST_FILE")"
fi

if [ -z "$LATEST_VERSION" ]; then
  log "Pipeline abort: no version of the most recent backup"
  publish --error-reason no_version_available
  finish 1
fi

log "Auditing version: $LATEST_VERSION"

# --- Audit ------------------------------------------------------------------

set -- \
  --ha-root      "$VERSIONS_DIR/$LATEST_VERSION" \
  --report       "$REPORT_PATH"  \
  --verdict-json "$VERDICT_PATH" \
  --manifests-dir "$MANIFESTS_DIR"

if [ -n "$AUDIT_CONFIG" ]; then
  set -- "$@" --config "$AUDIT_CONFIG"
fi

AUDIT_RC=0
PYTHONUTF8=1 "$PYTHON" -m ha_state_archive.audit.audit_engine "$@" || AUDIT_RC=$?

log "Audit RC=$AUDIT_RC"

# --- MQTT publication -------------------------------------------------------

publish --verdict-json "$VERDICT_PATH" --audit-rc "$AUDIT_RC" --strict-freshness

# --- Final verdict ----------------------------------------------------------

case "$AUDIT_RC" in
  0)
    log "Audit verdict: OK"
    ;;
  30)
    log "Pipeline alert: actionable anomaly detected"
    finish 30
    ;;
  40)
    log "Audit verdict: UNKNOWN, the configuration could not be read entirely (see the report)"
    finish 40
    ;;
  *)
    log "Pipeline abort: unexpected audit exit code ($AUDIT_RC)"
    finish 31
    ;;
esac

# 0, or 4 when an older backup failed.
finish "$EXTRACT_RC"
