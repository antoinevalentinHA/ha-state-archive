# Changelog

All notable changes to this project will be documented in this file.

---

## [0.10.0] — Unreleased

Third-party adoption and archive safety release.

Makes the project usable on any Home Assistant installation, reads current encrypted backups without an external binary, and closes several ways of losing or exposing data.

### Upgrading

- Nothing changes in the set of archived files unless you choose a profile. If your configuration does not follow the `00_*` to `19_*` layout, use `--profile standard` (`HSA_PROFILE=standard`): until now only `configuration.yaml` and a few files were archived.
- The audit sees more. A first run may report anomalies that already existed, and stop reporting others.
- Exit codes are stricter: `ha-state-extract` returns `3` when the most recent backup fails, `4` when an older one does, `ha-state-retention` and `ha-state-purge` return `1` on an invalid configuration and `2` when an operation fails. They used to return `0`, or a traceback.
- An audit that could not read everything and found nothing now gives the verdict `unknown` and the exit code `40`, instead of `ok` and `0`.
- `ha-state-retention` returns `3` when it set versions aside: nothing is moved because of a date taken from the filesystem or of a version that cannot be restored.
- Retention and purge policies are validated. An incomplete policy that was tolerated is now refused, before any action.
- Versions archived earlier have no manifest: `ha-state-verify --record-missing` records one.
- Diff reports generated earlier may contain credentials: regenerate them with `--force`, or delete them.
- New dependency: `python-slugify`.

### Added

- `ingestion`: native decryption of SecureTar backups, including v3 (Home Assistant 2026.4 and later), with the `decrypt` extra. `hassio-tar` becomes optional. Unencrypted backups, `homeassistant.tar`, and archives with or without `./` prefix are supported.
- `ingestion`: `--profile standard` for any configuration layout, `--scope` for a custom one. `secrets.yaml` and credential stores are excluded in every case. Files left out of the archive are reported.
- `ingestion`: `--restore-missing`, `--stabilization-delay`, `--manifests-dir`, `--quarantine-dir`, `HASSIO_PASSWORD_FILE`, and a warning when clear-text credentials are archived.
- `ingestion`: limits on the number and size of files and on the free space (`--max-files`, `--max-file-size`, `--max-total-size`), and a warning when a value of `secrets.yaml` is copied in an archived file.
- `audit`: `execution`, `coverage`, `integrity` and `other_unresolved_includes` fields in the verdict.
- `ha-state-verify`: integrity manifests and verification of archived versions.
- `diff`: `--compare` for any two versions, without release tags.
- `audit`: analysis coverage, in the report and in the verdict (`analysis_complete`, `analysed_files`, `coverage_problems`).
- `audit`: an audit that found nothing to analyse concluded `ok`. It is now `unknown`.
- `audit`: `--manifests-dir` tells which included files were left out of the archive: the audit is then partial. Unreadable directories, `homeassistant:` and entity platform includes count too.
- `audit`: `helpers_declared_in_yaml` makes the disappearance of a helper domain an anomaly.
- `mqtt`: a verdict file that contradicts the exit code, or is dated in the future, is no longer published.
- `scripts/run_pipeline.sh`: the version audited is that of the most recent backup, or none. An empty or unmounted backup directory, a lost version or a wrong date republished an older verdict as new. Two pipelines no longer overlap.
- `audit`: every included file is opened, even when no check uses it; an unreadable one can no longer hide behind a complete audit.
- `audit`: `unreadable_yaml` anomaly; `unregistered_entity_reference`, `ui_managed_helper`, `removed_template_syntax` and `duplicate_yaml_key` observations; `ui_managed_domains` setting. `--config` is optional.
- `mqtt`: TLS, error verdicts sent when the extraction fails.
- `init`: purge policy and audit configuration.
- Container image: decryption, `ha-state-pipeline`, `ha-state-watch`. Compose, MQTT, scope and Home Assistant examples, which were empty or missing.
- Documentation: quick start, corpus contract, sensitive data, recovery.

### Changed

