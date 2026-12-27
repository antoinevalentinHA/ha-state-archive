# Ingestion

## Purpose

The ingestion module decrypts and extracts Home Assistant encrypted backups into
immutable versioned directories ready for audit and diff processing.

It is the entry point of the `ha-state-archive` pipeline.

---

## Core principles

### Source directory is never modified

The backup source directory is treated as read-only.
No file is created, renamed or deleted within it.

### Atomic extraction

Each version is extracted into a temporary staging directory first.
The backup is read to its last byte (gzip checksum, authentication tags, exit
code of the external binary), then the target directory is committed via atomic
rename. A failed extraction leaves no partial version on disk.

`--temp-dir` and `--versions-dir` must therefore be on the same filesystem.

### Idempotent processing

Each backup is identified by its SHA256 hash.
A state file tracks processed backups.
A backup is skipped if it has already been processed successfully
and its hash has not changed, unless `--force` is provided.

A processed backup whose version has left the archive root (quarantined, purged
or lost) is not extracted again, which would undo a retention decision. Use
`--restore-missing` to extract it deliberately.

### Existing versions are never deleted

`--force` moves the replaced version to quarantine, with its manifest, once the
new one is in place. When the new extraction fails, the existing version stays
in place. When the run is interrupted, the next one finishes the replacement or
undoes it.

These quarantined versions go to `<versions-dir>/_quarantine` by default. Pass
the directory of your retention policy with `--quarantine-dir`, so that a single
purge covers both.

### Integrity manifest

Each version gets a manifest listing the SHA256 and size of every file, stored
outside the version. See `ha-state-verify` in `docs/recovery.md`.

### Decryption key never logged

`HASSIO_PASSWORD` is read from the environment and passed directly to the
decryption backend, never on a command line. It is never printed, stored or
included in any report.

### Partial extraction support

Older backup structures may not include all expected paths.
Missing paths are tolerated and logged.
An extraction is only rejected if `configuration.yaml` is absent.

---

## Prerequisites

Encrypted backups need `HASSIO_PASSWORD` (or `HASSIO_PASSWORD_FILE`) and one of
two decryption backends:

| Backend | How | Formats |
|---|---|---|
| Native | `pip install 'ha-state-archive[decrypt]'` (included in the container image) | SecureTar v2 and v3 (v1 not tested) |
| External | `--hassio-tar` or `HSA_HASSIO_TAR` with a `hassio-tar` compatible binary | Those of the binary |

