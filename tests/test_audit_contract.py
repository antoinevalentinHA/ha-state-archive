from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ha_state_archive.audit import audit_engine
from ha_state_archive.audit.declaration_extractor import _ha_slugify


class Instance:
    def __init__(self, root: Path) -> None:
        self.base = root
        self.root = root / "2026-12-01_04-45_Demo_abcd1234"
        self.root.mkdir()
        self.registry()

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def registry(self, *entities: tuple[str, str]) -> None:
        self.write(".storage/core.entity_registry", json.dumps({"data": {"entities": [
            {"entity_id": entity_id, "platform": platform, "config_entry_id": None}
            for entity_id, platform in entities
        ]}}))

    def audit(self, config: str | None = None) -> tuple[int, set, set, dict, str]:
        report, verdict = self.base / "report.md", self.base / "verdict.json"
        args = ["--ha-root", str(self.root), "--report", str(report), "--verdict-json", str(verdict)]
        if config is not None:
            path = self.base / "audit_config.yaml"
            path.write_text(config)
            args += ["--config", str(path)]
        code = audit_engine.main(args)
        if code not in (0, 30, 40):
            return code, set(), set(), {}, ""
        text = report.read_text()
        head, _, tail = text.partition("## Architectural Observations")
        anomalies = {tuple(line[6:].replace("`", "").strip("[").split("] ", 1))
                     for line in head.splitlines() if line.startswith("#### ")}
        observations = set()
        for line in tail.splitlines():
            if line.startswith("### "):
                kind = line.split("`")[1]
            elif line.startswith("#### "):
                observations.add((kind, line.split("`")[1]))
        return code, anomalies, observations, json.loads(verdict.read_text()), text


@pytest.fixture
def ha(tmp_path):
    return Instance(tmp_path)


# --- any layout ------------------------------------------------------------

LAYOUTS = {
    "default": {
        "configuration.yaml": "automation: !include automations.yaml\ninput_boolean: !include helpers.yaml\n",
        "automations.yaml": "- id: '1'\n  alias: A\n  conditions: \"{{ is_state('light.gone', 'on') }}\"\n",
        "helpers.yaml": "holiday:\n  name: Holiday\n",
    },
    "inline": {
        "configuration.yaml": "automation ui:\n  - id: '1'\n    entity_id: light.gone\ninput_boolean:\n  holiday:\n",
    },
    "package merge": {
        "configuration.yaml": "homeassistant:\n  packages: !include_dir_merge_named packages/\n",
        "packages/a.yaml": "home:\n  automation:\n    - id: '1'\n      entity_id: light.gone\n  input_boolean:\n    holiday:\n",
    },
    "package named": {
        "configuration.yaml": "homeassistant:\n  packages: !include_dir_named packages\n",
        "packages/deep/home.yaml": "automation: !include ../../auto/x.yaml\ninput_boolean:\n  holiday:\n",
        "auto/x.yaml": "- id: '1'\n  entity_id: light.gone\n",
    },
    "numbered directories": {
        "configuration.yaml": "automation: !include_dir_merge_list 11_automations/\ninput_boolean: !include_dir_merge_named 05_input_booleans/\n",
        "11_automations/x.yaml": "- id: '1'\n  entity_id: light.gone\n",
        "05_input_booleans/x.yaml": "holiday:\n  name: Holiday\n",
    },
    "dir named": {
        "configuration.yaml": "automation: !include_dir_list autos\ninput_boolean: !include_dir_named booleans\n",
        "autos/x.yaml": "id: '1'\nentity_id: light.gone\n",
        "booleans/holiday.yaml": "name: Holiday\n",
    },
}


@pytest.mark.parametrize("layout", LAYOUTS)
def test_same_findings_whatever_the_layout(ha, layout):
    for name, text in LAYOUTS[layout].items():
        ha.write(name, text)
    ha.registry()
    code, anomalies, _, verdict, _ = ha.audit()
    assert code == 30 and verdict["verdict"] == "critical"
    assert anomalies == {
        ("broken_reference", "light.gone"),
        ("declared_not_in_registry", "input_boolean.holiday"),
    }
    assert verdict["analysis_complete"] is True