- `audit` 1.2.0: files are analysed for the integration that loads them, following includes, packages and labelled keys, instead of the name of their directory.
- `audit`: groups and scenes are searched for references.
- `audit`: entity ids are derived from names with the library Home Assistant uses (`°`, `œ`, `ß`, non-Latin scripts...).
- `diff`: credential values are masked, `--no-redact` disables it. `secrets.yaml` is excluded.
- `scripts/watch_new_backup.sh`: watches the backups when `HSA_BACKUP_DIR` is set, instead of the versions that the pipeline creates.
- Container images are published by hand, from a qualified candidate (`docs/image_release.md`). A merge or a tag no longer publishes anything.
- `scripts/run_pipeline.sh`: `HSA_AUDIT_CONFIG`, `HSA_HASSIO_TAR` and MQTT are optional.
- `init`: the generated retention policy uses the `quarantine/` directory that the command creates.

### Fixed

- `ingestion`: a file name could execute shell commands. No shell is used any more.
- `ingestion`: `--force` deleted the existing version before extracting, and lost it on failure. It is now quarantined with its manifest, after success. The archive holds a complete version at every step, even when the run is interrupted.
- `ingestion`: files are flushed to disk before a version is presented as complete.
- `ingestion`: two backups with the same name and minute, a dangling link, or a file name with an impossible date stopped the extraction.
- `ingestion`: a truncated or corrupted backup could be reported as a success. The whole stream is verified.
- `ingestion`: quarantined or purged versions were extracted again.
- `ingestion`: a passing failure (damaged or unreadable backup) erased the record of a version already archived. It could then be replaced, or come back after its purge. The record is kept, and marks the retired versions (`retired`).
- `ingestion`: one unreadable old backup stopped the extraction of the new ones.
- `ingestion`: a version missing from both the archive and the quarantine is reported by a warning, and as `ABSENT` by `ha-state-verify`.
- `ingestion`: a run interrupted before saving its state failed forever. Concurrent runs are refused.
- `audit`: YAML files with tags other than `!secret` were dropped silently. Unreadable files and an unusable audit configuration are now explicit.
- `audit`: false `broken_reference` for `sun.sun`, `zone.home`, and entities declared without `unique_id`; references missed in multi-line templates, `states.domain.object`, and scenes; comments taken for references.
- `audit`: includes could read files outside the version.
- `retention`: an empty or incomplete version could push a sound one into quarantine.
- `retention`: versions of the same day were not ordered by time, so that the most recent one could be quarantined and an older one kept.
- `retention`: a protected version whose label is a single word was not recognised as protected.
- `retention`: a protection rule written with spaces or underscores could silently match nothing.
- `retention`: the most recent version could be quarantined when backups had stopped.
- `retention`: an artifact could be nested into another one already in quarantine.
- `purge`: `true` was accepted as a number of days, and a dated symbolic link redirected the deletion to another folder.
- `retention`, `purge`: a report is written before acting. No trace, no action.
- `mqtt`: a refused connection was reported as a timeout, and a silent broker blocked the pipeline forever.
- `scripts`: missing executable permission, modules not found without installation, `@eaDir` audited as the latest version, verdict of an older version left in place after a failure.
- `docs`: files that were not UTF-8, container tags written with a `v` prefix.

---

## [0.9.0] — 2026-05-22

Release diff anchor model release.

Extends release anchor detection to support semantic patch versions.
Aligns the diff engine, documentation and contract tests around canonical `(major, minor, patch)` ordering.

### Changed

- `diff/release_diff.py`: release anchors now support `vN.M.P` in addition to `vN` and `vN.M`.
- `diff/release_diff.py`: canonical ordering now uses `(major, minor, patch)` with missing components normalized to `0`.
- `diff/release_diff.py`: duplicate anchor detection now operates on the normalized triplet rather than textual spelling.
- `docs/diff.md`: release anchor documentation updated to describe patch versions, triplet normalization and duplicate handling.
- `tests/test_release_diff_contract.py`: contract tests extended for patch anchors, equivalent triplet collisions, suffix absorption and index sorting.

### Fixed

- `diff/release_diff.py`: patch release anchors such as `v15.5.1` are no longer silently parsed as their `(major, minor)` prefix and conflated with the corresponding minor anchor.
- `diff/release_diff.py`: `version_key()` now correctly handles patch tags such as `v15.5.1` instead of falling back to the sentinel, preventing such couples from being mis-sorted in release indexes.

---

## [0.8.0] — 2026-05-15

Code quality release.

Corrects five defects identified during the v0.7.0 audit.
No changes to pipeline logic or output contracts.

### Fixed

