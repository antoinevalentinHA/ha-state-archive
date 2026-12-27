"""Retention and purge guarantees, exercised through the command line."""

from __future__ import annotations

import errno
import os
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from ha_state_archive.common import files
from ha_state_archive.retention import quarantine_purger, retention_manager

POLICY = {
    "protected_name_prefixes": ["Home Assistant v"],
    "critical_name_patterns": ["contract"],
    "automatic_backup_prefixes": ["Automatic_backup"],
    "automatic_backup_keep_count": 1,
    "retention": {"keep_all_days": 7, "keep_daily_days": 30, "keep_weekly_days": 180},
    "quarantine_dir": "_quarantine",
    "quarantine_only_automatic_backups": True,
    "quarantine_candidate_delete": False,
}


class Archive:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.root = base / "versions"
        self.root.mkdir()
        self.report = base / "report.md"

    def add(self, name: str) -> Path:
        path = self.root / name
        path.mkdir(parents=True)
        (path / "configuration.yaml").write_text(name)
        return path

    def retain(self, *extra: str, **policy) -> int:
        file = self.base / "retention.yaml"
        file.write_text(yaml.safe_dump({**POLICY, **policy}))
        return retention_manager.main([
            "--root", str(self.root), "--policy", str(file), "--report", str(self.report), *extra])

    def purge(self, *extra: str, **policy) -> int:
        file = self.base / "purge.yaml"
        file.write_text(yaml.safe_dump({"quarantine_min_age_days": 30, "allow_purge": True, **policy}))
        return quarantine_purger.main([
            "--quarantine", str(self.root / "_quarantine"), "--policy", str(file),
            "--report", str(self.report), *extra])

    def kept(self) -> set[str]:
        return {p.name for p in self.root.iterdir() if p.name != "_quarantine"}

    def quarantined(self) -> set[str]:
        return {p.name for p in (self.root / "_quarantine").glob("*/*")}


@pytest.fixture
def archive(tmp_path):
    return Archive(tmp_path)


MORNING = "2026-05-14_02-30_Automatic_backup_aaaa"
EVENING = "2026-05-14_22-30_Automatic_backup_bbbb"


# --- retention -------------------------------------------------------------

OLDER = "2026-05-13_04-45_Automatic_backup_cccc"


@pytest.mark.parametrize("damage", ["empty", "missing", "truncated"])
def test_an_unusable_version_never_pushes_a_sound_one_out(archive, damage, capsys):
    archive.add(OLDER)
    broken = archive.add(EVENING)
    extra = []
    if damage == "truncated":
        (broken / "lights.yaml").write_text("complete")
        manifests = archive.base / "manifests"
        files.write_manifest(manifests, EVENING, files.index_tree(broken))
        (broken / "lights.yaml").write_text("cut")
        extra = ["--manifests-dir", str(manifests)]
    else:
        (broken / "configuration.yaml").write_text("")
        if damage == "missing":
            (broken / "configuration.yaml").unlink()
    code = archive.retain("--apply", *extra, automatic_backup_keep_count=1)
    assert code == retention_manager.EXIT_SET_ASIDE
    assert archive.kept() == {OLDER, EVENING}
    assert "unusable_version_kept" in archive.report.read_text()
    assert EVENING in capsys.readouterr().err


def test_a_filesystem_date_never_moves_anything(archive):
    undated = [archive.add("Automatic_backup_undated"), archive.add("holiday")]
    for path in undated:
        os.utime(path, (0, 0))
    archive.add(MORNING)
    archive.add(EVENING)
    code = archive.retain("--apply", automatic_backup_keep_count=1,
                          quarantine_candidate_delete=True)
    assert code == retention_manager.EXIT_SET_ASIDE
    assert archive.quarantined() == {MORNING}


def test_the_most_recent_sound_version_always_stays(archive):
    archive.add(OLDER)
    (archive.add(EVENING) / "configuration.yaml").unlink()
    archive.retain("--apply", automatic_backup_keep_count=0)
    assert archive.kept() == {OLDER, EVENING}


def test_the_newest_backup_of_the_day_is_kept(archive):
    archive.add(MORNING)
    archive.add(EVENING)
    assert archive.retain("--apply") == 0
    assert archive.kept() == {EVENING}
    assert archive.quarantined() == {MORNING}


