# Synology DSM integration

## Purpose

`ha-state-archive` is primarily designed to run on external infrastructure such as Synology NAS systems.

The NAS acts as:

- archival infrastructure;
- audit execution environment;
- retention authority;
- supervision relay.

Home Assistant itself is intentionally kept outside archival responsibilities whenever possible.

---

## Execution model

The system is designed around scheduled DSM tasks.

Typical execution flow:

```text
Home Assistant backup
        |
        v
Watcher stabilization (watch_new_backup.sh)
        |
        v
Pipeline (run_pipeline.sh)
  extraction, audit, MQTT publication
        |
        v
Retention management (ha-state-retention)
        |
        v
Quarantine purge (ha-state-purge)
```

---

## Recommended DSM tasks

| Task | Command | Purpose | Frequency |
|---|---|---|---|
| Watcher | `scripts/watch_new_backup.sh` | Detect a new stable backup and run the pipeline | Every few minutes |
| Verification | `ha-state-verify` | Detect altered versions | Weekly |
| Retention | `ha-state-retention` | Classify and quarantine artifacts | Daily |
| Purge | `ha-state-purge` | Permanently delete expired quarantine folders | Weekly |

`scripts/run_pipeline.sh` can also be scheduled directly, for instance once a day
after the backup: it waits for the backup to be stable by itself.

With Container Manager, `examples/compose.example.yml` replaces the first task.

---

## Environment variables

All pipeline configuration is passed via `HSA_*` environment variables.

Set them in the DSM task environment or in a sourced shell file before execution.

| Variable | Required | Description |
|---|---|---|
| `HSA_BASE_DIR` | No | Base installation directory. Default: `/opt/ha-state-archive` |
| `HSA_BACKUP_DIR` | Yes | Directory containing Home Assistant `.tar` backup files |
| `HSA_VERSIONS_DIR` | No | Extracted version directory. Default: `$HSA_BASE_DIR/versions` |
| `HSA_TEMP_DIR` | No | Temporary staging directory. Default: `$HSA_BASE_DIR/temp` |
| `HSA_STATE_FILE` | No | Ingestion state JSON file. Default: `$HSA_BASE_DIR/state/processed_backups.json` |
| `HSA_PROFILE` | No | Archived files: `standard` (any layout) or `numbered`. Default: `numbered` |
| `HSA_SCOPE_FILE` | No | Custom archived file set, replaces `HSA_PROFILE` |
| `HSA_LIMIT` | No | Number of most recent backups to consider. Default: `1` |
| `HSA_STABILIZATION_DELAY` | No | Seconds during which a backup must not change. Default: `60` |
| `HSA_AUDIT_CONFIG` | No | Path to the audit configuration YAML file |
| `HSA_REPORTS_DIR` | No | Audit Markdown report directory. Default: `$HSA_BASE_DIR/reports` |
| `HSA_VERDICT_DIR` | No | Audit verdict JSON directory. Default: `$HSA_BASE_DIR/verdicts` |
| `HSA_HASSIO_TAR` | No | Path to a `hassio-tar` binary. Default: native decryption |
| `HSA_MQTT_ENV` | No | Path to the MQTT credentials env file. Falls back to environment variables. Without either, nothing is published |
| `HSA_MQTT_TOPIC` | No | MQTT topic. Default: `ha_state_archive/audit/state` |
| `HSA_PYTHON` | No | Python interpreter, for instance the one of a virtual environment. Default: `python3` |
| `HSA_LOG_STDOUT` | No | `1` to log to the standard output instead of `$HSA_BASE_DIR/logs/pipeline` |
| `HASSIO_PASSWORD` | Yes, if encrypted | Backup encryption key. Never logged |
| `HASSIO_PASSWORD_FILE` | Alternative | File holding the key, preferable to a variable visible in a DSM task |

---

## Installation layout

Recommended directory layout on the NAS:

```text
/opt/ha-state-archive/
├── src/                         # ha-state-archive source
├── scripts/
│   ├── run_pipeline.sh
│   └── watch_new_backup.sh
├── config/
│   └── retention_policy.yaml
├── versions/                    # extracted immutable versions
├── temp/                        # temporary extraction staging
├── state/
│   └── processed_backups.json
├── reports/                     # audit Markdown reports
├── verdicts/                    # audit verdict JSON files
├── releases/                    # diff engine output
└── logs/
    └── pipeline/
```

---

## Design assumptions

The implementation assumes:

- POSIX-compatible shell support;
- scheduled task execution via DSM Task Scheduler;
- persistent storage availability;
- local filesystem access;
- Python 3.11 or newer;
- the `decrypt` extra, or a `hassio-tar` binary, for encrypted backups.

---

## Security model

The architecture intentionally separates:

- backup decryption (`extract.py`);
- version observation and audit (`audit_engine.py`);
- retention decisions (`retention_manager.py`);
- supervision publication (`publish_audit_mqtt.py`).

`HASSIO_PASSWORD` is only required during the extraction step.
It is never written to disk, never included in reports or logs, and removed
from the environment of the audit and publication steps.

Only `core.entity_registry` is extracted from `.storage/`.
All other `.storage/` files remain in the encrypted backup and are never extracted.

---

## Operational philosophy

The NAS is considered the long-term memory layer of the Home Assistant system.

Home Assistant produces states and backups.

`ha-state-archive` preserves, validates and supervises them externally.