- `tools/init_project.py`: `_results` module-level mutable state replaced by a local `results` list passed explicitly to all operations. `main()` is now reentrant. Duplicated `_parse_with_argv` function removed — `_build_parser()` introduced as the single parser factory, used by `main(argv)` directly.
- `retention/quarantine_purger.py`: validation error message corrected from `quarantine_min_age_days_must_be_positive_integer` to `quarantine_min_age_days_must_be_non_negative_integer`. The value `0` (immediate purge) was already accepted by the code; the message now reflects the actual contract.
- `audit/audit_engine.py`: dead branch removed from `_write_verdict_json`. The `elif p1_count > 0` / `else` duplication is replaced by a single `else` branch with an explicit comment: all non-critical anomalies (P1, P2, P3) degrade the verdict to `degraded`.
- `diff/release_diff.py`: legacy `typing` imports (`Dict`, `List`, `Optional`, `Tuple`) replaced by native Python 3.10+ annotations (`dict`, `list`, `str | None`, `tuple`). The `from typing import` line is removed entirely.
- `pyproject.toml`: `pytest` added to `[project.optional-dependencies] dev`. `pip install .[dev]` now installs the test suite dependencies.
- `tests/test_quarantine_purger_contract.py`: `test_q2` updated to match the corrected validation error message `quarantine_min_age_days_must_be_non_negative_integer`.

---

## [0.7.0] — 2026-05-15

CI maintenance and project initialization release.

Updates GitHub Actions workflow to Node 24-based actions.
Adds `ha-state-init`, the first user-facing setup command.
Adds contract test harness covering all pipeline modules.
No changes to pipeline logic or contracts.

### Added

- `scripts/init_project.py` (`ha-state-init`): conservative project initializer. Creates the expected directory structure under `--root` and generates a minimal `config/retention_policy.yaml` when absent. Dry-run by default — `--apply` required for any filesystem write. Never overwrites existing files or directories. Never deletes anything.
- `src/ha_state_archive/tools/__init__.py`: new `tools` subpackage.
- `src/ha_state_archive/tools/init_project.py`: installable module backing the `ha-state-init` CLI entry point.
- `tests/conftest.py`: test configuration. Provides a paho-mqtt stub for environments where paho is not installed.
- `tests/test_init_project_contract.py`: 6 contractual invariants (I1–I6) covering dry-run isolation, directory creation, retention policy generation, idempotence, no-overwrite, and `install_check` compatibility.
- `tests/test_quarantine_purger_contract.py`: contract tests for `quarantine_purger`.
- `tests/test_release_diff_contract.py`: contract tests for `release_diff`.
- `tests/test_retention_manager_contract.py`: contract tests for `retention_manager`.
- `tests/test_verdict_mqtt_contract.py`: contract tests for `publish_audit_mqtt`.

### Changed

- `.github/workflows/tests.yml`: `actions/checkout` updated from `v4` to `v5`, `actions/setup-python` updated from `v5` to `v6`. Both actions now run on Node 24, resolving the Node 20 deprecation warning.
- `pyproject.toml`: version bumped to `0.7.0`. `ha-state-init` entry point added (`ha_state_archive.tools.init_project:main`).

---

## [0.6.0] — 2026-05-14

Continuous integration release.

Adds GitHub Actions workflow running the 22 contractual invariants on every push and pull request.
No changes to pipeline logic, contracts, or packaging.

### Added

- `.github/workflows/tests.yml`: CI workflow executing `pip install .` followed by `pytest` on `ubuntu-latest` / Python 3.11. Triggered on push and pull request.

---

## [0.5.0] — 2026-05-14

Packaging release.

Makes `ha-state-archive` installable as a proper Python package via `pip install .`.
No changes to pipeline logic or contracts.

### Added

- `[project.scripts]` in `pyproject.toml`: six CLI entry points exposed after installation.
  - `ha-state-extract` → `ha_state_archive.ingestion.extract:main`
  - `ha-state-audit` → `ha_state_archive.audit.audit_engine:main`
  - `ha-state-diff` → `ha_state_archive.diff.release_diff:main`
  - `ha-state-retention` → `ha_state_archive.retention.retention_manager:main`
  - `ha-state-purge` → `ha_state_archive.retention.quarantine_purger:main`
  - `ha-state-publish-mqtt` → `ha_state_archive.mqtt.publish_audit_mqtt:main`

### Changed

- `audit/audit_engine.py`: CLI logic extracted from `if __name__ == "__main__"` block into a proper `main(argv=None) -> int` function. `if __name__` guard updated to `sys.exit(main())`. No change to audit logic.
- `audit/audit_engine.py`: `argparse`, `sys`, `datetime`, `timezone` promoted to module-level imports.

