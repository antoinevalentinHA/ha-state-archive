# Recovery

## The archive is not a backup

`ha-state-archive` keeps a readable part of each backup. It holds neither
`secrets.yaml`, nor integration credentials, nor the database: Home Assistant
cannot be restored from it. Keep:

- the original `.tar` backups, with a copy outside the NAS;
- the **backup encryption key**, somewhere other than Home Assistant and the NAS.
  Without it, encrypted backups are lost.

What the archive is good at is recovering *a file, or an idea of what worked*:

```sh
cp versions/2026-12-01_04-45_.../automations.yaml /tmp/
```

Copy out of the archive, never edit inside it.

---

## Checking the archive

```sh
ha-state-verify --versions-dir versions --manifests-dir state/manifests
```

| Status | Meaning |
|---|---|
| `OK` | Every file is identical to what was extracted |
| `ALTERED` | A file was modified, added or removed, or the manifest is unusable |
| `UNVERIFIED` | No manifest: version archived before 0.10.0, or manifest lost |
| `ABSENT` | A manifest without its version, which is not in quarantine either: purged, or lost. Compare with the purge reports. The exit code does not change |

| Exit code | Meaning |
|---:|---|
| `0` | Every version is verified |
| `1` | Invalid input |
| `4` | At least one version is altered |
| `5` | At least one version has no manifest, or there is no version |

`--record-missing` records a manifest for versions without one. It does not prove
what they contained before that day, only that they do not change afterwards. An
existing manifest is never replaced.

Manifests detect accidents and corruption. They do not resist someone who can
write to both directories: keep a copy of `state/manifests` elsewhere if that
matters to you.

---

## Situations

| Situation | What to do |
|---|---|
| A version is `ALTERED` | `ha-state-extract --force` with `--limit` or `--since-date` to select its backup. The altered version goes to quarantine, where it can be examined |
| Versions were lost, backups remain | `ha-state-extract --restore-missing` |
| The state file was lost | Run the extraction again. Versions with a manifest are verified and adopted. The others are refused rather than overwritten: use `--force` for those you want to extract again. Versions that were purged come back if their backup still exists: only the state remembered them |
| Interrupted extraction | Nothing. The next run cleans the staging directory and resumes |
| `backup is damaged` | The `.tar` file itself is incomplete or corrupted. Copy it again from its source, then run the extraction |
| A version was quarantined by mistake | Move it back from `quarantine/<date>/` to `versions/` before the purge delay expires |
| `another extraction is running` | Wait. The lock disappears with the process that holds it, even after a crash |