def test_numbered_names_carry_no_meaning_by_themselves(ha):
    """A file is analysed for what loads it, not for where it is stored."""
    ha.write("configuration.yaml", "counter: !include_dir_merge_named 05_input_booleans/\n")
    ha.write("05_input_booleans/x.yaml", "visits:\n")
    ha.registry(("counter.visits", "counter"))
    assert ha.audit()[:2] == (0, set())


# --- false positives -------------------------------------------------------

def test_valid_references_are_not_broken(ha):
    ha.write("configuration.yaml", """
template:
  - sensor:
      - name: "Température salon"
        state: "{{ states('sun.sun') }}"
      - name: Ignored
        default_entity_id: sensor.explicit
        state: "1"
mqtt:
  - sensor:
      name: Tank level
command_line:
  - switch:
      name: Relay
modbus:
  - sensors:
      - name: Meter
sensor:
  - platform: rest
    name: Rest value
utility_meter:
  energy:
    source: sensor.explicit
    tariffs: [peak, off peak]
automation:
  - alias: Without id
script:
  start:
    sequence: []
group:
  all:
    entities:
      - sun.sun
      - zone.home
      - sensor.temperature_salon
      - sensor.explicit
      - sensor.tank_level
      - switch.relay
      - sensor.meter
      - sensor.rest_value
      - select.energy
      - sensor.energy_off_peak
      - automation.without_id
      - script.start
""")
    code, anomalies, observations, _, _ = ha.audit()
    assert (code, anomalies) == (0, set())
    assert ("unregistered_entity_reference", "sensor.tank_level") in observations
    assert not [o for o in observations if o[1] in ("sun.sun", "zone.home")]


def test_entity_with_unique_id_must_be_in_the_registry(ha):
    ha.write("configuration.yaml", """
template:
  - sensor: [{name: Renamed, unique_id: a, state: "1"}]
group:
  g: {entities: [sensor.renamed]}
""")
    assert ("broken_reference", "sensor.renamed") in ha.audit()[1]


def test_ui_helpers_are_expected_when_yaml_declares_none(ha):
    ha.write("configuration.yaml", "timer:\n  t:\n")
    ha.registry(("input_boolean.ui", "input_boolean"), ("timer.t", "timer"), ("timer.ui", "timer"))
    _, anomalies, observations, _, _ = ha.audit()
    assert anomalies == {("registry_not_declared", "timer.ui")}
    assert ("ui_managed_helper", "input_boolean.ui") in observations
    assert ha.audit("ui_managed_domains: [timer]")[0] == 0


def test_comments_and_prose_are_not_references(ha):
    ha.write("configuration.yaml", """
automation:
  - id: '1'
    # entity_id: light.a and states('light.b')
    # - !include missing.yaml
    description: "used to call is_state('light.c', 'on')"
    condition: "{# states('light.d') #}{{ true }}"
""")
    assert ha.audit()[:2] == (0, set())


# --- false negatives -------------------------------------------------------

@pytest.mark.parametrize("snippet", [
    "x: \"{{ states('light.gone') }}\"",
    "x: \"{{ states.light.gone.state }}\"",
    "x: \"{{ 'light.gone' | states }}\"",
    "x: >-\n      {{ is_state(\n        'light.gone', 'on') }}",
    "x: !env_var FOO\n    entity_id: light.gone",
    "x: !brand_new_tag {a: 1}\n    entity_id: [light.gone]",
    "target:\n      entity_id: \"light.gone, light.gone\"",
])
def test_reference_forms(ha, snippet):
    ha.write("configuration.yaml", f"automation:\n  - id: '1'\n    {snippet}\n")
    assert ha.audit()[1] == {("broken_reference", "light.gone")}


def test_scene_mapping_is_followed(ha):
    ha.write("configuration.yaml", "scene:\n  - name: S\n    entities:\n      light.gone: on\n      sun.sun: {}\n")
    assert ha.audit()[1] == {("broken_reference", "light.gone")}


def test_computed_names_are_dynamic(ha):
    ha.write("configuration.yaml", "automation:\n  - x: \"{{ states('sensor.room' ~ n) }}\"\n")
    code, anomalies, _, _, text = ha.audit()
    assert anomalies == set() and "| `references_dynamic` | 1 |" in text


def test_overridden_key_is_reported(ha):
    ha.write("configuration.yaml", "input_boolean:\n  a:\n    name: One\n  a:\n    name: Two\n")
    ha.registry(("input_boolean.a", "input_boolean"))
    assert ("duplicate_yaml_key", "a") in ha.audit()[2]