The native backend is [`securetar`](https://github.com/home-assistant-libs/securetar),
the library Home Assistant itself uses. The external one is any program that
reads the encrypted archive on its standard input, `HASSIO_PASSWORD` in its
environment, and writes the decrypted archive, for example
[home-assistant-decrypt-backup](https://github.com/samrocketman/home-assistant-decrypt-backup).
When `--hassio-tar` is given, it is used.

Unencrypted backups need neither.

```sh
read -ersp 'Backup password: ' HASSIO_PASSWORD && export HASSIO_PASSWORD
```

---

## Archived files

What is archived is defined by a profile or a custom scope.

| Option | Content |
|---|---|
| `--profile standard` | Every YAML file Home Assistant may load, templates, Python scripts, whatever the layout |
| `--profile numbered` (default) | The fixed list below |
| `--scope FILE` | Your own `include` and `exclude` globs, see `examples/scope.example.yaml` |

With the default profile, configuration files left out of the archive are
counted in the log and in the state file.

Whatever the option:

- `configuration.yaml` and `.storage/core.entity_registry` are archived;
- `secrets.yaml`, the rest of `.storage/`, `.cloud/`, databases, private keys and
  `.env` files are never archived;
- links and special files are not archived.

`standard` also leaves out third-party code (`custom_components/`, `www/`) and
files that usually hold clear-text credentials (`esphome/`, `zigbee2mqtt/`,
`go2rtc.yaml`, `frigate*.yaml`). A custom scope can include them.

### `numbered` profile

```text
configuration.yaml
recorder.yaml
utility_meter.yaml
.storage/core.entity_registry
00_documentation/
01_customize/
02_groups/
03_input_numbers/
04_input_texts/
05_input_booleans/
06_input_selects/
07_input_datetimes/
08_timers/
09_counters/
10_scripts/
11_automations/
12_template_sensors/
13_sensor_platforms/
14_mqtt_sensors/
15_mqtt_binary_sensors/
16_template_alarm_panels/
17_zones/
18_lovelace/
19_button_card_templates/
```

Only `core.entity_registry` is extracted from `.storage/`.
Other `.storage/` files are excluded as they may contain credentials,
tokens or authentication data.

---

## Version directory naming

Each extracted version is stored as a directory named:

```text
YYYY-MM-DD_HH-MM_<label>_<id>
```

Where:

- `YYYY-MM-DD_HH-MM` is the backup timestamp, derived from the backup
  metadata (the optional `<backup>_meta.json` file next to the backup, otherwise
  the `backup.json` it contains), filename pattern, or file modification time;
- `<label>` is derived from the backup display name;
- `<id>` is the backup identifier or a short hash from the filename.

This naming convention is a contract shared with the other modules and with
external tools. See `docs/corpus_contract.md`.

---

## State file

The state file is a JSON document tracking all processed backups:

```json
{
  "2026-01-15_HomeAssistant.tar": {
    "sha256": "abc123...",
    "version_dir": "2026-01-15_09-00_Home_Assistant_abc123",
    "processed_at": "2026-01-15T09:05:00",
    "status": "ok",
    "extracted_paths": ["..."],
    "missing_paths": [],
    "error": "",
    "scope": "standard",
    "out_of_scope_count": 0,
    "out_of_scope_sample": []
  }
}
```

Status values:

| Status | Meaning |
|---|---|
| `ok` | All expected paths were extracted |
| `partial` | Some paths were absent but extraction succeeded |
| `failed` | Extraction failed and no earlier one succeeded; error is recorded |

`retired: true` marks a version that went through the quarantine: it is not made again after its purge.

---

## CLI usage

```sh
ha-state-extract \
  --backup-dir   /path/to/backups   \
  --versions-dir /path/to/versions  \
  --temp-dir     /path/to/temp      \
  --state        /path/to/state/processed_backups.json \
  --profile      standard \
  --latest-only
```

---

## CLI arguments

| Argument | Required | Description |
|---|---|---|
| `--backup-dir` | Yes | Directory containing Home Assistant `.tar` backup files |
| `--versions-dir` | Yes | Output directory for extracted version directories |
| `--temp-dir` | Yes | Temporary directory for atomic extraction staging |
| `--state` | Yes | Path to the JSON state file |
| `--hassio-tar` | No | `hassio-tar` compatible binary. Default: native decryption |
| `--profile NAME` | No | `numbered` (default) or `standard` |
| `--scope FILE` | No | Custom scope, replaces `--profile` |
| `--latest-version-file` | No | Receives the name of the version made from the most recent backup, for the audit. Absent when that backup has no version |
| `--manifests-dir` | No | Integrity manifests. Default: `manifests` next to the state file |
| `--quarantine-dir` | No | Where `--force` moves replaced versions. Default: `<versions-dir>/_quarantine` |
| `--stabilization-delay N` | No | Postpone backups that change during N seconds. Default: 0 |
| `--latest-only` | No | Process only the most recent backup |
| `--limit N` | No | Process at most N most recent backups |
| `--since-date DATE` | No | Skip backups older than DATE (`YYYY-MM-DD` or `YYYY-MM-DD_HH-MM`) |
| `--force` | No | Re-extract even if already processed. The existing version is quarantined |
| `--restore-missing` | No | Extract again processed backups whose version left the archive root |
| `--dry-run` | No | List candidates without extracting |
| `--stop-on-error` | No | Stop on first failure instead of logging and continuing |

`--hassio-tar` can also be set via the `HSA_HASSIO_TAR` environment variable.

---

## Environment variables

| Variable | Description |
|---|---|
| `HASSIO_PASSWORD` | Backup encryption key. Required for encrypted backups. Never logged. |
| `HASSIO_PASSWORD_FILE` | File holding the key, for container secrets. Ignored when `HASSIO_PASSWORD` is set. |
| `HSA_HASSIO_TAR` | Path to the `hassio-tar` binary. Used when `--hassio-tar` is not provided. |

---

## Limits

One backup cannot fill the volume. The extraction stops, and nothing is kept in
the archive, when it would exceed one of these limits:

| Option | Default |
|---|---|
| `--max-files` | 200000 files and directories |
| `--max-file-size` | 256 MiB |
| `--max-total-size` | 4096 MiB |
| none | 256 MiB must remain free on the volume |

They are far above a real configuration. A backup refused for this reason is
accepted by a later run with wider limits.

---

## Exit codes

| Exit code | Meaning |
|---:|---|
| `0` | Completed successfully, or nothing to do |
| `1` | Fatal error (missing prerequisite, invalid scope, extraction failure with `--stop-on-error`) |
| `3` | The most recent backup could not be extracted. The others were processed |
| `4` | The most recent backup is archived, an older one could not be extracted |
| `75` | Another extraction is running. Nothing was done |