---

## [0.4.0] — 2026-05-14

Environment verification release.

Adds `scripts/install_check.py`, the first user-facing entry point into the project.
No changes to pipeline modules or contracts.

### Added

- `scripts/install_check.py` — environment verifier. Checks Python version, root path, expected subdirectories, retention policy, optional MQTT credentials, package importability, and required system commands. stdlib only, no dependency on the package it verifies.
- `README.md`: Getting started section with `install_check.py` usage and documented directory structure with `required` / `recommended` distinction.

### Design

- Exit codes: `0` (ready), `1` (ready with warnings), `2` (environment not ready).
- `--root` required, explicit. `--mqtt-env` optional, explicit. No implicit path discovery.
- `package not importable` → `WARN`, not `FAIL`. The verifier must run before installation.

---

## [0.3.0] — 2026-05-14

Contract test harness release.

Adds pytest coverage for the four core modules. No functional changes to the pipeline or output contracts, except one bug fix surfaced by the new tests.

### Added

- Contract-level pytest coverage for retention classification, quarantine purge safety, release anchor detection, and MQTT verdict validation.
- Tests covering 22 explicit contractual invariants across 4 modules (`retention_manager`, `quarantine_purger`, `release_diff`, `publish_audit_mqtt`).

### Fixed

- `mqtt/publish_audit_mqtt.py`: `read_verdict_json` now requires all 8 contract keys (`anomaly_categories` and `report_path` were missing from `_REQUIRED_VERDICT_KEYS`), matching the MQTT payload schema documented in `docs/mqtt.md` and corrected in `0.2.1`.

---

## [0.2.2] — 2026-05-14

Bug fix release.

Corrects three defects identified during the `0.2.1` audit.
No functional changes to the pipeline logic or output contracts.

### Fixed

- `diff/release_diff.py`: `__version__ = "1.0.0"` was positioned before `from __future__ import annotations`, causing a `SyntaxError` at import time. Moved after the full imports block.
- `mqtt/publish_audit_mqtt.py`: `mqtt.Client()` instantiated without `CallbackAPIVersion`, deprecated in paho-mqtt 2.x. Replaced with `mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)`.
- `retention/retention_manager.py`: report header emitted a hardcoded `Script version: 0.1.0` string. Replaced with a `__version__` module constant (`"1.0.0"`) referenced at report generation time.

---

## [0.2.1] — 2026-05-14

Coherence and documentation hardening patch.

Corrects metadata and documentation inconsistencies identified after the `0.2.0` release.
No functional changes to any runtime module.

### Fixed

- `pyproject.toml`: version aligned to `0.2.1` (was `0.2.0` while archive was already named `0.2.1`).
- `config/retention_policy.example.yaml`: restored annotated content (file was empty in `0.2.0`).
- `docs/mqtt.md`: audit verdict payload table updated to include `anomaly_categories` and `report_path` fields, consistent with the schema written by `audit_engine.py` and documented in `docs/audit.md`.
- `examples/mqtt_payload.example.json`: `engine_version` updated from `0.1.0` to `1.1.1`, matching the current `audit_engine.py` release.

### Documentation

- `CHANGELOG.md`: added missing `docs/ingestion.md` entry under `[0.2.0]` Added section.

---

## [0.2.0] — 2026-05-14

Pipeline integrity release.

Closes all blocking issues identified in the v0.1.0 audit: the ingestion
module was absent, the audit-to-MQTT verdict path was broken, and the
orchestration script was missing required arguments throughout.

### Added

#### Ingestion

- `src/ha_state_archive/ingestion/extract.py` — Home Assistant encrypted backup ingestion module.
  - Decrypts and extracts relevant configuration and state files using `hassio-tar`.
  - Produces immutable versioned directories under a configurable `versions/` root.
  - Atomic extraction via staging directory and atomic rename.
  - SHA256-based state file prevents redundant reprocessing.
  - Tolerates older backup structures with partial patrimony coverage.
  - Supports `--latest-only`, `--limit`, `--since-date`, `--force`, `--dry-run`, `--stop-on-error`.
  - `HASSIO_PASSWORD` required but never logged.
  - All paths configurable via CLI arguments or `HSA_*` environment variables.
  - No hardcoded paths. No side effects on the backup source directory.

