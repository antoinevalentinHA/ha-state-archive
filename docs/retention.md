# Retention engine

## Purpose

The retention engine classifies archived artifacts and applies a controlled quarantine policy.

It is designed to keep long-term technical assets while limiting uncontrolled growth of runtime backups.

---

## Core principles

### Dry-run by default

The retention manager never moves files unless `--apply` is explicitly provided.

Without `--apply`, it only produces a Markdown report.

### Quarantine before purge

The retention manager does not delete files.

Eligible artifacts are moved to a quarantine directory first.

Actual deletion is handled by a separate purge process.

### Asymmetric retention

Not all artifacts have the same value.

The engine distinguishes:

- protected major releases;
- critical documentation or contract artifacts;
- automatic runtime backups;
- generic temporal candidates.

Protected and critical artifacts are preserved by policy.

Artifacts are ordered by the date **and time** of their name, so that the most
recent version of a day is the one that is kept.

Whatever the policy, the most recent version of the archive is never moved: it
is the last known state of the installation.

### Rules are compared like names

Ingestion replaces spaces and punctuation by `_`. `protected_name_prefixes` and
`critical_name_patterns` are compared the same way: `Before update` and
`Before_update` are equivalent. `automatic_backup_prefixes` is compared as it is
written. A rule that matches no version is reported.

### Validated policy

An incomplete or mistyped policy stops the run before any move, and so does a
quarantine that would contain the archive root.

---

## Decisions

| Decision | Meaning |
|---|---|
| `KEEP_MAJOR` | Protected release or major artifact kept indefinitely |
| `KEEP_CRITICAL` | Critical artifact kept indefinitely |
| `KEEP_AUTOMATIC_RECENT` | Recent automatic backup kept by count policy |
| `QUARANTINE_AUTOMATIC_OLD` | Old automatic backup eligible for quarantine |
| `KEEP_RECENT` | Artifact kept during the full-retention window |
| `KEEP_DAILY` | Artifact kept as daily representative |
| `KEEP_WEEKLY` | Artifact kept as weekly representative |
| `CANDIDATE_DELETE` | Artifact outside retention policy |

---

## Quarantine controls

Two policy flags define the quarantine blast radius:

```yaml
quarantine_only_automatic_backups: true
quarantine_candidate_delete: false
```

By default:

- old automatic backups may be quarantined;
- generic `CANDIDATE_DELETE` artifacts are reported but not moved.

To allow quarantine of generic candidates, explicitly set:

```yaml
quarantine_candidate_delete: true
```

---

An artifact is never merged into, nor written over, one already in quarantine: a
numbered suffix is added. When the quarantine is on another filesystem, the copy
is verified before the original is removed.

Entries that belong to the system (`@eaDir`, `#recycle`, `lost+found`, hidden
files) are ignored.

---

## Versions set aside

A move never rests on uncertain information. These versions are kept, named on
the error output and in the report, and do not count among the versions to keep:

| Reason | Meaning |
|---|---|
| `unusable_version_kept` | No `configuration.yaml`, or files missing or cut short compared with the manifest (`--manifests-dir`) |
| `uncertain_date_kept` | No date in the name. The date of the filesystem changes with every copy |

Without this rule, an empty version would push a sound one into quarantine. The
sizes of the files are compared, not their contents: that is the role of
`ha-state-verify`.

A backup that cannot be extracted does not block retention. Its version is
missing, so an older one is kept in its place.

---

## Reports

With `--apply`, a first version of the report, listing the planned moves, is
written before the first of them. If it cannot be written, nothing is moved.

Each run produces a Markdown report containing:

- execution mode;
- quarantine policy flags;
- decision counts;
- planned moves;
- completed moves;
- move errors;
- per-artifact decisions and reasons.

---

## Exit codes

| Exit code | Meaning |
|---:|---|
| `0` | Completed successfully |
| `1` | Invalid policy, missing archive root or unwritable report. Nothing was moved |
| `2` | At least one move failed, see the report |
| `3` | Completed, but some versions were set aside, see below |

---

## Safety model

The retention engine never deletes files directly.

Expected lifecycle:

```text
source archive
      │
      ▼
retention classification
      │
      ▼
quarantine
      │
      ▼
delayed purge
```

This preserves traceability and limits accidental data loss.