def test_removed_template_syntax_is_reported(ha):
    ha.write("configuration.yaml", """
sensor:
  - platform: template
    sensors:
      old: {value_template: "1"}
group:
  g: {entities: [sensor.old]}
""")
    code, anomalies, observations, _, _ = ha.audit()
    assert code == 0
    assert ("removed_template_syntax", "sensor: platform: template") in observations


# --- explicit failures (I-9) -----------------------------------------------

def test_unreadable_file_is_an_anomaly_and_never_quoted(ha):
    ha.write("configuration.yaml", "automation: !include_dir_merge_list autos\n")
    ha.write("autos/bad.yaml", "- id: 'x\n  api_key: s3cr3t-value\n")
    ha.write("autos/latin.yaml", "")
    (ha.root / "autos/latin.yaml").write_bytes("- alias: été\n".encode("latin-1"))
    code, anomalies, _, verdict, text = ha.audit()
    assert code == 30
    assert anomalies == {("unreadable_yaml", "autos/bad.yaml"), ("unreadable_yaml", "autos/latin.yaml")}
    assert verdict["analysis_complete"] is False
    assert "s3cr3t" not in text and "line " in text


def test_missing_include_is_never_silent(ha):
    ha.write("configuration.yaml", "automation: !include automations.yaml\nlogger: !include logger.yaml\n")
    code, anomalies, _, verdict, text = ha.audit()
    # Nothing was found, but not everything was read: this proves nothing.
    assert (code, anomalies) == (40, set())
    assert verdict["verdict"] == "unknown"
    assert verdict["analysis_complete"] is False and verdict["coverage_problems"] == 1
    assert (verdict["execution"], verdict["coverage"], verdict["integrity"]) == (
        "succeeded", "partial", "undetermined")
    assert "integrity is high" not in text and "logger.yaml" in text
    assert verdict["other_unresolved_includes"] == ["logger.yaml"]


def test_a_file_that_no_check_uses_must_still_be_readable(ha):
    ha.write("configuration.yaml", "homeassistant:\n  customize: !include_dir_merge_named custom\n"
             "lovelace:\n  dashboards: !include dashboards.yaml\ninput_boolean:\n  holiday:\n")
    ha.registry(("input_boolean.holiday", "input_boolean"))
    ha.write("custom/good.yaml", "light.a:\n  icon: x\n")
    code, _, _, verdict, text = ha.audit()
    assert code == 0 and verdict["other_unresolved_includes"] == ["dashboards.yaml"]
    assert "dashboards.yaml" in text and verdict["analysed_files"] == 2
    ha.write("custom/bad.yaml", "light.b: [\n")
    code, anomalies, _, verdict, _ = ha.audit()
    assert code == 30 and anomalies == {("unreadable_yaml", "custom/bad.yaml")}
    assert verdict["coverage"] == "partial"


@pytest.mark.parametrize("text", ["", "homeassistant:\n  name: x\n", "automation: !include a.yaml\n"])
def test_nothing_to_analyse_proves_nothing(ha, text):
    ha.write("configuration.yaml", text)
    ha.write("a.yaml", "[]\n")
    code, _, _, verdict, _ = ha.audit()
    assert (code, verdict["verdict"], verdict["integrity"]) == (40, "unknown", "undetermined")


@pytest.mark.parametrize("text", [
    "homeassistant: !include gone.yaml\n",
    "climate: !include gone.yaml\n",
    "logger: !include gone.yaml\nlight: !include gone.yaml\n",
    "light: !include gone.yaml\nlogger: !include gone.yaml\n",
])
def test_a_missing_include_that_matters_is_never_ok(ha, text):
    ha.write("configuration.yaml", text + "input_boolean:\n  holiday:\n")
    ha.registry(("input_boolean.holiday", "input_boolean"))
    code, _, _, verdict, _ = ha.audit()
    assert code == 40 and verdict["coverage_problems"] == 1


def test_a_helper_domain_that_disappears_is_an_anomaly_when_yaml_is_the_reference(ha):
    ha.write("configuration.yaml", "script:\n  a:\n    sequence: []\n")
    ha.registry(("input_boolean.holiday", "input_boolean"))
    assert ha.audit()[0] == 0
    code, anomalies, _, _, _ = ha.audit("helpers_declared_in_yaml: true\n")
    assert code == 30 and ("registry_not_declared", "input_boolean.holiday") in anomalies
    assert ha.audit("helpers_declared_in_yaml: 1\n")[0] == 1