- `src/ha_state_archive/ingestion/__init__.py` — Package declaration.
- `docs/ingestion.md` — Ingestion module reference documentation.

### Changed

#### Audit engine

- `src/ha_state_archive/audit/audit_engine.py` — Added `--verdict-json` output.
  - New optional argument `--verdict-json`: writes a compact machine-readable verdict JSON file alongside the existing Markdown report.
  - Verdict schema: `contract_version`, `engine_version`, `published_at`, `audited_version`, `verdict`, `total_anomalies`, `anomaly_categories`, `report_path`.
  - Verdict values derived from anomaly severity: `ok` (zero anomalies), `critical` (P0 present), `degraded` (P1 or lower present).
  - `audited_version` set to the `ha_root` directory name, consistent with the ingestion layer naming convention.
  - Atomic write via `.tmp` + replace.
  - `report_path` backfilled into the verdict JSON after the Markdown report is written.
  - Existing behaviour unchanged when `--verdict-json` is not provided.

#### Retention engine

- `src/ha_state_archive/retention/retention_manager.py` — Hardened `extract_logical_name()`.
  - Expected directory name format (`YYYY-MM-DD_HH-MM_<label>_<id>`) is now documented in the function.
  - Non-conforming names now emit an explicit warning on stderr instead of silently falling back to the full name.
  - Classification behaviour for conforming names is unchanged.

#### Pipeline scripts

- `scripts/run_pipeline.sh` — Complete rewrite of argument wiring.
  - All three modules now receive their required arguments.
  - `extract.py` receives `--backup-dir`, `--versions-dir`, `--temp-dir`, `--state`, `--hassio-tar`.
  - `audit_engine.py` receives `--ha-root` (resolved from the latest extracted version), `--config`, `--report`, `--verdict-json`.
  - `publish_audit_mqtt.py` receives `--verdict-json`, `--audit-rc`, optional `--mqtt-env`, `--strict-freshness`.
  - Pre-flight checks for all required `HSA_*` variables with explicit error messages.
  - `HSA_MQTT_ENV` optional: MQTT credentials fall back to environment variables when not set.
  - Required variables: `HSA_BACKUP_DIR`, `HSA_AUDIT_CONFIG`, `HSA_HASSIO_TAR`.

#### Configuration

- `config/retention_policy.example.yaml` — Filled with fully annotated content.
  - All policy keys documented with purpose, expected values, and default rationale.
  - Includes notes on the versioned directory naming convention used by `extract_logical_name()`.

### Fixed

- Pipeline end-to-end execution was entirely broken in v0.1.0:
  - `extract.py` was absent; `run_pipeline.sh` referenced a non-existent module.
  - `audit_engine.py` was called without required arguments; every run failed immediately with an argparse error.
  - `publish_audit_mqtt.py` expected a verdict JSON that no component produced.
- `CHANGELOG.md` was empty in v0.1.0.
- `config/retention_policy.example.yaml` was empty in v0.1.0.

---

## [0.1.0] — 2026-05-13

First public release of `ha-state-archive`.

### Added

#### Audit engine

- `src/ha_state_archive/audit/audit_engine.py` — Structural integrity audit for extracted Home Assistant versions.
  - Cross-checks YAML declarations against `core.entity_registry`.
  - Detects: `declared_not_in_registry`, `registry_not_declared`, `declared_duplicate`, `registry_duplicate`, `broken_reference`, `non_canonical_entity_id_case`.
  - Separates actionable anomalies (P0–P3) from architectural observations (`runtime_yaml_observation`).
  - Severity model: P0 for critical platforms and automation/script references, P1 for standard mismatches, P2 for non-critical cases.
  - Produces a bounded Markdown report.
  - Exit codes: `0` (OK), `30` (anomalies detected), `2` (internal error).

- `src/ha_state_archive/audit/include_resolver.py` — Recursive `!include` graph resolver.
  - Supports all HA include tags: `!include`, `!include_dir_list`, `!include_dir_named`, `!include_dir_merge_list`, `!include_dir_merge_named`.
  - Cycle detection. Missing file warnings without hard failure.

- `src/ha_state_archive/audit/declaration_extractor.py` — YAML declaration extractor.
  - High-confidence extraction for: `input_boolean`, `input_text`, `input_number`, `input_datetime`, `input_select`, `counter`, `timer`, `utility_meter`, `group`, `manual_alarm_panel`, `history_stats`, `zone`.
  - Partial extraction for: `template`.
  - Authority classification: `registry_authority` vs `runtime_yaml_authority`.
  - Local HA-compatible slugify implementation with inline test cases.

