# MQTT supervision

## Purpose

`ha-state-archive` can publish audit and pipeline state to MQTT for external supervision.

This allows Home Assistant, or any other monitoring system, to observe archive integrity without owning the archival process.

MQTT is a projection layer only.

It does not:
- run the audit;
- decide the audit verdict;
- publish detailed anomalies;
- publish Markdown reports;
- modify archived versions.

---

## Default topic

```text
ha_state_archive/audit/state
```

---

## Publisher module

```text
src/ha_state_archive/mqtt/publish_audit_mqtt.py
```

---

## Payload contract

Example payload:

```json
{
  "contract_version": "1.0.0",
  "engine_version": "1.2.1",
  "published_at": "2026-01-01T00:00:00Z",
  "audited_version": "2026-01-01_00-00_HomeAssistant",
  "verdict": "ok",
  "total_anomalies": 0,
  "anomaly_categories": [],
  "report_path": "/path/to/reports/audit_2026-01-01_00-00-00.md"
}
```

---

## Required fields

| Field | Type | Meaning |
|---|---|---|
| `contract_version` | string | Payload contract version |
| `engine_version` | string or null | Audit engine version |
| `published_at` | string | UTC ISO 8601 timestamp |
| `audited_version` | string or null | Archived version audited |
| `verdict` | string | Compact audit verdict |
| `total_anomalies` | integer or null | Number of detected anomalies |
| `anomaly_categories` | array or null | Anomaly types detected (empty array when verdict is `ok`) |
| `report_path` | string or null | Absolute path to the generated Markdown report |

---

## Additional fields

Published since engine 1.2.0. Consumers must accept their absence.

| Field | Type | Meaning |
|---|---|---|
| `analysis_complete` | boolean | `false` when a part of the configuration could not be read |
| `analysed_files` | integer | Number of YAML files read |
| `coverage_problems` | integer | Files or directories that could not be read |
| `execution` | string | `succeeded` when the audit ran to its end |
| `coverage` | string | `complete` or `partial` |
| `integrity` | string | `sound`, `anomalies` or `undetermined` |
| `other_unresolved_includes` | list of strings | Missing includes of integrations this audit does not analyse, `logger` for example. They do not change the verdict |

`integrity` is `sound` only after a complete audit. See `docs/audit.md`.

---

## Verdict values

| Verdict | Meaning |
|---|---|
| `ok` | Audit completed, everything was read, no anomaly |
| `degraded` | Audit completed with non-critical anomalies |
| `critical` | Audit completed with critical anomalies |
| `error` | Audit execution or verdict publication failed |
| `unknown` | No reliable verdict is available: nothing was found, but a part of the configuration could not be read |

---

## MQTT configuration

Credentials must not be stored in the repository.

The publisher can read MQTT configuration from environment variables:

```text
MQTT_HOST
MQTT_PORT
MQTT_USERNAME
MQTT_PASSWORD
```

Or from an external env file:

```text
MQTT_HOST="127.0.0.1"
MQTT_PORT="1883"
MQTT_USERNAME="user"
MQTT_PASSWORD="password"
```

The env file parser is intentionally strict:
- uppercase keys only;
- quoted values only;
- unknown lines are ignored, with a warning giving their number but not their content;
- missing required keys make the publisher fail with exit code `2`.

---

Two optional keys enable an encrypted connection, usually on port 8883:

```text
MQTT_TLS="true"
MQTT_CA_FILE="/path/to/ca.pem"
```

Without `MQTT_TLS="true"`, credentials travel in clear text: use a trusted
network and a dedicated broker account. Without `MQTT_CA_FILE`, the system
certificate authorities are used.

---

## CLI usage

Example using environment variables:

```sh
python -m ha_state_archive.mqtt.publish_audit_mqtt \
  --verdict-json /path/to/latest.verdict.json \
  --audit-rc 0
```

Example using an external MQTT env file:

```sh
python -m ha_state_archive.mqtt.publish_audit_mqtt \
  --verdict-json /path/to/latest.verdict.json \
  --audit-rc 0 \
  --mqtt-env /path/to/mqtt.env
```

Example with strict freshness:

```sh
python -m ha_state_archive.mqtt.publish_audit_mqtt \
  --verdict-json /path/to/latest.verdict.json \
  --audit-rc 0 \
  --mqtt-env /path/to/mqtt.env \
  --strict-freshness
```

Example with a custom topic:

```sh
python -m ha_state_archive.mqtt.publish_audit_mqtt \
  --verdict-json /path/to/latest.verdict.json \
  --audit-rc 0 \
  --topic custom/archive/audit/state
```

---

## MQTT properties

| Property | Default |
|---|---|
| Topic | `ha_state_archive/audit/state` |
| Retain | `true` |
| QoS | `1` |

QoS can be changed with:

```sh
--qos 0
```

Accepted values are `0`, `1`, and `2`.

---

## Strict freshness

By default, the publisher accepts and republishes the latest available verdict JSON.

With:

```sh
--strict-freshness
```

the verdict JSON must be newer than 5 minutes.

This mode is intended for immediate pipeline execution, where the audit has just produced the verdict file.

---

## Error payload

If no usable verdict can be produced, the publisher emits an error payload.

Example:

```json
{
  "contract_version": "1.0.0",
  "engine_version": null,
  "published_at": "2026-01-01T00:00:00Z",
  "audited_version": null,
  "verdict": "error",
  "total_anomalies": null,
  "error_reason": "verdict_json_missing",
  "error_detail": ""
}
```

---

## Error reasons

| Reason | Meaning |
|---|---|
| `verdict_json_missing` | Verdict JSON file is missing |
| `verdict_json_malformed` | Verdict JSON is invalid or incomplete |
| `verdict_json_stale` | Verdict JSON is too old in strict freshness mode, or belongs to another run |
| `audit_engine_unexpected_exit_code` | Audit command returned an unexpected exit code |
| `extraction_failed` | The pipeline could not extract the backup, no audit was run |
| `no_version_available` | The most recent backup has no version to audit, or there is no backup |

The last two are sent by the pipeline with `--error-reason`, instead of
`--verdict-json` and `--audit-rc`. Messages are retained by the broker: without
them, the verdict of an older version would hide a broken pipeline.

---

## Home Assistant

`examples/home_assistant_sensors.example.yaml` is a ready-to-use package. It also
watches the age of the last message, the only sign of a pipeline that no longer
runs.

---

## Exit codes

| Exit code | Meaning |
|---:|---|
| `0` | MQTT publication completed |
| `1` | MQTT connection or publication failed |
| `2` | MQTT configuration is invalid or missing |

---

## Design rule

MQTT is a projection layer only.

It must not contain:
- audit logic;
- retention logic;
- archival decisions;
- detailed anomaly lists;
- Markdown report content;
- notification logic;
- remediation logic.

Detailed audit reports remain local artifacts.
