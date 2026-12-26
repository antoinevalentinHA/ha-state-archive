"""Builds small Home Assistant backups shaped like the real ones."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

PASSWORD = "correct horse battery staple"

STANDARD_LAYOUT = {
    "configuration.yaml": "homeassistant:\n  packages: !include_dir_named packages\nautomation: !include automations.yaml\n",
    "automations.yaml": "- alias: Demo\n  triggers: []\n  actions: []\n",
    "packages/heating.yaml": "input_number:\n  target:\n    name: Target\n",
    "secrets.yaml": "wifi: s3cr3t-value\n",
    ".storage/core.entity_registry": json.dumps({"data": {"entities": []}}),
    ".storage/auth": '{"token": "s3cr3t-value"}',
    "custom_components/x/services.yaml": "a: 1\n",
    ".HA_VERSION": "2026.12.2",
}

# Stands in for a hassio-tar compatible binary: a stdin -> stdout filter that
# reads HASSIO_PASSWORD. The "cipher" is a XOR, the interface is the contract.
STUB_DECRYPTOR = """#!/usr/bin/env python3
import os, sys
if os.environ.get("HASSIO_PASSWORD") != %r:
    sys.stderr.write("invalid password\\n"); sys.exit(1)
sys.stdout.buffer.write(bytes(b ^ 0x5A for b in sys.stdin.buffer.read()))
""" % PASSWORD


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o600
    info.mtime = 1_760_000_000
    tar.addfile(info, io.BytesIO(data))


def inner_tar(files: dict[str, str], *, compressed: bool = True, prefix: str = "") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz" if compressed else "w") as tar:
        for name, text in files.items():
            _add(tar, f"{prefix}data/{name}", text.encode())
    return buffer.getvalue()


def make_backup(
    path: Path,
    files: dict[str, str] | None = None,
    *,
    slug: str = "abcd1234",
    name: str = "Demo",
    date: str = "2026-12-01T04:45:00+01:00",
    compressed: bool = True,
    prefix: str = "",
    payload: bytes | None = None,
    transform=lambda data: data,
) -> Path:
    """An outer tar with a clear-text backup.json and the configuration tar."""
    data = payload
    if data is None:
        data = inner_tar(files or STANDARD_LAYOUT, compressed=compressed, prefix=prefix)
    inner = "homeassistant.tar.gz" if compressed else "homeassistant.tar"
    metadata = {
        "slug": slug,
        "name": name,
        "date": date,
        "homeassistant": {"version": "2026.12.2"},
        "extra": {"supervisor.backup_request_date": date},
    }
    with tarfile.open(path, "w") as outer:
        _add(outer, f"{prefix}backup.json", json.dumps(metadata).encode())
        _add(outer, f"{prefix}{inner}", transform(data))
    return path


def make_encrypted_backup(path: Path, source_dir: Path, *, version: int, password=PASSWORD) -> Path:
    """A real SecureTar archive written by the Home Assistant library."""
    import securetar

    with securetar.SecureTarArchive(
        path, "w", create_version=version, password=password
    ) as archive:
        meta = json.dumps({"slug": "abcd1234", "name": "Demo", "date": "2026-12-01T04:45:00+01:00"})
        _add(archive.tar, "backup.json", meta.encode())
        with archive.create_tar("homeassistant.tar.gz", gzip=True) as inner:
            inner.add(source_dir, arcname="data")
    return path
