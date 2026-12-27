# Archive corpus contract

## Purpose

The directory of archived versions is the interface between `ha-state-archive`
and any tool reading it. This document defines what such a tool may rely on.

The contract is a file layout. It involves no Python API and no dependency in
either direction.

---

## Layout

```text
versions/
├── 2026-12-01_04-45_Automatic_backup_2026.11.3_1a2b3c4d/
│   ├── configuration.yaml
│   ├── ...
│   └── .storage/core.entity_registry
├── 2026-12-02_04-45_Automatic_backup_2026.11.3_5e6f7a8b/
└── _quarantine/
```

---

## Guarantees

1. **Name** — `YYYY-MM-DD_HH-MM_<label>[_<id>]`, characters `A-Z a-z 0-9 . _ -`.
   Sorting names sorts versions by date. The time is the local time of the backup.
2. **Completeness** — a directory with such a name is complete. It appears in one
   atomic step, after the whole backup has been verified.
3. **Immutability** — its content never changes. It disappears only by being
   moved to quarantine.
4. **Content** — files keep their path relative to the Home Assistant
   configuration directory. `configuration.yaml` is always present.
5. **Exclusions** — files named like credentials (`secrets.yaml` and its copies,
   private keys, `.env`) are never present, and the only file of a `.storage/`
   directory is `.storage/core.entity_registry`.

---

## Obligations of a reader

- mount or open the directory read-only;
- ignore every entry whose name does not start with `YYYY-MM-DD_HH-MM`, including
  `_quarantine` and what a NAS adds (`@eaDir`, `#recycle`);
- accept that a version disappears between two reads;
- treat contents as sensitive: see [sensitive data](sensitive_data.md).

Files keep the read permissions they have in the backup, which may be limited to
their owner: run the reader with the same user as the extraction.

---

## Known readers

| Tool | Use |
|---|---|
| [`ha-archive-search`](https://github.com/antoinevalentinHA/ha-archive-search) | Search and export, `HA_SEARCH_VERSIONS_ROOT` set to this directory |

`examples/compose.example.yml` runs both.