@pytest.mark.parametrize("name", [
    "2026-01-01_10-00_Release_ab12",
    "2026-01-01_10-00_Release",
    "2026-01-01_10-00_Home_Assistant_v14_ab12",
    "2026-01-01_10-00_Home_Assistant_v14",
])
def test_protection_does_not_depend_on_the_number_of_words(archive, name, capsys):
    archive.add(name)
    assert archive.retain("--apply", quarantine_candidate_delete=True,
                          protected_name_prefixes=["Release", "Home Assistant v"]) == 0
    assert archive.kept() == {name}
    assert "WARNING" not in capsys.readouterr().err


def test_dry_run_moves_nothing(archive):
    archive.add(MORNING)
    archive.add(EVENING)
    assert archive.retain() == 0
    assert archive.kept() == {MORNING, EVENING}
    assert "planned" in archive.report.read_text()


def test_quarantine_never_merges_nor_overwrites(archive):
    for _ in range(2):
        archive.add(MORNING)
        if not (archive.root / EVENING).exists():
            archive.add(EVENING)
        assert archive.retain("--apply") == 0
    assert archive.quarantined() == {MORNING, MORNING + "__2"}


def test_failed_move_is_reported_in_the_exit_code(archive, monkeypatch):
    archive.add(MORNING)
    archive.add(EVENING)
    def refuse(*_):
        raise PermissionError(errno.EACCES, "denied")
    monkeypatch.setattr(files.os, "rename", refuse)
    assert archive.retain("--apply") == retention_manager.EXIT_MOVE_ERROR
    assert archive.kept() == {MORNING, EVENING}
    assert "denied" in archive.report.read_text()


def test_quarantine_on_another_filesystem_is_a_verified_copy(archive, monkeypatch):
    archive.add(MORNING)
    archive.add(EVENING)
    real = os.rename
    def rename(source, target):
        if Path(source).name == MORNING and Path(target).parent != archive.root:
            raise OSError(errno.EXDEV, "cross-device")
        real(source, target)
    monkeypatch.setattr(files.os, "rename", rename)
    # An incomplete copy must never replace the original.
    copytree = shutil.copytree
    def truncated(source, target, **kwargs):
        copytree(source, target, **kwargs)
        (Path(target) / "configuration.yaml").write_text("")
    monkeypatch.setattr(files.shutil, "copytree", truncated)
    assert archive.retain("--apply") == retention_manager.EXIT_MOVE_ERROR
    assert archive.kept() == {MORNING, EVENING}
    monkeypatch.setattr(files.shutil, "copytree", copytree)
    assert archive.retain("--apply") == 0
    assert archive.kept() == {EVENING}
    copy = next((archive.root / "_quarantine").glob(f"*/{MORNING}/configuration.yaml"))
    assert copy.read_text() == MORNING


def test_system_folders_are_not_artifacts(archive):
    for name in ("@eaDir", "#recycle", ".git", "lost+found"):
        (archive.root / name).mkdir()
    assert archive.retain("--apply", quarantine_candidate_delete=True) == 0
    assert "eaDir" not in archive.report.read_text() and len(archive.kept()) == 4


@pytest.mark.parametrize("policy", [
    {"automatic_backup_keep_count": "10"},
    {"automatic_backup_keep_count": True},
    {"automatic_backup_prefixes": "Automatic"},
    {"automatic_backup_prefixes": [""]},
    {"protected_name_prefixes": None},
    {"retention": {"keep_all_days": -1, "keep_daily_days": 1, "keep_weekly_days": 1}},
    {"retention": {"keep_all_days": 1}},
    {"quarantine_candidate_delete": "yes"},
    {"quarantine_dir": "."},
    {"quarantine_dir": ".."},
])
def test_unsafe_policy_is_refused_before_any_move(archive, policy):
    archive.add(MORNING)
    archive.add(EVENING)
    assert archive.retain("--apply", **policy) == retention_manager.EXIT_INVALID
    assert archive.kept() == {MORNING, EVENING}


def test_empty_policy_and_missing_root_are_errors(archive):
    (archive.base / "empty.yaml").write_text("")
    common = ["--report", str(archive.report)]
    assert retention_manager.main(
        ["--root", str(archive.root), "--policy", str(archive.base / "empty.yaml"), *common]) == 1
    shutil.rmtree(archive.root)
    assert archive.retain() == 1


def test_no_move_without_a_writable_report(archive):
    archive.add(MORNING)
    archive.add(EVENING)
    archive.report.mkdir()
    assert archive.retain("--apply") == 1
    assert archive.kept() == {MORNING, EVENING}


# --- purge -----------------------------------------------------------------

def day(age: int) -> str:
    return (date.today() - timedelta(days=age)).isoformat()


