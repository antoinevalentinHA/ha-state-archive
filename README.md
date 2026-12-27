# ha-state-archive

[![GHCR](https://img.shields.io/badge/GHCR-container-blue)](https://github.com/antoinevalentinHA/ha-state-archive/pkgs/container/ha-state-archive)
[![Tests](https://github.com/antoinevalentinHA/ha-state-archive/actions/workflows/tests.yml/badge.svg)](https://github.com/antoinevalentinHA/ha-state-archive/actions/workflows/tests.yml)
[![Docker publish](https://github.com/antoinevalentinHA/ha-state-archive/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/antoinevalentinHA/ha-state-archive/actions/workflows/docker-publish.yml)

> Long-term memory for Home Assistant: turn encrypted backups into an immutable, audited, comparable archive, outside Home Assistant.

---

## What it does

Home Assistant backups are made to be restored, not to be read. `ha-state-archive` runs next to them, on a NAS or a server, and builds an archive that answers other questions:

- **What did my configuration look like that day?** Each backup becomes a readable, immutable version.
- **What changed between two dates?** Bounded Markdown diffs, with credentials masked.
- **Is it consistent?** An offline audit finds references to entities that no longer exist, orphaned helpers, duplicates and unreadable files.
- **Is the archive itself intact?** Integrity manifests detect any later alteration.
- **What may be deleted?** Retention by policy, quarantine first, purge only after two confirmations.

It never connects to Home Assistant, never writes to the backup directory and never archives `secrets.yaml`.

### Is it the right tool?

| You want to | Use |
|---|---|
| Restore Home Assistant | Its own backups. This archive does not replace them |
| Commit each configuration change, inside Home Assistant | A Git based add-on |
| Detect missing entities in the running instance | Watchman or Spook |
| Keep a readable, verifiable history from backups you already make, outside Home Assistant | **ha-state-archive** |
| Search through that history | [`ha-archive-search`](https://github.com/antoinevalentinHA/ha-archive-search), on top of this archive |

---

## Quick start

You need Docker, a directory where Home Assistant stores its backups (`*.tar`), and the backup encryption key (Settings > System > Backups, or the emergency kit).

```bash
mkdir ha-archive && cd ha-archive
base=https://raw.githubusercontent.com/antoinevalentinHA/ha-state-archive/main/examples
curl -fsSL "$base/compose.example.yml" -o compose.yml
curl -fsSL "$base/env.example" -o .env          # edit it: backup directory, user id

mkdir -p data secrets
(umask 077; read -rsp 'Backup encryption key: ' key; printf '%s' "$key" > secrets/backup_key)

docker compose run --rm ha-state-archive ha-state-init --root /data --apply
docker compose up -d
```

A new backup is detected within five minutes, then extracted, verified and audited:

```text
data/
├── versions/2026-12-01_04-45_Automatic_backup_2026.11.3_1a2b3c4d/   # readable configuration
├── reports/audit_2026-12-01_04-52-18.md                             # audit report
├── verdicts/latest.verdict.json                                     # machine-readable verdict
└── state/manifests/                                                 # integrity manifests
```

Compare the last two versions, and check the archive:

```bash
docker compose exec ha-state-archive ha-state-diff \
  --versions-dir /data/versions --compare previous latest --output /data/diffs/last.md

docker compose exec ha-state-archive ha-state-verify \
  --versions-dir /data/versions --manifests-dir /data/state/manifests
```

Nothing is ever deleted unless you schedule it: see [retention](docs/retention.md) and [purge](docs/purge.md). To display the verdict in Home Assistant, see [MQTT supervision](docs/mqtt.md) and [`examples/home_assistant_sensors.example.yaml`](examples/home_assistant_sensors.example.yaml).

### Without Docker

Python 3.11 or newer, on Linux:

```bash
git clone https://github.com/antoinevalentinHA/ha-state-archive && cd ha-state-archive
python3 -m venv .venv && .venv/bin/pip install '.[decrypt]'
.venv/bin/ha-state-init --root /path/to/archive --apply
.venv/bin/python scripts/install_check.py --root /path/to/archive

HSA_BASE_DIR=/path/to/archive HSA_BACKUP_DIR=/path/to/backups HSA_PROFILE=standard \
HASSIO_PASSWORD_FILE=/path/to/backup_key HSA_PYTHON="$PWD/.venv/bin/python" \
scripts/run_pipeline.sh
```

See [Synology DSM integration](docs/synology_dsm.md) for scheduled tasks and every variable.

---

## Compatibility

| Backup | Support |
|---|---|
| Encrypted, SecureTar v3 (Home Assistant 2026.4 and later) | Yes |
| Encrypted, SecureTar v2 | Yes |
| Not encrypted | Yes |
| Encrypted, SecureTar v1 (old Supervisor versions) | With the native backend only, not covered by tests |

Decryption uses [`securetar`](https://github.com/home-assistant-libs/securetar), the library of the Home Assistant project (`decrypt` extra, included in the container image). A `hassio-tar` binary such as [home-assistant-decrypt-backup](https://github.com/samrocketman/home-assistant-decrypt-backup) can be used instead.

**Configuration layout**: use `--profile standard` (or `HSA_PROFILE=standard`), which archives every YAML file Home Assistant may load, whatever the layout. Without it, only the historical `00_*` to `19_*` directories are archived, and a warning lists what is left out. See [ingestion](docs/ingestion.md).

### What is not covered

- Dashboards, automations or helpers that exist only in `.storage` are not archived. Automations created in the user interface are stored in `automations.yaml`, and are covered.
- The audit reads files. It cannot know the state of the running system, nor resolve entity ids computed by templates.
- Credentials written directly in YAML files are archived as they are. See [sensitive data](docs/sensitive_data.md).

---

## Container image

```text
ghcr.io/antoinevalentinha/ha-state-archive
```

Tags: `latest`, and one per release without `v` prefix (`0.9.0`, `0.9`). Pin a release for reproducible deployments. Images are published by hand after qualification: see [image releases](docs/image_release.md).

The image contains every command below, plus `ha-state-pipeline` and `ha-state-watch`. It is meant for a NAS, a server or a CI runner, not for Home Assistant itself.

---

## Architecture

```text
Home Assistant Backup
        |
        v
Stabilization Watcher
        |
        v
 Ingestion Layer
        |
        v
 Immutable Versions
        |
        +-------> Audit Engine
        |              |
        |              +-------> Markdown reports
        |              +-------> MQTT verdicts
        |
        +-------> Diff Engine
        |
        +-------> Retention Engine
                       |
                       v
                 Quarantine
                       |
                       v
                     Purge
```

---

## Main capabilities

### Ingestion

Decrypts and extracts encrypted Home Assistant backups into immutable versioned directories.

Features include:

- native decryption, or any `hassio-tar` compatible binary;
- any configuration layout, with `secrets.yaml` and credentials stores always excluded;
- integrity manifest for each version;
- atomic extraction with staging directory;
- SHA256-based state tracking;
- partial extraction support for older backup structures;
- dry-run mode.

Documentation:

- `docs/ingestion.md`

---

### Audit engine

Analyzes extracted Home Assistant versions and detects structural inconsistencies without modifying archived data.

Features include:

- declaration extraction;
- include graph resolution as Home Assistant does it, packages included;
- explicit analysis coverage: what could not be read is reported;
- registry authority analysis;
- static and dynamic reference extraction;
- actionable anomaly classification;
- architectural observations;
- severity-based reporting;
- machine-readable verdict JSON for MQTT publication.

Documentation:

- `docs/audit.md`

---

### Release diff engine

Generates bounded Markdown diffs between any two versions, and statistical digests between release anchors.

Features include:

- SHA256 snapshot integrity;
- exclusion-aware diffs;
- credential values masked by default;
- bounded outputs;
- idempotent generation;
- release indexing.

Documentation:

- `docs/diff.md`

---

### Retention engine

Classifies archived artifacts according to deterministic retention policies.

Features include:

- dry-run by default;
- quarantine-first workflow;
- protected release preservation;
- traceable retention decisions;
- asymmetric retention priority.

Documentation:

- `docs/retention.md`

---

### Quarantine purge engine

Safely destroys expired quarantine artifacts after a configurable grace period.

Features include:

- strict path validation;
- quarantine-only scope;
- delayed irreversible purge;
- mandatory double confirmation;
- full deletion traceability.

Documentation:

- `docs/purge.md`

---

### MQTT supervision

Publishes compact audit verdicts to MQTT for external supervision.

Features include:

- stable payload contract;
- strict freshness validation;
- error payload on any failure;
- credentials via environment variables or env file.

Documentation:

- `docs/mqtt.md`

---

## Core principles

- Immutable extracted versions
- Observational-only auditing
- Quarantine-before-purge retention
- Runtime/governance separation
- Machine-readable supervision
- Infrastructure-side processing
- Deterministic retention logic
- Bounded human-readable outputs

---

## Available modules

| Module | Status | Purpose |
|---|---|---|
| Ingestion | Available | Decrypt and extract Home Assistant backups into versioned directories |
| Audit engine | Available | Detect structural inconsistencies in extracted Home Assistant versions |
| Diff engine | Available | Generate bounded Markdown diffs and digests |
| Retention manager | Available | Classify archived artifacts and isolate eligible versions |
| Quarantine purger | Available | Permanently delete expired quarantine folders safely |
| Integrity verification | Available | Detect any alteration of archived versions |
| MQTT supervision | Available | Publish audit verdicts to MQTT |

---

## Pipeline orchestration

The full pipeline is orchestrated by `scripts/run_pipeline.sh`.

Configuration is passed entirely via `HSA_*` environment variables.

Only two are usually needed: `HSA_BACKUP_DIR`, and `HASSIO_PASSWORD` or `HASSIO_PASSWORD_FILE` for encrypted backups. Set `HSA_PROFILE=standard` unless your configuration follows the `00_*` to `19_*` layout.

See `docs/synology_dsm.md` for the full variable reference and deployment guide.

---

## Documentation

- [Ingestion](docs/ingestion.md)
- [Architecture](docs/architecture.md)
- [Architectural invariants](docs/invariants.md)
- [Audit engine](docs/audit.md)
- [Diff engine](docs/diff.md)
- [Retention engine](docs/retention.md)
- [Quarantine purge engine](docs/purge.md)
- [MQTT supervision](docs/mqtt.md)
- [Synology DSM integration](docs/synology_dsm.md)
- [Archive corpus contract](docs/corpus_contract.md)
- [Sensitive data](docs/sensitive_data.md)
- [Recovery](docs/recovery.md)
- [Plan for 1.0](docs/plan_1_0.md)

---

## Project status

The project comes from the private pipeline that has been managing the author's own Home Assistant archive. The public version is a generalized implementation of the same contracts, maintained separately: it is not the exact code running in that environment.

It is an alpha: command-line options and file formats follow the [changelog](CHANGELOG.md), and behaviors covered by a documented contract do not change silently.

---

## License

GPL-3.0
