from __future__ import annotations

import difflib
from pathlib import Path

import pytest

from ha_state_archive.common.files import index_tree, write_manifest
from ha_state_archive.common.redaction import MASK, redact_line, redact_lines
from ha_state_archive.diff import release_diff
from ha_state_archive.tools import verify

OLD = "2026-05-13_02-30_Automatic_backup_aaaa"
NEW = "2026-05-14_02-30_Automatic_backup_bbbb"


def version(root: Path, name: str, **files: str) -> Path:
    path = root / "versions" / name
    path.mkdir(parents=True)
    for file, text in files.items():
        (path / f"{file}.yaml").write_text(text)
    return path


def compare(root: Path, *extra: str, selectors=("previous", "latest")) -> tuple[int, str]:
    output = root / "diff.md"
    code = release_diff.main([
        "--versions-dir", str(root / "versions"), "--compare", *selectors,
        "--output", str(output), *extra])
    return code, output.read_text() if output.exists() else ""


# --- redaction -------------------------------------------------------------

SECRETS = [
    "command: curl -s -u admin:hunter2 http://nas/x",
    "run: mosquitto_pub -h nas -P hunter2 -t a",
    "run: sshpass -p 'hunter2' ssh nas",
    "cle: 1234",
    "  password: hunter2",
    "api_key: 'abc def'",
    '- "access_token": "abc123"',
    "  mqtt_password: hunter2  # comment",
    "url: rtsp://admin:hunter2@192.0.2.1/stream",
    "url: https://ha.example/api/webhook/abcDEF123",
    "Authorization: Bearer abcdefghijkl",
    "code: 1234",
    "x: eyJhbGciOiJI.eyJpc3MiOiJh.c2lnbmF0dXJl",
]


@pytest.mark.parametrize("line", SECRETS)
def test_credentials_are_masked(line):
    shown = redact_line(line)
    assert MASK in shown
    for value in ("hunter2", "abc def", "abc123", "abcDEF123", "abcdefghijkl", "1234", "eyJ"):
        assert value not in shown


@pytest.mark.parametrize("line", [
    "password: !secret mqtt_password",
    "  api_key: \"{{ states('input_text.key') }}\"",
    "alias: Turn on the light",
    "entity_id: sensor.token_count",
    "password:",
    "run: mosquitto_pub -h nas -p 1883 -t a",
    "action: script.clear_boucle",
    "  - condition: state",
])
def test_harmless_lines_stay_readable(line):
    assert redact_line(line) == line


def test_multiline_values_are_masked_and_positions_kept():
    lines = ["private_key: |", "  AAAA", "  BBBB", "name: x",
             "-----BEGIN RSA PRIVATE KEY-----", "zzzz", "-----END RSA PRIVATE KEY-----", "last: y"]
    shown = redact_lines(lines)
    assert len(shown) == len(lines)
    assert not any(v in "\n".join(shown) for v in ("AAAA", "BBBB", "zzzz"))
    assert shown[3] == "name: x" and shown[-1] == "last: y"


# --- diff ------------------------------------------------------------------

def test_changed_secret_is_visible_but_never_quoted(tmp_path):
    version(tmp_path, OLD, configuration="mqtt:\n  password: old-value\n")
    version(tmp_path, NEW, configuration="mqtt:\n  password: new-value\n")
    code, text = compare(tmp_path)
    assert code == 0
    assert "old-value" not in text and "new-value" not in text
    assert f"-  password: {MASK}" in text and f"+  password: {MASK}" in text
    assert "new-value" in compare(tmp_path, "--no-redact")[1]


def test_release_reports_are_masked_too(tmp_path):
    version(tmp_path, "2026-05-13_02-30_Home_v1_aaaa", configuration="password: old-value\n")
    version(tmp_path, "2026-05-14_02-30_Home_v2_bbbb", configuration="password: new-value\n")
    assert release_diff.main([
        "--versions-dir", str(tmp_path / "versions"), "--releases-dir", str(tmp_path / "out"),
        "--state-path", str(tmp_path / "state" / "s.json")]) == 0
    text = "".join(p.read_text() for p in tmp_path.rglob("*.md"))
    assert "v1__to__v2" in text and "-value" not in text


def test_output_is_a_standard_unified_diff(tmp_path):
    old = "".join(f"line {i}\n" for i in range(40))
    new = old.replace("line 3\n", "").replace("line 20\n", "changed\nadded\n") + "end\n"
    a, b = version(tmp_path, OLD, x=old), version(tmp_path, NEW, x=new)
    lines, volume, _, _ = release_diff.unified_diff_for_file(
        a / "x.yaml", b / "x.yaml", "x.yaml", "A", "B")
    reference = list(difflib.unified_diff(
        old.splitlines(), new.splitlines(), "A:x.yaml", "B:x.yaml", lineterm="",
        n=release_diff.DIFF_CONTEXT_LINES))
    assert lines == reference and volume == 5


