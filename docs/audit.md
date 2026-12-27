# Audit engine

## Purpose

The audit engine verifies the structural integrity of extracted Home Assistant versions.

It is designed to detect inconsistencies without modifying archived data.

---

## Core principles

### Observational only

The audit engine never repairs or modifies Home Assistant files.

It only reads, classifies and reports.

---

### Reproducible

The audit operates exclusively on extracted files.

It does not require a running Home Assistant instance and does not depend on external APIs.

---

### Actionable by design

The engine intentionally separates:

- **actionable anomalies**: issues that may require user action;
- **architectural observations**: noteworthy situations that should be reported but do not count as anomalies.

This distinction reduces false positives while preserving observability.

---

## Authority model

Home Assistant entities do not all share the same source of truth.

The audit engine distinguishes two authority classes:

| Authority | Meaning |
|---|---|
| `registry_authority` | Entity is expected to appear in `.storage/core.entity_registry` |
| `runtime_yaml_authority` | Entity may be valid at runtime while being absent from the registry |

This distinction prevents false positives.

Some YAML-defined platforms are expected to function without generating registry entries.

Those cases are reported as architectural observations instead of actionable anomalies.

Platforms currently classified as `runtime_yaml_authority`:

`group`, `utility_meter`, `statistics`, `history_stats`, `manual_alarm_panel`, `zone`.

---

## Configuration loading

The engine starts from `configuration.yaml` and follows includes as Home
Assistant does. Each file is analysed for the integration that loads it, never
for its name or its directory, so any layout gives the same result:
`automations.yaml`, `packages/`, `!include_dir_*`, inline sections, labelled
keys such as `automation ui:`.

Files outside the version are never read. `!secret` values are never resolved.

### Analysis coverage

A verdict is only as good as what could be read. The report has an *Analysis
Coverage* section, and the verdict JSON an `analysis_complete` field:

- a file that cannot be parsed is an anomaly (`unreadable_yaml`): Home Assistant
  refuses such a configuration too;
- an include whose target is absent from the archive makes the analysis
  incomplete when it belongs to an audited integration. It is not an anomaly,
  since the file may simply be outside the archived scope.

---

## Extracted declarations

The declaration extractor identifies YAML-declared entities.

It classifies declarations by confidence level:

| Confidence | Meaning |
|---|---|
| `high` | Entity ID can be reconstructed reliably |
| `partial` | Structure is detected, but entity ID cannot be reconstructed safely |

High-confidence declarations are cross-checked against the registry.

Partial-confidence declarations are recorded for traceability but excluded from registry cross-checks.

---

## Reference extraction

The reference extractor detects entity references from:

- structured YAML keys (`entity_id`, `entity`, `entities`), in automations,
  scripts, templates, scenes, groups and platforms;
- simple Jinja calls, `states.domain.object` and filters such as
  `'sensor.x' | states`, also over several lines;
- dynamic Jinja patterns.

Reference types include:

| Reference type | Meaning |
|---|---|
| `structured` | Entity reference found in structured YAML |
| `jinja_simple` | Static entity reference found in a Jinja call |
| `jinja_dynamic` | Dynamic or partially resolvable Jinja reference |

Dynamic references are tracked separately and are not treated as broken static references.

Comments, descriptions and Jinja comments are not references. Blueprint inputs
are not analysed: their meaning is defined by the blueprint.

---

## Actionable anomalies

The audit engine currently reports the following anomaly classes:

| Type | Meaning |
|---|---|
| `declared_not_in_registry` | High-confidence YAML declaration missing from registry |
| `registry_not_declared` | Registry entity without matching YAML declaration |
| `declared_duplicate` | Same entity declared multiple times in YAML |
| `registry_duplicate` | Duplicate entity ID detected in registry |
| `broken_reference` | Static reference to an entity absent from registry and declarations |
| `non_canonical_entity_id_case` | Reference likely resolves but does not match canonical entity ID form |
| `unreadable_yaml` | File loaded by the configuration that cannot be parsed |

Broken reference severity depends on execution context.

Examples:

- automation and script contexts are considered higher risk;
- template contexts are considered medium risk;
- passive or contextual references may be downgraded.

---

## Architectural observations

Architectural observations are reported separately from anomalies.

They do not increment `total_anomalies`.

Observation types:

| Type | Meaning |
|---|---|
| `runtime_yaml_observation` | YAML declaration belongs to a runtime YAML authority platform and is not expected in registry |
| `unregistered_entity_reference` | Referenced entity declared without `unique_id`: it exists, but the registry cannot confirm it |
| `ui_managed_helper` | Helper without YAML declaration, in a domain managed from the user interface |
| `removed_template_syntax` | `platform: template`, removed in Home Assistant 2026.6 |
| `duplicate_yaml_key` | Key defined twice in the same mapping, the first value is lost |