- `src/ha_state_archive/audit/registry_reader.py` — `core.entity_registry` reader.
  - Local-platform filtering. External config entry exclusion.

- `src/ha_state_archive/audit/reference_extractor.py` — Static entity reference extractor.
  - Structured key extraction (`entity_id`, `entity`, `entities`).
  - Jinja2 simple function extraction (`states`, `is_state`, `state_attr`, `has_value`, `is_state_attr`).
  - Dynamic reference detection (`<dynamic>`, `<prefix:...>`, `<expand_or_area>`).

#### Diff engine

- `src/ha_state_archive/diff/release_diff.py` — Release-to-release Markdown diff generator.
  - Semantic release anchor detection via version tag pattern (`vN`, `vN.M`).
  - SHA256 snapshot integrity for idempotent generation.
  - Volatile file exclusion (`.storage/`, databases, logs, caches).
  - Bounded output: `MAX_LINES_PER_FILE = 500`, `MAX_DETAILED_FILES = 100`, `MAX_OUTPUT_SIZE_BYTES = 1 MB`.
  - Persistent release state and index generation.
  - Supports `--dry-run`, `--force`, `--couple`.

#### Retention engine

- `src/ha_state_archive/retention/retention_manager.py` — Archive retention classifier and quarantine manager.
  - Asymmetric retention: protected releases, critical artifacts, automatic backups, temporal candidates.
  - Quarantine-before-purge: no direct deletion.
  - Dry-run by default. `--apply` required for moves.
  - Decisions: `KEEP_MAJOR`, `KEEP_CRITICAL`, `KEEP_AUTOMATIC_RECENT`, `QUARANTINE_AUTOMATIC_OLD`, `KEEP_RECENT`, `KEEP_DAILY`, `KEEP_WEEKLY`, `CANDIDATE_DELETE`.

- `src/ha_state_archive/retention/quarantine_purger.py` — Delayed quarantine purge engine.
  - Strict path validation: target must be strictly under quarantine root.
  - Double confirmation: `allow_purge: true` (policy) + `--apply` (CLI).
  - Date-keyed quarantine directories (`YYYY-MM-DD`). Non-conforming directories are preserved.
  - Decisions: `PURGE_QUARANTINE_EXPIRED`, `KEEP_QUARANTINE_RECENT`, `KEEP_QUARANTINE_UNDATED`, `KEEP_QUARANTINE_INVALID`, `PURGE_ERROR`.

#### MQTT supervision

- `src/ha_state_archive/mqtt/publish_audit_mqtt.py` — Compact audit verdict publisher.
  - Publishes the verdict JSON produced by the audit engine to a configurable MQTT topic.
  - Payload contract v1.0.0: `contract_version`, `engine_version`, `published_at`, `audited_version`, `verdict`, `total_anomalies`.
  - Verdict values: `ok`, `degraded`, `critical`, `error`, `unknown`.
  - MQTT credentials via environment variables or strict env file.
  - Optional `--strict-freshness` mode (5-minute verdict freshness window).
  - Exit codes: `0` (published), `1` (connection or publication failure), `2` (configuration error).

#### Pipeline scripts

- `scripts/run_pipeline.sh` — Full ingestion → audit → MQTT publication pipeline.
- `scripts/watch_new_backup.sh` — Watcher for new backup stabilization.
  - Double `du -s` measurement with configurable stabilization delay.
  - PID-based lockfile. Version tracking via last-processed state file.

#### Configuration

- `config/retention_policy.example.yaml` — Retention policy template.
- `examples/retention_policy.example.yaml` — Retention policy example.
- `examples/quarantine_purger_policy.example.yaml` — Purge policy example.
- `examples/mqtt_payload.example.json` — MQTT verdict payload example.

#### Documentation

- `docs/architecture.md` — High-level pipeline architecture and design philosophy.
- `docs/invariants.md` — Normative architectural invariants (I-1 through I-17).
- `docs/audit.md` — Audit engine reference.
- `docs/diff.md` — Diff engine reference.
- `docs/retention.md` — Retention engine reference.
- `docs/purge.md` — Quarantine purge engine reference.
- `docs/mqtt.md` — MQTT supervision contract.
- `docs/synology_dsm.md` — Synology DSM integration guide.
