"""Durable file writes and integrity manifests shared by the pipeline modules."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

MANIFEST_SCHEMA = 1
_CHUNK = 1024 * 1024
_DISCARDED_PREFIX = ".discarded-"


def atomic_write_text(path: Path, content: str) -> None:
    """Replace `path` in one step. A crash leaves the old or the new content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def _fsync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def fsync_tree(root: Path) -> None:
    """Flush a tree to disk. Needed before a rename presents it as complete, or
    before its only other copy is deleted: a power cut could otherwise leave
    empty files behind."""
    for current, _, names in os.walk(root):
        for name in names:
            path = Path(current) / name
            if not path.is_symlink():
                _fsync(path)
        _fsync(Path(current))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def index_tree(root: Path) -> dict[str, dict]:
    """Hash every file below `root`. Symlinks are recorded, never followed."""
    files: dict[str, dict] = {}
    for current, dirs, names in os.walk(root):
        # Synology writes its thumbnails and attributes inside any folder.
        dirs[:] = sorted(d for d in dirs if d != "@eaDir")
        for name in sorted(names + [d for d in dirs if (Path(current) / d).is_symlink()]):
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                files[relative] = {"symlink": os.readlink(path)}
            else:
                files[relative] = {"sha256": sha256_file(path), "size": path.stat().st_size}
    return dict(sorted(files.items()))


_VERSION_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}(?:_|$)")


def list_versions(versions_dir: Path) -> list[Path]:
    """Archived versions, oldest first. Quarantine, NAS metadata and any other
    entry that does not follow the ingestion naming contract are ignored."""
    return sorted(
        (
            p for p in versions_dir.iterdir()
            if _VERSION_RE.match(p.name) and p.is_dir() and not p.is_symlink()
        ),
        key=lambda p: p.name,
    )


def manifest_path(manifests_dir: Path, version: str) -> Path:
    return manifests_dir / f"{version}.json"


def write_manifest(
    manifests_dir: Path, version: str, files: dict[str, dict], **metadata: object
) -> None:
    payload = {"schema": MANIFEST_SCHEMA, "version": version, **metadata, "files": files}
    atomic_write_text(
        manifest_path(manifests_dir, version),
        json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
    )


def load_manifest(manifests_dir: Path, version: str) -> dict | None:
    """Return the manifest, None when absent. Raises ValueError when invalid."""
    path = manifest_path(manifests_dir, version)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("schema") != MANIFEST_SCHEMA
        or not isinstance(data.get("files"), dict)
    ):
        raise ValueError(f"unsupported manifest: {path}")
    return data


def free_target(directory: Path, name: str) -> Path:
    """A path that does not exist yet. An existing artifact is never merged
    into or overwritten."""
    target = directory / name
    counter = 2
    while os.path.lexists(target):
        target = directory / f"{name}__{counter}"
        counter += 1
    return target


def move_to_quarantine(
    source: Path, quarantine_dir: Path, day: str, *, name: str | None = None
) -> Path:
    """Move an artifact to `<quarantine>/<day>/` and return its new location.

    Across filesystems the copy is completed under a temporary name before
    the source is removed: an interruption never leaves a truncated artifact
    under its final name, on either side, nor removes the only complete copy.
    """
    directory = quarantine_dir / day
    directory.mkdir(parents=True, exist_ok=True)
    target = free_target(directory, name or source.name)
    try:
        os.rename(source, target)
        return target
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    partial = directory / f".partial-{target.name}"
    if partial.is_dir() and not partial.is_symlink():
        shutil.rmtree(partial)
    elif os.path.lexists(partial):
        partial.unlink()
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, partial, symlinks=True)
        if index_tree(source) != index_tree(partial):
            raise OSError(f"copy verification failed: {source}")
        fsync_tree(partial)
        os.rename(partial, target)
        _fsync(directory)
        # Hidden first: a half-deleted version must not look like a version.
        discarded = source.with_name(f"{_DISCARDED_PREFIX}{source.name.lstrip('.')}")
        if discarded.exists():
            shutil.rmtree(discarded)
        os.rename(source, discarded)
        shutil.rmtree(discarded)
    else:
        shutil.copy2(source, partial, follow_symlinks=False)
        if not partial.is_symlink():
            _fsync(partial)
        os.rename(partial, target)
        source.unlink()
    return target