def expired(archive) -> Path:
    return archive.add(f"_quarantine/{day(40)}/{MORNING}").parent


def test_purge_needs_both_confirmations(archive):
    folder = expired(archive)
    assert archive.purge() == 0 and folder.exists()
    assert archive.purge("--apply", allow_purge=False) == 1 and folder.exists()
    assert archive.purge("--apply") == 0 and not folder.exists()
    assert "Completed deletions**: 1" in archive.report.read_text()


@pytest.mark.parametrize("value", [False, True, "30", None, -1])
def test_minimum_age_must_be_a_real_number(archive, value):
    folder = expired(archive)
    assert archive.purge("--apply", quarantine_min_age_days=value) == 1
    assert folder.exists()


def test_no_destruction_without_a_trace(archive):
    folder = expired(archive)
    archive.report.mkdir()
    assert archive.purge("--apply") == 1
    assert folder.exists()


def test_trace_must_survive_the_purge(archive):
    folder = expired(archive)
    archive.report = folder / "report.md"
    assert archive.purge("--apply") == 1
    assert folder.exists()


def test_symbolic_link_does_not_redirect_the_purge(archive):
    recent = archive.add(f"_quarantine/{day(1)}/{MORNING}")
    (archive.root / "_quarantine" / day(90)).symlink_to(recent.parent)
    assert archive.purge("--apply") == 0
    assert recent.exists()


def test_failed_deletion_is_reported_in_the_exit_code(archive, monkeypatch):
    expired(archive)
    def refuse(*_):
        raise PermissionError("denied")
    monkeypatch.setattr(quarantine_purger.shutil, "rmtree", refuse)
    assert archive.purge("--apply") == quarantine_purger.EXIT_PURGE_ERROR


def test_malformed_purge_policy_deletes_nothing(archive):
    folder = expired(archive)
    policy = archive.base / "bad.yaml"
    for text in ("- a\n", "a: [", ""):
        policy.write_text(text)
        assert quarantine_purger.main([
            "--quarantine", str(folder.parent), "--policy", str(policy),
            "--report", str(archive.report), "--apply"]) == 1
    assert folder.exists()


def test_protection_rules_are_read_like_the_names(archive):
    names = {"2020-01-01_10-00_Before_update_ab12", "2020-01-02_10-00_Home_Assistant_v3_ab12"}
    for name in {*names, "2020-01-03_10-00_Other_ab12", EVENING}:
        archive.add(name)
    assert archive.retain(
        "--apply", quarantine_candidate_delete=True,
        critical_name_patterns=["Before update"], protected_name_prefixes=["Home_Assistant_v"]) == 0
    assert archive.kept() == {*names, EVENING}


def test_a_rule_that_matches_nothing_is_announced(archive, capsys):
    archive.add(EVENING)
    archive.retain(critical_name_patterns=["contrcat"])
    assert "rule matches no version: critical_name_patterns: 'contrcat'" in capsys.readouterr().err


def test_the_last_known_state_is_never_quarantined(archive):
    archive.add("2020-01-01_10-00_Other_ab12")
    last = archive.add("2020-02-01_10-00_Automatic_backup_ab12").name
    assert archive.retain(
        "--apply", quarantine_candidate_delete=True, automatic_backup_keep_count=0) == 0
    assert archive.kept() == {last}


def test_an_external_quarantine_leaves_the_internal_one_alone(archive):
    inner = archive.root / "_quarantine" / "2020-01-01"
    inner.mkdir(parents=True)
    archive.add(EVENING)
    assert archive.retain("--apply", quarantine_dir="../quarantine", quarantine_candidate_delete=True) == 0
    assert inner.exists()


def test_interrupted_cross_filesystem_move_leaves_no_truncated_version(archive, monkeypatch):
    archive.add(MORNING)
    archive.add(EVENING)
    real = os.rename
    def rename(source, target):
        if Path(source).name == MORNING and Path(target).parent != archive.root:
            raise OSError(errno.EXDEV, "cross-device")
        real(source, target)
    class Crash(BaseException):
        pass
    def crash(path, *_, **__):
        (Path(path) / "configuration.yaml").unlink()
        raise Crash
    with monkeypatch.context() as patch:
        patch.setattr(files.os, "rename", rename)
        patch.setattr(files.shutil, "rmtree", crash)
        with pytest.raises(Crash):
            archive.retain("--apply")
    assert [p.name for p in files.list_versions(archive.root)] == [EVENING]
    assert next((archive.root / "_quarantine").glob(f"*/{MORNING}/configuration.yaml")).read_text() == MORNING