def test_content_cannot_close_the_code_fence(tmp_path):
    version(tmp_path, OLD, x="a\n")
    version(tmp_path, NEW, x="a\n```\n# Injected\n")
    text = compare(tmp_path)[1]
    assert "\n````diff\n" in text and "\n````\n" in text


def test_version_selectors(tmp_path):
    version(tmp_path, OLD, x="a\n")
    version(tmp_path, NEW, x="b\n")
    (tmp_path / "versions" / "@eaDir").mkdir()
    (tmp_path / "versions" / "_quarantine").mkdir()
    assert compare(tmp_path, selectors=("2026-05-13", NEW))[0] == 0
    for bad in (("2026", "latest"), ("latest", NEW), ("nope", "latest")):
        assert compare(tmp_path, selectors=bad)[0] == 1


# --- verify ----------------------------------------------------------------

def run_verify(root: Path, *extra: str) -> int:
    return verify.main([
        "--versions-dir", str(root / "versions"), "--manifests-dir", str(root / "manifests"), *extra])


def test_verify_life_cycle(tmp_path, capsys):
    path = version(tmp_path, OLD, configuration="a: 1\n")
    write_manifest(tmp_path / "manifests", OLD, index_tree(path))
    assert run_verify(tmp_path) == verify.EXIT_OK

    version(tmp_path, NEW, configuration="a: 1\n")
    assert run_verify(tmp_path) == verify.EXIT_UNVERIFIED
    assert run_verify(tmp_path, "--record-missing") == verify.EXIT_OK

    (path / "configuration.yaml").write_text("a: 2\n")
    (path / "extra").write_text("")
    capsys.readouterr()
    assert run_verify(tmp_path, "--record-missing") == verify.EXIT_ALTERED
    out = capsys.readouterr().out
    assert "modified: configuration.yaml" in out and "unexpected: extra" in out


def test_damaged_manifest_is_never_replaced(tmp_path):
    version(tmp_path, OLD, configuration="a: 1\n")
    manifest = tmp_path / "manifests" / f"{OLD}.json"
    manifest.parent.mkdir()
    manifest.write_text("{")
    assert run_verify(tmp_path, "--record-missing") == verify.EXIT_ALTERED
    assert manifest.read_text() == "{"


@pytest.mark.parametrize("text", [
    "password: abc,SECRET",
    "password: abc#SECRET",
    "password: abc}SECRET",
    "password: 'it''s, SECRET'",
    "password: '*SECRET'",
    'password: "&SECRET"',
    "password: '{SECRET'",
    "password: '[SECRET'",
    "password: '!secret SECRET'",
    "password: *SECRET",
    "api_key:\n  SECRET",
    "tokens:\n- SECRET\n- SECRET",
    "tokens:\n  - SECRET\n  - abc:SECRET",
    "password: | # comment\n  SECRET",
    "password: >-\n  SECRET\n\n  SECRET",
    'password: "abc\n  SECRET\n  SECRET"',
    "password: abc\n  SECRET",
    "- password: abc\n    SECRET",
    "api_keys: [SECRET, SECRET]",
    "api_keys: [a,\n  SECRET]",
    "credentials: {user: a, value: SECRET}",
    "mqtt: {user: a, password: SECRET, port: 1883}",
    'mqtt: {"password": "a, SECRET", "user": "b"}',
    "wifi: {password: SECRET}",
    "pass: SECRET",
    "pin: SECRET",
    "auth_key: SECRET",
    "mot_de_passe: SECRET",
    "alarm_code: 4821SECRET",
    "url: http://user:pa@SECRET@192.0.2.1/",
    "ssid_pass: SECRET",
    "url: http://SECRET@192.0.2.1/",
    "url: http://192.0.2.1/?a=1&auth=SECRET",
])
def test_no_part_of_a_credential_is_shown(text):
    shown = "\n".join(redact_lines(text.split("\n")))
    assert "SECRET" not in shown and MASK in shown


def test_what_surrounds_a_credential_stays_readable():
    lines = [
        "mqtt: {user: bob, password: x, port: 1883}",
        "api_key:",
        "  !secret my_key",
        "token_helper:",
        "  name: Kitchen",
        "  icon: mdi:key",
        "tokens:",
        "- a",
        "next: readable",
        "bypass: true",
        "author: someone",
        "pinned: yes",
        "password: a",
        "",
        "after: readable",
    ]
    shown = redact_lines(lines)
    assert shown == [
        f"mqtt: {{user: bob, password: {MASK}, port: 1883}}",
        *lines[1:7], MASK, *lines[8:12], f"password: {MASK}", *lines[13:],
    ]


def test_audit_errors_never_quote_the_file(tmp_path):
    from ha_state_archive.audit.include_resolver import load_document

    file = tmp_path / "a.yaml"
    file.write_text("password: *Sup3r\n")
    assert "Sup3r" not in load_document(file).error
