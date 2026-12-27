from __future__ import annotations

import errno
import fcntl
import json
import os
import shutil
from pathlib import Path

import pytest

from ha_state_archive.ingestion import extract
from ha_state_archive.ingestion.scope import PROFILES, ScopeError, load_scope

import backup_factory as factory

VERSION = "2026-12-01_04-45_Demo_abcd1234"


class Site:
    """One NAS-like working area and a shortcut to the CLI."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.backups = root / "backups"
        self.versions = root / "versions"
        self.state = root / "state" / "state.json"
        self.backups.mkdir()

    def run(self, *extra: str) -> int:
        return extract.main([
            "--backup-dir", str(self.backups),
            "--versions-dir", str(self.versions),
            "--temp-dir", str(self.root / "temp"),
            "--state", str(self.state),
            *extra,
        ])

    def entry(self, name: str = "b.tar") -> dict:
        return json.loads(self.state.read_text())[name]

    def names(self) -> list[str]:
        return sorted(p.name for p in self.versions.iterdir() if not p.name.startswith("_"))


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name in ("HASSIO_PASSWORD", "HASSIO_PASSWORD_FILE", "HSA_HASSIO_TAR"):
        monkeypatch.delenv(name, raising=False)
    return Site(tmp_path)


@pytest.fixture
def decryptor(site):
    path = site.root / "hassio-tar"
    path.write_text(factory.STUB_DECRYPTOR)
    path.chmod(0o755)
    return path


def xor(data: bytes) -> bytes:
    return bytes(b ^ 0x5A for b in data)


# --- scope -----------------------------------------------------------------

def test_standard_profile_archives_any_layout_without_secrets(site):
    factory.make_backup(site.backups / "b.tar")
    assert site.run("--profile", "standard") == 0

    version = site.versions / VERSION
    found = {p.relative_to(version).as_posix() for p in version.rglob("*") if p.is_file()}
    assert found == {
        "configuration.yaml", "automations.yaml", "packages/heating.yaml",
        ".storage/core.entity_registry", ".HA_VERSION",
    }


def test_default_profile_keeps_historical_scope_and_reports_omissions(site, capsys):
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    assert not (site.versions / VERSION / "automations.yaml").exists()
    assert site.entry()["out_of_scope_count"] == 2
    assert "NOT archived" in capsys.readouterr().out


def test_no_scope_can_archive_credentials(tmp_path):
    scope_file = tmp_path / "scope.yaml"
    scope_file.write_text("include: ['**']\n")
    for scope in (load_scope(scope_file), *PROFILES.values()):
        for path in ("secrets.yaml", "esphome/secrets.yaml", ".storage/auth",
                     ".storage/core.config_entries", ".cloud/x", "home-assistant_v2.db"):
            assert not scope.selects(path), (scope.name, path)
        assert scope.selects(".storage/core.entity_registry")


@pytest.mark.parametrize("text", ["", "[]", "include: x", "include: []", "includes: ['*']"])
def test_invalid_scope_file_is_rejected(tmp_path, text):
    path = tmp_path / "scope.yaml"
    path.write_text(text)
    with pytest.raises(ScopeError):
        load_scope(path)


def test_empty_include_directory_is_kept(site):
    """`!include_dir_*` on an empty directory is valid, on a missing one is not."""
    import io, tarfile
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        factory._add(tar, "data/configuration.yaml", b"a: 1\n")
        folder = tarfile.TarInfo("data/automations")
        folder.type = tarfile.DIRTYPE
        folder.mode = 0o755
        tar.addfile(folder)
    factory.make_backup(site.backups / "b.tar", payload=buffer.getvalue())
    assert site.run("--profile", "standard") == 0
    assert (site.versions / VERSION / "automations").is_dir()


# --- reading backups -------------------------------------------------------

@pytest.mark.parametrize("prefix", ["", "./"])
@pytest.mark.parametrize("compressed", [True, False])
def test_every_known_inner_archive_name_is_read(site, prefix, compressed):
    factory.make_backup(site.backups / "b.tar", prefix=prefix, compressed=compressed)
    assert site.run() == 0
    assert site.names() == [VERSION]


@pytest.mark.parametrize("version", [2, 3])
def test_native_decryption_of_securetar(site, monkeypatch, version, capsys):
    pytest.importorskip("securetar")
    source = site.root / "config"
    for name, text in factory.STANDARD_LAYOUT.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(text)
    factory.make_encrypted_backup(site.backups / "b.tar", source, version=version)

    monkeypatch.setenv("HASSIO_PASSWORD", "wrong")
    assert site.run("--profile", "standard") == extract.EXIT_BACKUP_FAILED
    assert not any(site.versions.iterdir())

    password_file = site.root / "password"
    password_file.write_text(factory.PASSWORD + "\n")
    monkeypatch.delenv("HASSIO_PASSWORD")
    monkeypatch.setenv("HASSIO_PASSWORD_FILE", str(password_file))
    assert site.run("--profile", "standard") == 0
    assert (site.versions / VERSION / "packages/heating.yaml").read_text() == \
        factory.STANDARD_LAYOUT["packages/heating.yaml"]
    assert factory.PASSWORD not in "".join(capsys.readouterr())


def test_external_decryptor_and_wrong_password(site, decryptor, monkeypatch):
    factory.make_backup(site.backups / "b.tar", transform=xor)
    monkeypatch.setenv("HASSIO_PASSWORD", "wrong")
    assert site.run("--hassio-tar", str(decryptor)) == extract.EXIT_BACKUP_FAILED
    assert "invalid password" in site.entry()["error"]
    monkeypatch.setenv("HASSIO_PASSWORD", factory.PASSWORD)
    assert site.run("--hassio-tar", str(decryptor)) == 0


def test_decryptor_failure_after_valid_output_is_a_failure(site, monkeypatch):
    """A complete looking stream does not excuse a non-zero exit code."""
    broken = site.root / "hassio-tar"
    broken.write_text(factory.STUB_DECRYPTOR + "sys.stdout.flush(); sys.exit(4)\n")
    broken.chmod(0o755)
    factory.make_backup(site.backups / "b.tar", transform=xor)
    monkeypatch.setenv("HASSIO_PASSWORD", factory.PASSWORD)
    assert site.run("--hassio-tar", str(broken)) == extract.EXIT_BACKUP_FAILED
    assert site.names() == []


def test_backup_filename_never_reaches_a_shell(site, decryptor, monkeypatch):
    canary = site.root / "canary"
    monkeypatch.chdir(site.root)
    factory.make_backup(site.backups / "x$(touch canary)';touch canary;'.tar", transform=xor)
    monkeypatch.setenv("HASSIO_PASSWORD", factory.PASSWORD)
    site.run("--hassio-tar", str(decryptor))
    assert not canary.exists()


@pytest.mark.parametrize("damage", ["truncated-outer", "truncated-inner", "corrupted", "garbage"])
def test_damaged_backup_commits_nothing(site, damage):
    body = {"configuration.yaml": "a: 1\n", "00_documentation/x.md": os.urandom(40_000).hex()}
    payload = factory.inner_tar(body)
    if damage == "truncated-inner":
        payload = payload[: len(payload) // 2]
    elif damage == "corrupted":
        middle = len(payload) // 2
        payload = payload[:middle] + bytes([payload[middle] ^ 0xFF]) + payload[middle + 1:]
    backup = factory.make_backup(site.backups / "b.tar", payload=payload)
    if damage == "truncated-outer":
        data = backup.read_bytes()
        backup.write_bytes(data[: len(data) // 2])
    elif damage == "garbage":
        backup.write_bytes(b"not a tar" * 1000)
    assert site.run() == extract.EXIT_BACKUP_FAILED
    assert site.names() == []
    assert not list((site.root / "temp").iterdir())


@pytest.mark.parametrize("name", ["data/00_documentation/../../../evil.md", "data//etc/evil"])
def test_unsafe_member_names_never_leave_the_version(site, name):
    import io, tarfile
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        factory._add(tar, "data/configuration.yaml", b"a: 1\n")
        factory._add(tar, name, b"x")
    factory.make_backup(site.backups / "b.tar", payload=buffer.getvalue())
    site.run()
    assert not [p for p in site.root.rglob("evil*")]


def test_missing_root_file_is_refused(site):
    factory.make_backup(site.backups / "b.tar", {"02_groups/a.yaml": "a: 1\n"})
    assert site.run() == extract.EXIT_BACKUP_FAILED


def test_one_damaged_backup_does_not_hide_the_others(site):
    (site.backups / "a.tar").write_bytes(b"\0" * 100)
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == extract.EXIT_BACKUP_FAILED
    assert site.names() == [VERSION]


# --- naming ----------------------------------------------------------------

def test_sidecar_metadata_takes_precedence(site):
    factory.make_backup(site.backups / "b.tar")
    (site.backups / "b_meta.json").write_text(json.dumps(
        {"backup_id": "ffff", "name": "Side car", "date": "2026-01-02T03:04:00"}))
    assert site.run() == 0
    assert site.names() == ["2026-01-02_03-04_Side_car_ffff"]


# --- immutability ----------------------------------------------------------

def test_force_quarantines_and_never_deletes(site):
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    (site.versions / VERSION / "witness").write_text("kept")
    assert site.run("--force") == 0
    kept = list((site.versions / "_quarantine").rglob("witness"))
    assert len(kept) == 1 and not (site.versions / VERSION / "witness").exists()


def test_failed_force_leaves_the_existing_version_untouched(site):
    backup = factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    before = extract.index_tree(site.versions / VERSION)
    backup.write_bytes(backup.read_bytes()[:1700])  # inside the inner archive
    assert site.run("--force") == extract.EXIT_BACKUP_FAILED
    assert extract.index_tree(site.versions / VERSION) == before
    assert site.entry()["status"] in ("ok", "partial")


def test_retention_decision_is_not_undone(site):
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    shutil.move(site.versions / VERSION, site.root / "elsewhere")
    assert site.run() == 0
    assert site.names() == []
    assert site.run("--restore-missing") == 0
    assert site.names() == [VERSION]


def test_interrupted_run_is_adopted_only_when_verified(site):
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    site.state.unlink()  # crash between the commit and the state update
    assert site.run() == 0
    site.state.unlink()
    (site.versions / VERSION / "configuration.yaml").write_text("tampered: 1\n")
    assert site.run() == extract.EXIT_BACKUP_FAILED


def test_cross_filesystem_staging_is_explained(site, monkeypatch, capsys):
    factory.make_backup(site.backups / "b.tar")
    def refuse(self, target):
        raise OSError(errno.EXDEV, "cross-device link")
    real = Path.replace
    monkeypatch.setattr(
        Path, "replace",
        lambda self, target: refuse(self, target) if self.name.startswith(".extract_") else real(self, target))
    assert site.run() == extract.EXIT_BACKUP_FAILED
    assert "same filesystem" in capsys.readouterr().out


# --- operations ------------------------------------------------------------

def test_concurrent_run_is_refused(site):
    factory.make_backup(site.backups / "b.tar")
    site.state.parent.mkdir()
    with site.state.with_name("state.json.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert site.run() == extract.EXIT_BUSY
    assert site.run() == 0


def test_backup_being_written_is_postponed(site, monkeypatch):
    backup = factory.make_backup(site.backups / "b.tar")
    monkeypatch.setattr(extract.time, "sleep", lambda _: os.utime(backup, (1, 1)))
    assert site.run("--stabilization-delay", "5") == 0
    assert not list(site.versions.iterdir())
    monkeypatch.setattr(extract.time, "sleep", lambda _: None)
    assert site.run("--stabilization-delay", "5") == 0
    assert site.names() == [VERSION]


def test_inline_credentials_are_announced_without_their_value(site, capsys):
    files = {"configuration.yaml": "mqtt:\n  password: hunter2hunter2\n"}
    factory.make_backup(site.backups / "b.tar", files)
    assert site.run() == 0
    out = capsys.readouterr().out
    assert "credential-like" in out and "hunter2" not in out


def test_source_backups_are_never_modified(site):
    backup = factory.make_backup(site.backups / "b.tar")
    before = (backup.read_bytes(), backup.stat().st_mtime_ns)
    site.run(); site.run("--force")
    assert (backup.read_bytes(), backup.stat().st_mtime_ns) == before
    assert [p.name for p in site.backups.iterdir()] == ["b.tar"]


# --- replacement of an existing version --------------------------------------

class Crash(BaseException):
    """The process stops here: no handler of the program runs."""


def verify(site) -> int:
    from ha_state_archive.tools import verify as tool
    return tool.main(["--versions-dir", str(site.versions),
                      "--manifests-dir", str(site.state.parent / "manifests")])


@pytest.fixture
def replaced(site):
    """An archived version whose backup now gives another content."""
    backup = factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    site.old = extract.index_tree(site.versions / VERSION)
    factory.make_backup(backup, {**factory.STANDARD_LAYOUT, "configuration.yaml": "new: 1\n"})
    return site


def test_a_passing_failure_does_not_forget_what_was_archived(replaced):
    """`failed` would let another run, or another tool, replace the version."""
    before = replaced.entry()
    assert replaced.run() != 0  # same file name, other content: refused
    assert replaced.entry() == before


def test_a_retired_version_stays_retired_after_a_damaged_backup(site, capsys):
    backup = factory.make_backup(site.backups / "b.tar")
    good = backup.read_bytes()
    assert site.run() == 0
    lot = site.versions / "_quarantine" / "2026-12-02"
    lot.mkdir(parents=True)
    (site.versions / VERSION).rename(lot / VERSION)
    backup.write_bytes(good[:700])
    assert site.run() != 0
    assert site.entry()["retired"] is True
    shutil.rmtree(lot)  # purged
    backup.write_bytes(good)
    capsys.readouterr()
    assert site.run() == 0 and site.names() == []
    assert "version retired" in capsys.readouterr().out


def test_a_lost_version_is_not_mistaken_for_a_retired_one(replaced, capsys):
    assert replaced.run("--force") == 0  # leaves the former copy in quarantine
    shutil.rmtree(replaced.versions / VERSION)
    capsys.readouterr()
    assert replaced.run() == 0
    assert "purged, or lost" in capsys.readouterr().out
    assert "retired" not in replaced.entry()
    assert verify(replaced) == 5  # an empty archive proves nothing
    assert f"ABSENT      {VERSION}" in capsys.readouterr().out


def test_an_unreadable_archived_backup_does_not_stop_the_others(site, monkeypatch):
    old = factory.make_backup(site.backups / "2026-11-01_04-45.tar")
    assert site.run() == 0
    before = site.entry(old.name)
    factory.make_backup(site.backups / "2026-12-02_04-45.tar",
                        slug="ffff0000", date="2026-12-02T04:45:00+01:00")
    real = extract.sha256_file
    def broken(path):
        if path == old:
            raise OSError(errno.EIO, "Input/output error")
        return real(path)
    monkeypatch.setattr(extract, "sha256_file", broken)
    assert site.run() == extract.EXIT_OLDER_BACKUP_FAILED
    assert len(site.names()) == 2 and site.entry(old.name) == before


def test_a_backup_keeps_its_name_without_its_metadata_file(site):
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == 0
    state = json.loads(site.state.read_text())
    renamed = "2026-12-01_04-45_Other_name"
    (site.versions / VERSION).rename(site.versions / renamed)
    state["b.tar"]["version_dir"] = renamed
    site.state.write_text(json.dumps(state))
    assert site.run("--force") == 0
    assert site.names() == [renamed]


def test_nas_metadata_does_not_alter_a_version(replaced):
    (replaced.versions / VERSION / "@eaDir").mkdir()
    (replaced.versions / VERSION / "@eaDir" / "x").write_text("x")
    assert verify(replaced) == 0


def test_quarantined_version_keeps_its_manifest(replaced):
    assert replaced.run("--force") == 0
    moved = next((replaced.versions / "_quarantine").glob(f"*/{VERSION}__replaced"))
    manifest = json.loads(moved.with_name(moved.name + ".manifest.json").read_text())
    assert manifest["files"] == replaced.old == extract.index_tree(moved)
    assert replaced.names() == [VERSION] and verify(replaced) == 0


def test_commit_failure_restores_the_previous_version(replaced, monkeypatch):
    real = Path.replace
    def refuse(self, target):
        if self.name.startswith(".extract_"):
            raise OSError(errno.EXDEV, "cross-device link")
        return real(self, target)
    monkeypatch.setattr(Path, "replace", refuse)
    assert replaced.run("--force") == extract.EXIT_BACKUP_FAILED
    assert replaced.names() == [VERSION]
    assert extract.index_tree(replaced.versions / VERSION) == replaced.old
    assert verify(replaced) == 0


def test_unusable_quarantine_changes_nothing(replaced):
    (replaced.versions / "_quarantine").write_text("not a directory")
    assert replaced.run("--force", "--profile", "standard") == extract.EXIT_BACKUP_FAILED
    assert extract.index_tree(replaced.versions / VERSION) == replaced.old
    assert verify(replaced) == 0


@pytest.mark.parametrize("step", ["commit", "manifest", "quarantine"])
def test_interrupted_force_never_empties_the_archive(replaced, monkeypatch, step):
    def crash(*_, **__):
        raise Crash
    with monkeypatch.context() as patch:
        if step == "commit":
            real = Path.replace
            patch.setattr(Path, "replace", lambda self, target: (
                crash() if self.name.startswith(".extract_") else real(self, target)))
        elif step == "manifest":
            patch.setattr(extract, "write_manifest", crash)
        else:
            patch.setattr(extract, "move_to_quarantine", crash)
        with pytest.raises(Crash):
            replaced.run("--force")

    replaced.run()
    assert replaced.names() == [VERSION]
    assert verify(replaced) == 0
    copies = [p for p in replaced.versions.rglob("configuration.yaml")]
    contents = {extract.index_tree(p.parent)["configuration.yaml"]["sha256"] for p in copies}
    assert replaced.old["configuration.yaml"]["sha256"] in contents


# --- selection ---------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "old/.storage/auth", "old/.cloud/production_auth.json", ".STORAGE/auth", "Secrets.yaml",
    "secrets.yaml.bak", "secrets_old.yaml", "packages/my_secrets.yaml", "secrets/mqtt.yaml",
    "secrets copy.yaml", "secrets (1).yaml", "secrets2.yaml", "packages/copie de secrets.yaml",
    "scripts/my_secret.yaml", "passwords.yaml", "credentials.yaml",
    "id_rsa", "keys/id_ed25519.pub", "a.PEM", ".env.local", "00_documentation/.storage/auth",
])
def test_copies_of_credential_files_are_denied_everywhere(tmp_path, path):
    file = tmp_path / "scope.yaml"
    file.write_text("include: ['**']\n")
    for scope in (*PROFILES.values(), load_scope(file)):
        assert not scope.selects(path)


@pytest.mark.parametrize("path", ["go2rtc.yml", "Frigate.yml", "config/zigbee2mqtt/configuration.yaml", "frigate/config.yml", "zigbee2mqtt_old/configuration.yaml"])
def test_standard_profile_leaves_out_files_known_to_hold_credentials(path):
    assert not PROFILES["standard"].selects(path)


def test_a_disguised_path_does_not_bypass_the_denial(site):
    factory.make_backup(site.backups / "b.tar", {
        **factory.STANDARD_LAYOUT, "./.storage/auth": "SECRET", ".//.storage/./auth_provider": "SECRET"})
    file = site.root / "scope.yaml"
    file.write_text("include: ['**']\n")
    assert site.run("--scope", str(file)) == 0
    stored = {p.name for p in (site.versions / VERSION / ".storage").iterdir()}
    assert stored == {"core.entity_registry"}


# --- robustness ----------------------------------------------------------------

def test_an_older_failure_is_distinguished_from_the_latest(site):
    old = site.backups / "a_2020-01-01_10.00_x.tar"
    old.write_bytes(b"\0" * 100)
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == extract.EXIT_OLDER_BACKUP_FAILED
    assert site.run("--limit", "1") == 0


def test_two_backups_with_the_same_name_are_both_archived(site):
    factory.make_backup(site.backups / "a.tar")
    factory.make_backup(site.backups / "b.tar", {**factory.STANDARD_LAYOUT, "configuration.yaml": "b: 1\n"})
    assert site.run() == 0
    assert len(site.names()) == 2
    before = site.names()
    assert site.run() == 0 and site.names() == before


def test_an_unusable_entry_does_not_hide_the_backups(site):
    (site.backups / "z.tar").symlink_to("missing")
    (site.backups / "x_2026-13-01_99.99_y.tar").write_bytes(b"")
    os.utime(site.backups / "x_2026-13-01_99.99_y.tar", (0, 0))
    factory.make_backup(site.backups / "b.tar")
    assert site.run() == extract.EXIT_OLDER_BACKUP_FAILED
    assert site.names() == [VERSION]


def test_adoption_records_the_scope_of_the_interrupted_run(site):
    factory.make_backup(site.backups / "b.tar")
    assert site.run("--profile", "standard") == 0
    site.state.unlink()
    assert site.run() == 0
    assert site.entry()["scope"] == "standard"


# --- limits and copied secrets ----------------------------------------------

@pytest.mark.parametrize("option, message", [
    ("--max-files=1", "more than 1 files"),
    ("--max-file-size=0", "exceeds 0 MiB"),
    ("--max-total-size=0", "more than 0 MiB in total"),
])
def test_a_backup_beyond_the_limits_leaves_nothing_behind(site, capsys, option, message):
    factory.make_backup(site.backups / "b.tar")
    assert site.run(option) == extract.EXIT_BACKUP_FAILED
    assert message in capsys.readouterr().out
    assert site.names() == []
    assert not any((site.root / "temp").iterdir())
    # Not a permanent failure: wider limits accept the same backup.
    assert site.run() == extract.EXIT_OK


def test_a_gzip_bomb_is_stopped_before_it_is_written(site, monkeypatch):
    bomb = {**factory.STANDARD_LAYOUT, "big.yaml": "#" * (3 * 1024 * 1024)}
    backup = factory.make_backup(site.backups / "b.tar", bomb)
    assert backup.stat().st_size < 100_000
    written = []
    real = extract._write_member
    monkeypatch.setattr(extract, "_write_member", lambda inner, member, path: (
        written.append(member.name), real(inner, member, path))[1])
    assert site.run("--profile=standard", "--max-file-size=2") == extract.EXIT_BACKUP_FAILED
    assert "data/big.yaml" not in written


def test_the_volume_is_never_filled(site, monkeypatch, capsys):
    factory.make_backup(site.backups / "b.tar")
    usage = shutil.disk_usage(site.root)
    monkeypatch.setattr(extract.shutil, "disk_usage", lambda _: usage._replace(free=1024))
    assert site.run() == extract.EXIT_BACKUP_FAILED
    assert "would remain on the volume" in capsys.readouterr().out


def test_a_secret_copied_under_a_neutral_name_is_reported(site, capsys):
    factory.make_backup(site.backups / "b.tar", {
        **factory.STANDARD_LAYOUT,
        "secrets.yaml": "a: 'Tr0ub4dor&3'\nhost: nas.example.org\nmail: me@example.org\nname: homeassistant\n",
        "packages/x.yaml": "shell_command:\n  go: curl -u me:Tr0ub4dor&3 http://nas.example.org\n",
        "packages/y.yaml": "homeassistant:\n  name: me@example.org nas.example.org\n",
    })
    assert site.run("--profile", "standard") == extract.EXIT_OK
    output = capsys.readouterr().out
    assert "1 archived file(s) contain a value of secrets.yaml" in output
    assert "packages/x.yaml" in output and "Tr0ub4dor" not in output
    assert "secrets.yaml" not in site.entry()["extracted_paths"]
