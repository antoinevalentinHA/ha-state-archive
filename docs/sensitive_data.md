# Sensitive data

An archive of a Home Assistant configuration describes a home: rooms, habits,
devices, sometimes credentials. This document says what is protected, what is
not, and what remains your responsibility.

---

## What never enters the archive

Whatever the options:

- `secrets.yaml`, any YAML file whose name contains `secret`
  (`secrets_old.yaml`, `copy of secrets.yaml`, `Secrets.yaml.bak`), and those
  whose name starts with `password` or `credential`, at any level;
- `.storage/` (accounts, tokens, integration credentials) and its copies, except
  `.storage/core.entity_registry`;
- `.cloud/`, databases, private keys, `.env` files;
- the backup encryption key, which is never written, logged or passed to the
  audit and publication steps.

File exclusions rely on names. The extraction log lists the YAML files left out
because of them, so that a harmless `secrets_overview.yaml` can be renamed.

---

## What the archive does contain

- **Credentials written directly in YAML.** Versions are faithful copies: a
  password outside `secrets.yaml` is archived as it is. The extraction log says
  how many were found and in which files, never their value. Move them to
  `secrets.yaml`, then change them: earlier versions still contain them.
- **Copies of the values of `secrets.yaml`**, for example in a command line. The
  log names the files that hold one, whatever the key. Values shorter than 8
  characters, plain words, addresses and host names are not searched, and
  neither are encoded forms (`base64`, `%40`). `secrets.yaml` is read in memory
  for this and is not written anywhere.
- **Personal information**: entity names, zones, coordinates, addresses, names.
- **The entity registry**: every entity of the instance, and device identifiers.

Backups are encrypted, the archive is not. Store it on an encrypted volume,
restrict its permissions and do not publish it. This tool sends nothing outside
the machine, except the MQTT verdict when it is configured.

---

## Reports

| Output | Content |
|---|---|
| Audit report | Entity ids, file paths. No file content |
| Diff report | File content, with credential values masked |
| Verdict JSON and MQTT | Verdict, counters, version name, path of the report |

The mask of diff reports relies on key names and known shapes. It does not
recognise a secret stored under a neutral name, nor personal information.
**Read a report before you share it** on a forum, in an issue or with an AI
assistant.

---

## If a credential was archived

1. Change it in the service concerned. This is the only step that really
   protects you, since backups contain it too.
2. Move it to `secrets.yaml`.
3. If you also want to remove it from the archive, move the versions concerned to
   the quarantine and let the purge delete them. Do not edit a version:
   `ha-state-verify` would report it as altered, and rightly so.
