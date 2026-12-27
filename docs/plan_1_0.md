# Plan for 1.0

Two changes are studied here. Neither is implemented. The first is decided, the
second is a proposal.

---

## 1. `standard` becomes the default profile

Today, without `--profile`, only the historical `00_*` to `19_*` directories are
archived. A new user with an ordinary configuration gets an almost empty
archive, and a warning. At 1.0, `standard` becomes the default.

### What would go wrong with a plain switch

An installation that relies on the implicit default would see, on one date:

- every newly selected file reported as *added* by the diff, although nothing
  changed in Home Assistant;
- new audit findings, in files that were not analysed before;
- credentials written in those YAML files, archived for the first time;
- a few files *deleted* from the numbered directories, because `numbered` keeps
  every type of file there and `standard` only keeps configuration files. For an
  archive that documents itself in `00_documentation`, this is a loss.

### Steps

| Version | Behaviour without an explicit profile |
|---|---|
| 0.10 | `numbered`. A warning lists what is left out |
| 0.11 | `numbered`. A warning announces the change and names the setting that avoids it |
| 1.0 | New archive: `standard`. Existing archive: **the profile of its last version is kept**, with a warning |
| later | The profile must be explicit for an archive made with `numbered` |

The third row is what makes the migration controlled: the state file already
records the scope of every version, so an existing archive never changes scope
by itself. `HSA_PROFILE=numbered` remains supported without a time limit.

### Conditions before releasing 1.0

- [ ] test: an archive whose state says `numbered`, or has no scope (before
      0.10), stays `numbered`;
- [ ] test: an empty state file gives `standard`;
- [ ] the diff says when its two versions have different scopes, instead of
      presenting the difference as changes of the configuration;
- [ ] a documented way to preview the change: extraction with `--profile
      standard` into another directory, then `ha-state-release-diff --compare`;
- [ ] Compose, `ha-state-init` and the DSM guide set the profile explicitly.

---

## 2. Dashboards edited in the user interface

Dashboards edited in the Home Assistant interface live in `.storage/`, not in
YAML. They are often the largest part of the work of a user, and are absent
from the archive. An entity used only there is also invisible to a search.

### Why `.storage/` cannot simply be opened

It also contains accounts, password hashes, tokens and the credentials of every
integration. A pattern such as `.storage/**` must stay impossible to write in a
scope file. This is why the option would not be a scope pattern.

Dashboards themselves are not harmless: an `iframe` or camera card may contain
an address with a token, and views often name people and places.

### Proposal

`--include-dashboards`, **off by default**, never enabled by a profile, a scope
file or an upgrade.

1. **Closed list.** Only `.storage/lovelace`, `.storage/lovelace.<id>` and
   `.storage/lovelace_dashboards`, at the root, as regular files.
   `lovelace_resources` is left out: addresses of resources may carry tokens.
   Any other name stays denied.
2. **Checked content.** A file is accepted only if it is JSON, if its internal
   `key` matches its file name, and if it has the expected structure. A name is
   not enough to trust a content.
3. **Refusal when in doubt.** A file in which a credential is recognised (the
   detection used by the diff, plus addresses with a user or a query token) is
   **not archived**. The log names the file, never the value. The rest of the
   version is archived. Masking was rejected: a version is a faithful copy or
   it is not there, otherwise its manifest proves nothing.
4. **Recorded.** The option is written in the state and in the manifest, so that
   the diff can tell "not archived" from "deleted".
5. **Reversible.** Disabling the option stops the collection. It does not clean
   existing versions: their retention does.

### What it cannot guarantee

The detection recognises shapes and key names. A secret written in the title of
a card is not recognised. Names of people and rooms are archived as they are.
Someone who cannot accept this must not enable the option.

### Effects on other components

| Component | Effect |
|---|---|
| [Corpus contract](corpus_contract.md) | Guarantee 5 says that `.storage/core.entity_registry` is alone in `.storage/`. It must be amended first, with a new minor version of the contract |
| Audit | None in a first step: dashboards would not be analysed. References from dashboards would be a separate decision |
| Diff | A dashboard is a single JSON document: it must be shown indented to be readable |
| `ha-archive-search` | The files have no extension, so they are not searched today, and `.storage/` is not traversed. Nothing is exposed by accident, but the option has little value until it is supported there, explicitly |

### Recommendation

Implement it after 0.10, once the contract is amended, and together with its
support in `ha-archive-search`. Tests must come first: every other file of a
realistic `.storage/` refused, disguised paths, a file whose content does not
match its name, and a dashboard holding a token.