def test_an_unreadable_directory_is_not_an_empty_one(ha, monkeypatch):
    ha.write("configuration.yaml", "automation: !include_dir_merge_list auto\n"
             "input_boolean:\n  holiday:\n")
    ha.registry(("input_boolean.holiday", "input_boolean"))
    ha.write("auto/deep/a.yaml", "[]\n")
    real = os.scandir
    def refuse(path):
        if str(path).endswith("deep"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", refuse)
    code, _, _, verdict, _ = ha.audit()
    assert code == 40 and verdict["coverage"] == "partial"


def test_a_partial_audit_still_reports_what_it_found(ha):
    ha.write("configuration.yaml", "automation: !include a.yaml\nscript: !include gone.yaml\n")
    ha.write("a.yaml", "- id: '1'\n  entity_id: light.gone\n")
    code, _, _, verdict, _ = ha.audit()
    assert code == 30 and verdict["verdict"] == "critical"
    assert (verdict["coverage"], verdict["integrity"]) == ("partial", "anomalies")


def test_a_complete_audit_without_anomaly_is_sound(ha):
    ha.write("configuration.yaml", "input_boolean:\n  holiday:\n")
    ha.registry(("input_boolean.holiday", "input_boolean"))
    code, _, _, verdict, _ = ha.audit()
    assert code == 0 and verdict["verdict"] == "ok"
    assert (verdict["coverage"], verdict["integrity"]) == ("complete", "sound")


def test_empty_analysis_is_not_presented_as_a_success(ha):
    ha.write("configuration.yaml", "default_config:\n")
    assert "integrity is high" not in ha.audit()[4]


def test_nothing_is_read_outside_the_version(ha):
    (ha.base / "outside.yaml").write_text("- entity_id: light.outside\n")
    ha.write("configuration.yaml", "automation: !include ../outside.yaml\nscript: !include_dir_named /etc\n")
    (ha.root / "link.yaml").symlink_to(ha.base / "outside.yaml")
    ha.write("configuration.yaml", (ha.root / "configuration.yaml").read_text() + "scene: !include link.yaml\n")
    _, anomalies, _, verdict, _ = ha.audit()
    assert anomalies == set() and verdict["coverage_problems"] == 3


@pytest.mark.parametrize("name,text", [
    ("configuration.yaml", "a: [\n"),
    ("configuration.yaml", "automation: !include a.yaml\n"),
    (".storage/core.entity_registry", "{"),
    (".storage/core.entity_registry", "[]"),
])
def test_unusable_input_is_an_error(ha, name, text, capsys):
    ha.write("configuration.yaml", "a: 1\n")
    ha.write("a.yaml", "- !include a.yaml\n")
    ha.write(name, text)
    assert ha.audit()[0] == 1
    assert "ERROR" in capsys.readouterr().err


@pytest.mark.parametrize("config", ["a: [", "[]", "system_entities: sun.sun", "ui_managed_domains: [light]"])
def test_invalid_audit_config_is_refused(ha, config):
    ha.write("configuration.yaml", "a: 1\n")
    assert ha.audit(config)[0] == 1


# --- reproducibility -------------------------------------------------------

def test_archive_is_not_modified_and_result_is_stable(ha):
    from ha_state_archive.common.files import index_tree
    for name, text in LAYOUTS["package named"].items():
        ha.write(name, text)
    before = index_tree(ha.root)
    first = ha.audit()[1:3]
    assert ha.audit()[1:3] == first and index_tree(ha.root) == before


@pytest.mark.parametrize("name,expected", [
    ("Durée aération Étage", "duree_aeration_etage"),
    ("Température 20 °C", "temperature_20_degc"),
    ("Cœur", "coeur"),
    ("Straße", "strasse"),
    ("Łódź", "lodz"),
    ("1,000 kWh", "1000_kwh"),
    ("PM2.5 µg", "pm2_5_mg"),
    ("Комната", "komnata"),
    ("!!!", ""),
])
def test_slugify_matches_home_assistant(name, expected):
    assert _ha_slugify(name) == expected
