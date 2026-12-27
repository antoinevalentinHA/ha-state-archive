# Diff engine

## Purpose

The diff engine provides human-readable and statistical analysis of changes between two immutable Home Assistant versions.

It is designed to support change management, release review and long-term configuration auditing.

---

## Comparing two versions

Any two versions can be compared, without release tags:

```sh
ha-state-diff --versions-dir /path/to/versions \
  --compare previous latest --output /path/to/diffs/last.md
```

`--compare` takes `latest`, `previous`, or the beginning of a version name
(`2026-05-13`), which must designate a single version. The release state is
neither read nor written.

---

## Output artifacts

For every analyzed release couple, the engine produces two Markdown files:

1. **Detailed diff**  
   A line-by-line unified diff of text-based changes.

2. **Digest**  
   A statistical summary including changed files, top domains, top extensions, limits and exclusions.

---

## Core principles

### Bounded output

Reports must remain readable and safe to open on NAS infrastructure or GitHub.

Current limits:

- max Markdown size: 1 MB;
- max detailed files: 100;
- max lines per file: 500.

### Noise reduction

Volatile runtime data is excluded from human-readable diffs.

Default exclusions include:

- `.storage/`;
- `secrets.yaml`;
- `__pycache__/`;
- `*.log`;
- `*.db`;
- `*.db-shm`;
- `*.db-wal`.

Excluded files are still reported in the digest.

### Masked credentials

Values that look like credentials (keys such as `password`, `token`, `api_key`,
credentials in URLs, webhook identifiers, private keys) are replaced by
`<redacted>`. A changed password remains visible as a change. `--no-redact`
disables the mask.

This is a safety net based on names and shapes, not a guarantee. Reports
produced before version 0.10.0 are not masked: use `--force` to regenerate them.

### Snapshot integrity

Exclusion only applies to diff readability.

Snapshot hashes are still computed from the full archived version, including files excluded from the human-readable diff.

### Idempotence

The engine stores processed release couples in a persistent JSON state file.

A diff is skipped when:

- the couple is already known;
- both snapshot hashes are unchanged;
- output artifacts already exist;
- `--force` is not used.

---

## Release anchors

Release anchors are detected from version directory names containing semantic tags such as:

```text
v1
v1.1
v1.1.2
v2
```

Each anchor is parsed into a `(major, minor, patch)` triplet. Missing components default to `0`, so `v15`, `v15.0` and `v15.0.0` all parse to `(15, 0, 0)` and are considered equivalent.

Anchors are sorted by triplet. The readable tag is rendered in minimal form: `v15` for `(15, 0, 0)`, `v15.5` for `(15, 5, 0)`, `v15.5.1` for `(15, 5, 1)`.

Duplicates are detected by triplet, not by textual tag. Two directories parsing to the same triplet — regardless of spelling — are treated as ambiguous and rejected from the anchor graph.

Descending comparisons are forbidden.

---

## Limitations

Renames are not interpreted in the current version.

A renamed file appears as:

```text
deleted file + added file
```

Binary file changes are detected by hash but their content is not diffed.