---

## Configuration file

`--config` is optional. A file that cannot be used stops the audit.

```yaml
# Entities that exist at runtime but never in the registry.
# sun.sun and zone.home are already known.
system_entities:
  - entity_id: sensor.example
    rationale: "Created through the REST API"

# Helper domains declared both in YAML and in the user interface.
ui_managed_domains: [input_boolean]

# Or: every helper is declared in YAML. A domain that disappears from the
# configuration is then an anomaly, not a move to the user interface.
# helpers_declared_in_yaml: true
```

A helper domain that YAML does not declare at all is considered managed from the
user interface without any setting. When YAML declares some helpers of a domain,
the others are reported as `registry_not_declared`, unless the domain is listed
in `ui_managed_domains`.

### What `ok` does not say

- Files that the ingestion left out, because their name announces credentials or
  because they are links, are known only with `--manifests-dir`. Give it: an
  included directory that lacks one of them then makes the audit partial.
- References are searched in automations, scripts, scenes, groups, templates and
  entity platforms. The `source` of a `utility_meter`, an `alert` and dashboards
  are read, not checked.
- An entity that is disabled in Home Assistant is in the registry, and counts as
  existing.
- An included file emptied by mistake is valid YAML that declares nothing.

Declare in `system_entities` what you know to be legitimate, not what you want
to silence.

---

## Severity model

| Severity | Meaning |
|---|---|
| `P0` | Critical structural issue likely to break automation or governance |
| `P1` | Important integrity issue requiring review |
| `P2` | Low-risk or contextual issue |
| `P3` | Informational issue |

---

## Output artifacts

### Markdown report

A bounded human-readable report produced at the path provided via `--report`.

Contains:

- system metadata (engine version, execution date, target path);
- analysis coverage;
- global statistics;
- severity summary;
- anomaly type summary;
- per-anomaly details with evidence and notes;
- architectural observations.

### Verdict JSON

An optional compact machine-readable verdict file produced at the path provided via `--verdict-json`.

Used by the MQTT publication layer. See `docs/mqtt.md` for the payload contract.

Verdict values:

| Verdict | Condition |
|---|---|
| `ok` | Zero actionable anomalies, and the analysis is complete |
| `unknown` | Zero actionable anomalies, but the analysis is incomplete, or there was nothing to analyse |
| `critical` | At least one P0 anomaly |
| `degraded` | Anomalies present, none at P0 |

The verdict JSON includes:

- `contract_version`
- `engine_version`
- `published_at`
- `audited_version` (derived from the `--ha-root` directory name)
- `verdict`
- `total_anomalies`
- `anomaly_categories`
- `report_path`
- `analysis_complete`, `analysed_files`, `coverage_problems` (engine 1.2.0 and later)
- `execution`, `coverage`, `integrity` (engine 1.2.0 and later), see below
- `other_unresolved_includes`: missing includes without effect on this audit, for
  consumers that want to be stricter

### Three separate questions

| Field | Question | Values |
|---|---|---|
| `execution` | Did the audit run to its end? | `succeeded` |
| `coverage` | Was everything it relies on read? | `complete`, `partial` |
| `integrity` | What can be concluded? | `sound`, `anomalies`, `undetermined` |

A partial audit that finds nothing proves nothing: `integrity` is
`undetermined`, the verdict is `unknown` and the exit code `40`. Anomalies found
by a partial audit are real: they are reported, but there may be others.

When the audit fails, no verdict is written and `execution` is absent: the
publisher sends an `error` verdict.

---

## Exit codes

| Exit code | Meaning |
|---:|---|
| `0` | Audit completed, everything was read, no actionable anomalies |
| `30` | Audit completed with actionable anomalies detected |
| `40` | Audit completed without finding anything, but a part of the configuration could not be read |
| `1` | Input validation or configuration error |
| `2` | Internal engine error |

---

## CLI usage

```sh
ha-state-audit \
  --ha-root /path/to/versions/2026-01-15_09-00_HomeAssistant \
  --config  /path/to/config/audit_config.yaml \
  --report  /path/to/reports/audit_2026-01-15.md
```

With verdict JSON for MQTT publication:

```sh
ha-state-audit \
  --ha-root      /path/to/versions/2026-01-15_09-00_HomeAssistant \
  --config       /path/to/config/audit_config.yaml \
  --report       /path/to/reports/audit_2026-01-15.md \
  --verdict-json /path/to/verdicts/latest.verdict.json
```

---

## Non-goals

The audit engine does not:

- repair Home Assistant configurations;
- modify archived versions;
- replace Home Assistant native validation;
- fully resolve runtime-only dynamic templates;
- require Home Assistant to be running.
