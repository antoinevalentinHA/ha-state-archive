"""End-to-end runs of the shell scripts, with a recording MQTT publisher."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import backup_factory as factory

REPO = Path(__file__).parent.parent
VERSION = "2026-12-01_04-45_Demo_abcd1234"

# Stands in for the broker: the real publisher runs, its connection does not.
FAKE_PYTHON = """#!/bin/sh
case "$*" in
  *publish_audit_mqtt*) env > "$RECORD.env"; exec {python} -c '
import os, sys
import ha_state_archive.mqtt.publish_audit_mqtt as p
class Client:
    def loop_stop(self): pass
    def disconnect(self): pass
p.mqtt_connect = lambda config: Client()
def publish(client, topic, payload, qos):
    open(os.environ["RECORD"], "w").write(topic + " " + payload); return True
p.mqtt_publish_sync = publish
sys.exit(p.main(sys.argv[3:]))' "$@" ;;
  *) exec {python} "$@" ;;
esac
"""


class Nas:
    def __init__(self, root: Path) -> None:
        self.base = root / "base with space"
        self.backups = root / "backups"
        self.base.mkdir()
        self.backups.mkdir()
        (self.base / "src").symlink_to(REPO / "src")
        (self.base / "scripts").symlink_to(REPO / "scripts")
        python = root / "python"
        python.write_text(FAKE_PYTHON.replace("{python}", sys.executable))
        python.chmod(0o755)
        self.record = root / "record"
        self.env = {
            "PATH": os.environ["PATH"],
            "HSA_BASE_DIR": str(self.base),
            "HSA_BACKUP_DIR": str(self.backups),
            "HSA_PROFILE": "standard",
            "HSA_STABILIZATION_DELAY": "0",
            "HSA_PYTHON": str(python),
            "HSA_MQTT_TOPIC": "custom/topic",
            "MQTT_HOST": "h", "MQTT_PORT": "1", "MQTT_USERNAME": "u", "MQTT_PASSWORD": "p",
            "HASSIO_PASSWORD": "backup-key",
            "RECORD": str(self.record),
        }

    def run(self, script: str = "run_pipeline.sh", **env: str) -> int:
        self.result = subprocess.run(
            [str(REPO / "scripts" / script)], env={**self.env, **env},
            capture_output=True, text=True)
        return self.result.returncode

    def published(self) -> tuple[str, dict]:
        topic, _, payload = self.record.read_text().partition(" ")
        return topic, json.loads(payload)


@pytest.fixture
def nas(tmp_path):
    return Nas(tmp_path)


def test_backup_to_verdict(nas):
    factory.make_backup(nas.backups / "b.tar")
    assert nas.run() == 30  # the demo declares a helper unknown to the registry
    topic, payload = nas.published()
    assert topic == "custom/topic"
    assert payload["audited_version"] == VERSION
    assert payload["anomaly_categories"] == ["declared_not_in_registry"]
    assert Path(payload["report_path"]).is_file()
    assert (nas.base / "state/manifests" / f"{VERSION}.json").is_file()


def test_a_partial_audit_never_announces_ok(nas):
    factory.make_backup(nas.backups / "b.tar", {
        "configuration.yaml": "automation: !include gone.yaml\n",
        ".storage/core.entity_registry": factory.STANDARD_LAYOUT[".storage/core.entity_registry"]})
    assert nas.run() == 40
    payload = nas.published()[1]
    assert payload["verdict"] == "unknown" and payload["integrity"] == "undetermined"


def test_backup_key_is_not_given_to_later_steps(nas):
    factory.make_backup(nas.backups / "b.tar")
    nas.run()
    assert "backup-key" not in Path(f"{nas.record}.env").read_text()


def test_extraction_failure_replaces_the_retained_verdict(nas):
    factory.make_backup(nas.backups / "a.tar", date="2026-11-01T00:00:00")
    nas.run()
    (nas.backups / "b_2026-12-24_10.00_.tar").write_bytes(b"\0" * 2048)
    assert nas.run() == 3
    _, payload = nas.published()
    assert (payload["verdict"], payload["error_reason"]) == ("error", "extraction_failed")


def test_nas_metadata_is_never_audited(nas):
    factory.make_backup(nas.backups / "b.tar")
    (nas.base / "versions" / "@eaDir").mkdir(parents=True)
    (nas.base / "versions" / "zzz").mkdir()
    nas.run()
    assert nas.published()[1]["audited_version"] == VERSION


def test_mqtt_is_optional(nas):
    factory.make_backup(nas.backups / "b.tar")
    assert nas.run(MQTT_HOST="", HSA_LOG_STDOUT="1") == 30
    assert not nas.record.exists()
    assert "nothing published" in nas.result.stdout


def test_watcher_reacts_to_backups_once(nas):
    factory.make_backup(nas.backups / "b.tar")
    script = {"HSA_PIPELINE_SCRIPT": str(REPO / "scripts/run_pipeline.sh")}
    assert nas.run("watch_new_backup.sh", **script) == 0
    assert (nas.base / "versions" / VERSION).is_dir()
    nas.record.unlink()
    assert nas.run("watch_new_backup.sh", **script) == 0
    assert "Nothing new" in nas.result.stdout and not nas.record.exists()


def test_watcher_retries_after_a_failure(nas):
    (nas.backups / "b.tar").write_bytes(b"\0" * 2048)
    script = {"HSA_PIPELINE_SCRIPT": str(REPO / "scripts/run_pipeline.sh")}
    assert nas.run("watch_new_backup.sh", **script) == 1
    factory.make_backup(nas.backups / "b.tar")
    assert nas.run("watch_new_backup.sh", **script) == 0


def test_every_text_file_is_utf8():
    names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=REPO,
                           capture_output=True, text=True)
    if names.returncode:
        pytest.skip("not a git checkout")
    for name in names.stdout.splitlines():
        if (REPO / name).is_file():
            (REPO / name).read_text(encoding="utf-8")


def test_an_old_damaged_backup_does_not_stop_the_audits(nas):
    (nas.backups / "a_2020-01-01_10.00_x.tar").write_bytes(b"\0" * 2048)
    factory.make_backup(nas.backups / "b.tar")
    assert nas.run(HSA_LIMIT="5") == 30
    _, payload = nas.published()
    assert payload["verdict"] != "error"


# --- never an older verdict in place of the latest one ------------------------

def older_then_newer(nas) -> str:
    factory.make_backup(nas.backups / "a.tar", date="2026-11-01T00:00:00", slug="old")
    assert nas.run() == 30
    factory.make_backup(nas.backups / "b.tar")
    assert nas.run() == 30
    return VERSION


def refused(nas) -> None:
    nas.record.unlink()
    assert nas.run() not in (0, 30, 40)
    assert nas.published()[1]["error_reason"] == "no_version_available"


def test_a_lost_latest_version_is_not_replaced_by_the_previous_one(nas):
    shutil.rmtree(nas.base / "versions" / older_then_newer(nas))
    refused(nas)


def test_an_unmounted_backup_directory_is_not_a_success(nas):
    older_then_newer(nas)
    for backup in nas.backups.iterdir():
        backup.unlink()
    refused(nas)


def test_the_latest_of_the_same_minute_is_audited(nas):
    factory.make_backup(nas.backups / "a.tar", date="2026-12-01T04:45:10+01:00", name="Zzz")
    factory.make_backup(nas.backups / "b.tar", date="2026-12-01T04:45:50+01:00", name="Aaa", slug="x")
    nas.run(HSA_LIMIT="5")
    assert "Aaa" in nas.published()[1]["audited_version"]


def test_a_date_in_the_future_does_not_hide_later_backups(nas):
    factory.make_backup(nas.backups / "a.tar", date="2099-01-01T00:00:00", slug="wrong")
    nas.run()
    factory.make_backup(nas.backups / "b.tar", date="2025-12-01T04:45:00+01:00")
    nas.run()
    assert nas.published()[1]["audited_version"].startswith("2025-12-01")


def test_two_pipelines_do_not_overlap(nas):
    factory.make_backup(nas.backups / "b.tar")
    nas.run()
    nas.record.unlink()
    with (nas.base / "state" / "processed_backups.json.pipeline.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert nas.run() == 75
    assert not nas.record.exists()


def test_a_file_left_out_of_the_archive_is_not_ignored(nas):
    factory.make_backup(nas.backups / "b.tar", {
        "configuration.yaml": "automation: !include_dir_merge_list automations\n"
                              "scene:\n  - name: a\n    entities:\n      sun.sun: on\n",
        "automations/secrets_rotation.yaml": "- triggers: []\n",
        "automations/a.yaml": "- triggers: []\n",
        ".storage/core.entity_registry": factory.STANDARD_LAYOUT[".storage/core.entity_registry"]})
    assert nas.run() == 40
    assert nas.published()[1]["coverage"] == "partial"
