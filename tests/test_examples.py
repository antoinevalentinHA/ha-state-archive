"""Published examples must work as they are."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from ha_state_archive.audit.audit_engine import __version__ as audit_version
from ha_state_archive.audit.include_resolver import load_document
from ha_state_archive.ingestion.scope import load_scope
from ha_state_archive.mqtt.publish_audit_mqtt import load_mqtt_config, read_verdict_json
from ha_state_archive.retention import quarantine_purger, retention_manager

REPO = Path(__file__).parent.parent
EXAMPLES = REPO / "examples"


@pytest.mark.parametrize("path", sorted(EXAMPLES.iterdir()), ids=lambda p: p.name)
def test_no_example_is_empty(path):
    assert path.read_text(encoding="utf-8").strip()


def test_policies_and_scope_are_accepted():
    for path in (EXAMPLES / "retention_policy.example.yaml", REPO / "config/retention_policy.example.yaml"):
        retention_manager.load_policy(path)
    policy = quarantine_purger.load_policy(EXAMPLES / "quarantine_purger_policy.example.yaml")
    assert quarantine_purger.validate_policy(policy) == [quarantine_purger.ERROR_ALLOW_PURGE]
    assert not load_scope(EXAMPLES / "scope.example.yaml").selects("secrets.yaml")


def test_mqtt_examples(monkeypatch):
    for key in ("MQTT_TLS", "MQTT_CA_FILE"):
        monkeypatch.delenv(key, raising=False)
    assert load_mqtt_config(str(EXAMPLES / "mqtt.env.example"))["tls"] is False
    data, _, _, valid = read_verdict_json(str(EXAMPLES / "mqtt_payload.example.json"))
    assert valid and data["engine_version"] == audit_version


def test_home_assistant_package_uses_published_fields():
    path = EXAMPLES / "home_assistant_sensors.example.yaml"
    assert load_document(path).error is None
    payload = json.loads((EXAMPLES / "mqtt_payload.example.json").read_text())
    assert set(re.findall(r"value_json\.(\w+)", path.read_text())) <= set(payload)


def test_compose_mounts_are_safe():
    services = yaml.safe_load((EXAMPLES / "compose.example.yml").read_text())["services"]
    assert services["ha-state-archive"]["volumes"][0].endswith(":ro")
    assert services["ha-archive-search"]["volumes"] == ["./data/versions:/versions:ro"]


def test_versions_are_consistent():
    version = re.search(r'^version = "(.+)"', (REPO / "pyproject.toml").read_text(), re.M)[1]
    assert f"## [{version}]" in (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
