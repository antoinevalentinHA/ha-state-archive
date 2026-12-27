#!/usr/bin/env python3
"""
extract.py -- Home Assistant backup ingestion for ha-state-archive.

Reads Home Assistant backups stored on an external infrastructure (e.g. a
NAS), decrypts them when needed, and produces immutable versioned directories
ready for audit and diff processing.

Design goals:
- backup source directory is never modified;
- decryption key is never logged;
- temporary extraction directories are always cleaned up;
- partial extractions due to older backup structures are tolerated;
- state file prevents redundant reprocessing;
- extraction is atomic: target directory is only committed on success, after
  the whole backup stream has been read and verified;
- an existing version is never deleted: `--force` moves it to quarantine;
- every version gets an integrity manifest, stored outside the version.
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tarfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ha_state_archive.common.files import (
    atomic_write_text,
    fsync_tree,
    index_tree,
    load_manifest,
    manifest_path,
    move_to_quarantine,
    sha256_file,
    write_manifest,
)
from ha_state_archive.common.redaction import count_inline_credentials, secret_values
from ha_state_archive.ingestion.backup_reader import (
    normalize_member_name,
    open_config_tar,
    read_backup_json,
    safe_parts,
)
from ha_state_archive.ingestion.scope import (
    NUMBERED,
    PROFILES,
    STANDARD,
    Scope,
    ScopeError,
    is_denied,
    load_scope,
)

# Extraction is rejected if this file is absent from the backup.
_REQUIRED_FILE = "configuration.yaml"
_DATA_PREFIX = "data/"
_SAMPLE_SIZE = 20
_VERSION_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}(?:_[^/\0]*)?")
_REPLACED_PREFIX = ".replaced-"
_SECRETS_FILES = ("secrets.yaml", "secrets.yml")
_MIB = 1024 * 1024
# Never fill the volume that also holds the backups and the archive.
_DISK_RESERVE = 256 * _MIB


@dataclass(frozen=True)
class Limits:
    """What one backup may write. Far above any real configuration: exceeding
    them means a damaged or hostile backup, or a scope that is too wide."""

    max_files: int = 200_000
    max_file_size: int = 256 * _MIB
    max_total_size: int = 4096 * _MIB

    def check(self, name: str, size: int, count: int, total: int, directory: Path) -> None:
        reason = ""
        if count >= self.max_files:
            reason = f"more than {self.max_files} files (--max-files)"
        elif size > self.max_file_size:
            reason = f"{name} exceeds {self.max_file_size // _MIB} MiB (--max-file-size)"
        elif total + size > self.max_total_size:
            reason = f"more than {self.max_total_size // _MIB} MiB in total (--max-total-size)"
        elif shutil.disk_usage(directory).free - size < _DISK_RESERVE:
            reason = f"less than {_DISK_RESERVE // _MIB} MiB would remain on the volume"
        if reason:
            raise RuntimeError(f"Extraction refused: {reason}.")

EXIT_OK = 0
EXIT_FATAL = 1
EXIT_BACKUP_FAILED = 3
# The most recent backup is archived, an older one failed.
EXIT_OLDER_BACKUP_FAILED = 4
EXIT_BUSY = 75


class BusyError(RuntimeError):
    """Another extraction holds the lock. Nothing failed: try again later."""


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class ExtractionResult:
    def __init__(
        self,
        *,
        status: str,
        target: Path,
        extracted_paths: list[str],
        missing_paths: list[str],
        files: dict[str, dict],
        out_of_scope: list[str],
        skipped: list[str],
        scope: str,
    ) -> None:
        self.status = status
        self.target = target
        self.extracted_paths = extracted_paths
        self.missing_paths = missing_paths
        self.files = files
        self.out_of_scope = out_of_scope
        self.skipped = skipped
        self.scope = scope


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _log(message: str) -> None:
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now}] {message}", flush=True)


def _fail(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------------------
# State file
# ---------------------------------------------------------------------------

def _load_state(state_path: Path) -> dict[str, dict]:
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"State file is not valid JSON: {state_path}: {exc}") from exc


def _save_state(state_path: Path, state: dict[str, dict]) -> None:
    atomic_write_text(state_path, json.dumps(state, indent=2, sort_keys=True))


@contextmanager
def _exclusive_run(state_path: Path):
    """Two concurrent runs would share staging directories and state."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_name(state_path.name + ".lock").open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EWOULDBLOCK, errno.EACCES):
                raise
            raise BusyError("another extraction is already running") from exc
        yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sanitize_label(value: str) -> str:
    value = value.strip().replace(" ", "_")
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    value = re.sub(r"_+", "_", value)
    return value.strip("_") or "backup"


def _parse_date_from_filename(name: str) -> dt.datetime | None:
    m = re.search(r"(?P<date>\d{4}-\d{2}-\d{2})_(?P<h>\d{2})\.(?P<m>\d{2})", name)
    if not m:
        return None
    try:
        return dt.datetime.strptime(
            f"{m.group('date')} {m.group('h')}:{m.group('m')}",
            "%Y-%m-%d %H:%M",
        )
    except ValueError:
        return None


def _parse_date_arg(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d_%H-%M", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(value, fmt)
        except ValueError:
            pass
    raise ValueError(
        f"Invalid date: {value!r}. Accepted formats: YYYY-MM-DD or YYYY-MM-DD_HH-MM"
    )


def _read_meta(backup: Path) -> dict:
    """Backup metadata: the optional `<stem>_meta.json` sidecar takes
    precedence over the `backup.json` embedded in every backup."""
    meta_path = backup.with_name(backup.stem + "_meta.json")
    if meta_path.exists():
        try:
            sidecar = json.loads(meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError(f"Invalid meta JSON: {meta_path}: {exc}") from exc
        if not isinstance(sidecar, dict):
            raise RuntimeError(f"Invalid meta JSON: {meta_path}: not an object")
        return sidecar

    embedded = read_backup_json(backup)
    extra = embedded.get("extra")
    core = embedded.get("homeassistant")
    meta = {
        "backup_id": embedded.get("slug"),
        "name": embedded.get("name"),
        # The request date and the file name carry the local time of the
        # installation; `date` is usually UTC and only serves as last resort.
        "date": (extra.get("supervisor.backup_request_date") if isinstance(extra, dict) else None)
        or (None if _parse_date_from_filename(backup.name) else embedded.get("date")),
        "homeassistant_version": core.get("version") if isinstance(core, dict) else core,
    }
    return {key: value for key, value in meta.items() if value}


def _backup_datetime(backup: Path, meta: dict) -> dt.datetime:
    date_raw = meta.get("date")
    if isinstance(date_raw, str):
        try:
            return dt.datetime.fromisoformat(date_raw).replace(tzinfo=None)
        except ValueError:
            pass

    parsed = _parse_date_from_filename(backup.name)
    if parsed is not None:
        return parsed

    return dt.datetime.fromtimestamp(backup.stat().st_mtime)


def _version_dir_name(backup: Path, meta: dict) -> str:
    backup_id = str(meta.get("backup_id") or "")
    display_name = str(meta.get("name") or backup.stem)

    ts = _backup_datetime(backup, meta)
    date_part = ts.strftime("%Y-%m-%d_%H-%M")
    label = _sanitize_label(display_name)

    m = re.search(r"_(\d{8})\.tar$", backup.name)
    file_id = m.group(1) if m else ""
    suffix = backup_id or file_id

    if suffix:
        return f"{date_part}_{label}_{_sanitize_label(suffix)}"
    return f"{date_part}_{label}"


# ---------------------------------------------------------------------------
# Backup listing
# ---------------------------------------------------------------------------

def _list_backups(
    backup_dir: Path,
    *,
    since_date: dt.datetime | None,
    limit: int | None,
) -> list[tuple[Path, dict]]:
    items: list[tuple[Path, dict, dt.datetime]] = []

    for backup in backup_dir.glob("*.tar"):
        if not backup.is_file():
            _log(f"WARNING: not a file, ignored: {backup.name}")
            continue
        meta = _read_meta(backup)
        ts = _backup_datetime(backup, meta)

        if since_date and ts < since_date:
            continue

        items.append((backup, meta, ts))

    # A backup dated in the future (wrong clock) must not remain the most
    # recent one for years, and hide those that follow.
    horizon = dt.datetime.now(tz=items[0][2].tzinfo if items else None) + dt.timedelta(days=1)
    for backup, _, ts in items:
        if ts > horizon:
            _log(f"WARNING: dated in the future, never taken as the most recent: {backup.name}")
    items.sort(key=lambda x: (x[2] <= horizon, x[2]))

    if limit is not None and limit > 0:
        items = items[-limit:]

    return [(backup, meta) for backup, meta, _ in items]


# ---------------------------------------------------------------------------
# Prerequisites
# ---------------------------------------------------------------------------

def _check_prerequisites(backup_dir: Path, hassio_tar: Path | None) -> None:
    if not backup_dir.exists() or not backup_dir.is_dir():
        _fail(f"Backup directory not found: {backup_dir}")

    if hassio_tar is None:
        return  # native backend: requirements depend on each backup

    if not hassio_tar.exists():
        _fail(f"hassio-tar binary not found: {hassio_tar}")

    if not os.access(hassio_tar, os.X_OK):
        _fail(f"hassio-tar is not executable: {hassio_tar}")

    if not os.environ.get("HASSIO_PASSWORD"):
        _fail(
            "HASSIO_PASSWORD is not set. "
            "Set it before running: "
            "read -ersp 'Backup password: ' HASSIO_PASSWORD && export HASSIO_PASSWORD"
        )


def _load_password_file() -> None:
    """Support container secrets: HASSIO_PASSWORD_FILE names a file."""
    path = os.environ.get("HASSIO_PASSWORD_FILE")
    if not path or os.environ.get("HASSIO_PASSWORD"):
        return
    try:
        password = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeDecodeError) as exc:
        _fail(f"HASSIO_PASSWORD_FILE cannot be read: {type(exc).__name__}")
    if password:
        os.environ["HASSIO_PASSWORD"] = password


def _unstable_backups(backups: list[Path], delay: int) -> set[Path]:
    """Backups whose size or modification time changes during `delay`."""

    def snapshot() -> dict[Path, tuple[int, int] | None]:
        out: dict[Path, tuple[int, int] | None] = {}
        for backup in backups:
            try:
                stat = backup.stat()
                out[backup] = (stat.st_size, stat.st_mtime_ns)
            except FileNotFoundError:
                out[backup] = None
        return out

    if delay <= 0 or not backups:
        return set()
    before = snapshot()
    time.sleep(delay)
    after = snapshot()
    return {b for b in backups if before[b] != after[b] or after[b] is None}


# ---------------------------------------------------------------------------
# Archive extraction
# ---------------------------------------------------------------------------

def _write_member(inner: tarfile.TarFile, member: tarfile.TarInfo, path: Path) -> dict:
    source = inner.extractfile(member)
    assert source is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with path.open("wb") as handle:
        while chunk := source.read(1024 * 1024):
            handle.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    # Never executable nor group/other writable, always readable by the owner.
    path.chmod((member.mode & 0o644) | 0o600)
    os.utime(path, (member.mtime, member.mtime))
    return {"sha256": digest.hexdigest(), "size": size}


def _extract_to_staging(
    backup: Path, staging: Path, hassio_tar: Path | None, scope: Scope, limits: Limits
) -> tuple[dict[str, dict], list[str], list[str], list[str]]:
    """Fill `staging`. Returns (files, out-of-scope YAML files, skipped links,
    configuration files left out although the scope covers them)."""
    files: dict[str, dict] = {}
    out_of_scope: list[str] = []
    skipped: list[str] = []
    denied: list[str] = []
    secrets: set[str] = set()
    total = 0
    directories = 0

    with open_config_tar(backup, hassio_tar) as inner:
        for member in inner:
            name = normalize_member_name(member.name)
            if not name.startswith(_DATA_PREFIX):
                continue
            relative = name[len(_DATA_PREFIX):]
            if not relative:
                continue
            # The path that is checked must be the path that is written:
            # `./.storage/auth` is `.storage/auth`.
            parts = safe_parts(relative)
            if parts is not None:
                relative = "/".join(parts)
            selected = (
                scope.keeps_directory(relative) if member.isdir() else scope.selects(relative)
            )
            if not selected:
                if member.isreg() and parts and parts[-1].lower() in _SECRETS_FILES \
                        and member.size <= _MIB:
                    # Read in memory only, to find copies of these values below.
                    handle = inner.extractfile(member)
                    assert handle is not None
                    secrets |= secret_values(handle.read().decode("utf-8", "replace"))
                if (
                    member.isreg()
                    and scope is not STANDARD
                    and relative != ".HA_VERSION"
                    and STANDARD.selects(relative)
                ):
                    out_of_scope.append(relative)
                elif (
                    member.isreg()
                    and relative.endswith((".yaml", ".yml"))
                    and is_denied(relative)
                    and parts[-1] not in _SECRETS_FILES
                ):
                    denied.append(relative)
                continue
            if parts is None:
                raise RuntimeError(f"Extraction refused: unsafe path in backup: {member.name!r}")
            path = staging.joinpath(*parts)
            if member.isdir():
                directories += 1
                limits.check(relative, 0, len(files) + directories, total, staging)
                path.mkdir(parents=True, exist_ok=True)
            elif member.isreg():
                limits.check(relative, member.size, len(files) + directories, total, staging)
                files["/".join(parts)] = _write_member(inner, member, path)
                total += member.size
            else:
                # Links and devices could point outside the version.
                skipped.append(relative)
    if denied:
        _log(f"Not archived, named like credentials: {', '.join(sorted(denied)[:5])}")
    _report_copied_secrets(staging, files, secrets)
    # What a consumer of the version must know it cannot see.
    not_archived = sorted(
        {*denied, *(name for name in skipped if name.endswith((".yaml", ".yml")))}
    )
    return files, out_of_scope, skipped, not_archived


def _top_level_paths(files: dict[str, dict], scope: Scope) -> tuple[list[str], list[str]]:
    """State file view: extracted paths, and expected paths that are absent."""
    if scope.expected:
        present = [
            path for path in scope.expected
            if path in files or any(name.startswith(path + "/") for name in files)
        ]
        missing = [path for path in scope.expected if path not in present]
    else:
        present = sorted({name.split("/", 1)[0] for name in files})
        missing = []
    return [_DATA_PREFIX + p for p in present], [_DATA_PREFIX + p for p in missing]


def _report_inline_credentials(staging: Path, files: dict[str, dict]) -> None:
    """Archives are faithful copies: say so when they hold clear-text secrets."""
    hits = {}
    for name in files:
        if name.endswith((".yaml", ".yml")):
            text = (staging / name).read_text(encoding="utf-8", errors="replace")
            if count := count_inline_credentials(text):
                hits[name] = count
    if hits:
        sample = ", ".join(sorted(hits)[:5])
        _log(
            f"WARNING: {sum(hits.values())} credential-like value(s) stored in clear text "
            f"in {len(hits)} archived file(s) (move them to secrets.yaml): {sample}"
        )


def _report_copied_secrets(staging: Path, files: dict[str, dict], secrets: set[str]) -> None:
    """Values of secrets.yaml found in archived files, whatever the key that
    holds them. This is what a search by key name cannot see."""
    if not secrets:
        return
    known = re.compile(b"|".join(re.escape(s.encode()) for s in sorted(secrets)))
    hits = [
        name for name in files
        if files[name]["size"] <= 16 * _MIB and known.search((staging / name).read_bytes())
    ]
    if hits:
        _log(
            f"WARNING: {len(hits)} archived file(s) contain a value of secrets.yaml in clear "
            f"text (use !secret, then change it): {', '.join(sorted(hits)[:5])}"
        )


def _replace_version(
    staging: Path, target: Path, record, manifests_dir: Path, quarantine_dir: Path
) -> None:
    """Commit `staging` in place of an existing version, which goes to
    quarantine with its manifest.

    The archive holds a complete version at every step, and an interruption is
    settled by `_settle_replacements`.
    """
    # Refuse before touching anything when the quarantine is unusable.
    (quarantine_dir / dt.datetime.now().strftime("%Y-%m-%d")).mkdir(parents=True, exist_ok=True)

    aside = target.with_name(_REPLACED_PREFIX + target.name)
    manifest = manifest_path(manifests_dir, target.name)
    old_manifest = manifests_dir / aside.name
    if manifest.exists():
        atomic_write_text(old_manifest, manifest.read_text(encoding="utf-8"))
    else:
        old_manifest.unlink(missing_ok=True)

    target.replace(aside)
    try:
        staging.replace(target)
    except OSError:
        aside.replace(target)
        old_manifest.unlink(missing_ok=True)
        raise
    record()
    _quarantine_replaced(aside, manifests_dir, quarantine_dir)


def _quarantine_replaced(aside: Path, manifests_dir: Path, quarantine_dir: Path) -> None:
    named = aside.with_name(aside.name[len(_REPLACED_PREFIX):])
    moved = move_to_quarantine(
        aside, quarantine_dir, dt.datetime.now().strftime("%Y-%m-%d"), name=named.name + "__replaced"
    )
    old_manifest = manifests_dir / aside.name
    if old_manifest.exists():
        # Copied rather than renamed: the quarantine may be on another disk.
        atomic_write_text(
            moved.with_name(moved.name + ".manifest.json"), old_manifest.read_text(encoding="utf-8")
        )
        old_manifest.unlink()
    _log(f"Previous version moved to quarantine: {moved}")


def _settle_replacements(versions_dir: Path, manifests_dir: Path, quarantine_dir: Path) -> None:
    """Finish, or undo, a replacement interrupted by a crash."""
    for aside in sorted(versions_dir.glob(_REPLACED_PREFIX + "*")):
        target = aside.with_name(aside.name[len(_REPLACED_PREFIX):])
        if os.path.lexists(target):
            manifest = load_manifest(manifests_dir, target.name)
            if manifest is not None and manifest["files"] == index_tree(target):
                _quarantine_replaced(aside, manifests_dir, quarantine_dir)
                continue
            # The new version was not recorded: it can be extracted again.
            unrecorded = target.with_name(".discarded-" + target.name)
            if unrecorded.exists():
                shutil.rmtree(unrecorded)
            target.replace(unrecorded)
            aside.replace(target)
            shutil.rmtree(unrecorded)
        else:
            aside.replace(target)
        (manifests_dir / aside.name).unlink(missing_ok=True)
        _log(f"Interrupted replacement undone, previous version restored: {target.name}")


def _extract_backup(
    backup: Path,
    backup_sha: str,
    target: Path,
    temp_dir: Path,
    hassio_tar: Path | None,
    *,
    force: bool,
    scope: Scope = NUMBERED,
    manifests_dir: Path,
    quarantine_dir: Path,
    limits: Limits = Limits(),
) -> ExtractionResult:
    if os.path.lexists(target) and not force:
        # A run interrupted between the commit and the state update leaves a
        # complete version behind. Its manifest proves it, or nothing does.
        manifest = load_manifest(manifests_dir, target.name)
        if (
            manifest is None
            or manifest.get("backup_sha256") != backup_sha
            or manifest["files"] != index_tree(target)
        ):
            raise RuntimeError(f"Version already extracted: {target}")
        _log(f"Adopting verified version from an interrupted run: {target.name}")
        # The version was made with the scope of that run, not of this one.
        name = str(manifest.get("scope") or scope.name)
        present, missing = _top_level_paths(manifest["files"], PROFILES.get(name, STANDARD))
        return ExtractionResult(
            status="partial" if missing else "ok",
            target=target,
            extracted_paths=present,
            missing_paths=missing,
            files=manifest["files"],
            out_of_scope=[],
            skipped=[],
            scope=name,
        )

    staging = temp_dir / f".extract_{target.name}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    try:
        _log(f"Extracting: {backup.name} -> {staging.name}")
        before = backup.stat()
        files, out_of_scope, skipped, not_archived = _extract_to_staging(
            backup, staging, hassio_tar, scope, limits
        )
        after = backup.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError("Backup changed during extraction, it will be retried.")

        if _REQUIRED_FILE not in files:
            raise RuntimeError(f"Extraction refused: {_DATA_PREFIX}{_REQUIRED_FILE} is absent.")

        present, missing = _top_level_paths(files, scope)
        _report_inline_credentials(staging, files)
        fsync_tree(staging)

        def record() -> None:
            write_manifest(
                manifests_dir,
                target.name,
                dict(sorted(files.items())),
                backup=backup.name,
                backup_sha256=backup_sha,
                scope=scope.name,
                **({"not_archived": not_archived} if not_archived else {}),
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if os.path.lexists(target):
                _replace_version(staging, target, record, manifests_dir, quarantine_dir)
            else:
                record()
                staging.replace(target)
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                raise RuntimeError(
                    "--temp-dir and --versions-dir must be on the same filesystem "
                    "(and in the same container volume): atomic commit is impossible"
                ) from exc
            raise
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    status = "partial" if missing else "ok"
    _log(f"Version created: {target.name} [{status}] ({len(files)} files)")
    if missing:
        _log(f"Tolerated absent paths: {len(missing)}")
    if skipped:
        _log(f"WARNING: links or special files not archived: {', '.join(skipped[:5])}")
    if out_of_scope:
        _log(
            f"WARNING: {len(out_of_scope)} configuration file(s) of this backup are outside "
            f"the '{scope.name}' scope and were NOT archived: "
            f"{', '.join(sorted(out_of_scope)[:5])} (see --profile standard)"
        )

    return ExtractionResult(
        status=status,
        target=target,
        extracted_paths=present,
        missing_paths=missing,
        files=files,
        out_of_scope=sorted(out_of_scope),
        skipped=skipped,
        scope=scope.name,
    )


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def _state_entry(
    *,
    backup: Path,
    backup_sha: str,
    target_name: str,
    meta: dict,
    status: str,
    extracted_paths: list[str],
    missing_paths: list[str],
    error: str,
    scope: str,
    out_of_scope: list[str] | None = None,
    skipped: list[str] | None = None,
) -> dict:
    return {
        "sha256": backup_sha,
        "version_dir": target_name,
        "processed_at": dt.datetime.now().isoformat(timespec="seconds"),
        "meta_name": str(meta.get("name", "")),
        "meta_date": str(meta.get("date", "")),
        "homeassistant_version": str(meta.get("homeassistant_version", "")),
        "status": status,
        "extracted_paths": extracted_paths,
        "missing_paths": missing_paths,
        "error": error,
        "scope": scope,
        "out_of_scope_count": len(out_of_scope or []),
        "out_of_scope_sample": (out_of_scope or [])[:_SAMPLE_SIZE],
        "skipped_links": (skipped or [])[:_SAMPLE_SIZE],
    }


def _note_retired(state: dict[str, dict], versions_dir: Path, quarantine_dir: Path) -> bool:
    """Remember which versions left the archive through the quarantine: after
    the purge, nothing else tells them from versions that were lost."""
    quarantined = {path.name for path in quarantine_dir.glob("*/*")}
    changed = False
    for entry in state.values():
        name = str(entry.get("version_dir") or "")
        if (
            name in quarantined
            and entry.get("status") in ("ok", "partial")
            and not entry.get("retired")
            and not os.path.lexists(versions_dir / name)
        ):
            entry["retired"] = changed = True
    return changed


def _process(
    *,
    backup_dir: Path,
    versions_dir: Path,
    temp_dir: Path,
    state_path: Path,
    hassio_tar: Path | None,
    latest_only: bool,
    limit: int | None,
    since_date: dt.datetime | None,
    force: bool,
    dry_run: bool,
    continue_on_error: bool,
    scope: Scope = NUMBERED,
    manifests_dir: Path | None = None,
    quarantine_dir: Path | None = None,
    restore_missing: bool = False,
    stabilization_delay: int = 0,
    limits: Limits = Limits(),
    latest_version_file: Path | None = None,
) -> tuple[int, int, bool]:
    """Returns (processed, failed, whether the most recent backup failed)."""
    if latest_version_file:
        latest_version_file.parent.mkdir(parents=True, exist_ok=True)
        latest_version_file.unlink(missing_ok=True)
    _check_prerequisites(backup_dir, hassio_tar)
    manifests_dir = manifests_dir or state_path.parent / "manifests"
    quarantine_dir = quarantine_dir or versions_dir / "_quarantine"

    state = _load_state(state_path)

    effective_limit = 1 if latest_only else limit
    backups = _list_backups(backup_dir, since_date=since_date, limit=effective_limit)

    if not backups:
        _log("No backups found matching the current filters.")
        return 0, 0, False

    if not dry_run:
        versions_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)
        _settle_replacements(versions_dir, manifests_dir, quarantine_dir)
        if _note_retired(state, versions_dir, quarantine_dir):
            _save_state(state_path, state)

    failed = 0
    latest_failed = False
    candidates: list[tuple[Path, dict]] = []
    for backup, meta in backups:
        previous = state.get(backup.name, {})
        done = False
        if not force and previous.get("status") in ("ok", "partial"):
            try:
                done = previous.get("sha256") == sha256_file(backup)
            except OSError as exc:
                # One unreadable backup must not stop the others.
                failed += 1
                latest_failed = latest_failed or backup == backups[-1][0]
                _log(f"Extraction failed: {backup.name}: unreadable ({exc.strerror}), state unchanged")
                if not continue_on_error:
                    raise
                continue
        if done:
            version = str(previous.get("version_dir") or _version_dir_name(backup, meta))
            if os.path.lexists(versions_dir / version):
                _log(f"Already processed, skipping: {backup.name}")
                continue
            if not restore_missing:
                # Quarantined or purged by the retention workflow: extracting
                # it again would silently undo a retention decision.
                if previous.get("retired") or any(
                    path.name == version for path in quarantine_dir.glob("*/*")
                ):
                    _log(f"Already processed, version retired, skipping: {backup.name}")
                else:
                    _log(
                        f"WARNING: already processed, but version {version} is neither in the "
                        f"archive nor in quarantine: purged, or lost. Skipping {backup.name} "
                        "(use --restore-missing to extract it again)"
                    )
                continue
        candidates.append((backup, meta))

    unstable = _unstable_backups(
        [backup for backup, _ in candidates], 0 if dry_run else stabilization_delay
    )

    processed = 0

    for backup, meta in candidates:
        if backup in unstable:
            _log(f"Backup still being written, postponed: {backup.name}")
            continue

        target_name = _version_dir_name(backup, meta)
        _log(f"Candidate: {backup.name}")
        _log(f"Target version: {target_name}")

        if dry_run:
            continue

        backup_sha = ""
        try:
            backup_sha = sha256_file(backup)
            previous = state.get(backup.name, {})
            known_name = str(previous.get("version_dir") or "")
            if (
                previous.get("status") in ("ok", "partial")
                and previous.get("sha256") == backup_sha
                and _VERSION_NAME_RE.fullmatch(known_name)
            ):
                # The same backup keeps its name, even when its metadata file
                # has disappeared or another tool named it.
                target_name = known_name
            elif any(
                name != backup.name
                and entry.get("version_dir") == target_name
                and entry.get("status") in ("ok", "partial")
                and entry.get("sha256") != backup_sha
                for name, entry in state.items()
            ):
                # Same name, same minute, no distinct identifier.
                target_name = f"{target_name}_{backup_sha[:8]}"
                _log(f"Name already used by another backup, target version: {target_name}")
            result = _extract_backup(
                backup,
                backup_sha,
                versions_dir / target_name,
                temp_dir,
                hassio_tar,
                force=force,
                scope=scope,
                manifests_dir=manifests_dir,
                quarantine_dir=quarantine_dir,
                limits=limits,
            )
            state[backup.name] = _state_entry(
                backup=backup,
                backup_sha=backup_sha,
                target_name=target_name,
                meta=meta,
                status=result.status,
                extracted_paths=result.extracted_paths,
                missing_paths=result.missing_paths,
                error="",
                scope=result.scope,
                out_of_scope=result.out_of_scope,
                skipped=result.skipped,
            )
            _save_state(state_path, state)
            processed += 1

        except Exception as exc:
            failed += 1
            latest_failed = latest_failed or backup == backups[-1][0]
            _log(f"Extraction failed: {backup.name}: {exc}")
            previous = state.get(backup.name, {})
            if previous.get("status") in ("ok", "partial"):
                # It still describes the version that was archived, or its
                # retirement. Forgetting either would let it be made again.
                _log("Earlier extraction still valid, state unchanged.")
            else:
                state[backup.name] = _state_entry(
                    backup=backup,
                    backup_sha=backup_sha,
                    target_name=target_name,
                    meta=meta,
                    status="failed",
                    extracted_paths=[],
                    missing_paths=[],
                    error=str(exc),
                    scope=scope.name,
                )
                _save_state(state_path, state)
            if not continue_on_error:
                raise

    if latest_version_file:
        entry = state.get(backups[-1][0].name, {})
        version = str(entry.get("version_dir") or "")
        # A backup being rewritten, refused or not yet read has no version of
        # its present content: an earlier one is not presented as the latest.
        current = not latest_failed and backups[-1][0] not in unstable
        if current and entry.get("status") in ("ok", "partial") and (versions_dir / version).is_dir():
            atomic_write_text(latest_version_file, version + "\n")
        else:
            _log(f"WARNING: the most recent backup has no version: {backups[-1][0].name}")

    if not processed and not failed:
        _log("No new backups to process.")

    if failed:
        _log(f"Failed extractions: {failed}")

    return processed, failed, latest_failed


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="extract",
        description=(
            "Ingest Home Assistant encrypted backups into versioned "
            "immutable directories for ha-state-archive processing."
        ),
    )

    parser.add_argument(
        "--backup-dir",
        required=True,
        help="Directory containing Home Assistant .tar backup files.",
    )
    parser.add_argument(
        "--versions-dir",
        required=True,
        help="Output directory for extracted immutable version directories.",
    )
    parser.add_argument(
        "--temp-dir",
        required=True,
        help="Temporary directory used during atomic extraction.",
    )
    parser.add_argument(
        "--state",
        required=True,
        help="Path to the JSON state file tracking processed backups.",
    )
    parser.add_argument(
        "--hassio-tar",
        default=os.environ.get("HSA_HASSIO_TAR", ""),
        help=(
            "Path to a hassio-tar compatible binary used to decrypt backups. "
            "Can also be set via HSA_HASSIO_TAR. When omitted, encrypted backups "
            "are decrypted natively (requires ha-state-archive[decrypt])."
        ),
    )
    parser.add_argument(
        "--latest-only",
        action="store_true",
        help="Process only the most recent backup.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N most recent backups after filtering.",
    )
    parser.add_argument(
        "--since-date",
        default=None,
        help="Skip backups older than this date. Formats: YYYY-MM-DD or YYYY-MM-DD_HH-MM.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Re-extract even if the backup has already been processed. "
            "An existing version is moved to quarantine, never deleted."
        ),
    )
    parser.add_argument(
        "--restore-missing",
        action="store_true",
        help=(
            "Extract again processed backups whose version is no longer in the "
            "archive root (lost, quarantined or purged)."
        ),
    )
    scope_group = parser.add_mutually_exclusive_group()
    scope_group.add_argument(
        "--profile",
        choices=sorted(PROFILES),
        default=None,
        help=(
            "Archived file set. 'numbered' (default): fixed 00_* to 19_* layout. "
            "'standard': every YAML file Home Assistant may load, any layout."
        ),
    )
    scope_group.add_argument(
        "--scope",
        default=None,
        metavar="FILE",
        help="YAML file defining a custom scope with 'include' and 'exclude' globs.",
    )
    parser.add_argument(
        "--manifests-dir",
        default=None,
        help="Integrity manifests directory. Default: 'manifests' next to the state file.",
    )
    parser.add_argument(
        "--quarantine-dir",
        default=None,
        help="Where --force moves replaced versions. Default: <versions-dir>/_quarantine.",
    )
    parser.add_argument(
        "--stabilization-delay",
        type=int,
        default=0,
        metavar="SECONDS",
        help="Postpone backups whose size or date changes during this delay. Default: 0.",
    )
    for option, default, text in (
        ("--max-files", Limits.max_files, "Files and directories one backup may create."),
        ("--max-file-size", Limits.max_file_size // _MIB, "Largest archived file, in MiB."),
        ("--max-total-size", Limits.max_total_size // _MIB, "Largest version, in MiB."),
    ):
        parser.add_argument(
            option, type=int, default=default, metavar="N", help=f"{text} Default: {default}."
        )
    parser.add_argument(
        "--latest-version-file",
        metavar="FILE",
        help=(
            "Write the name of the version made from the most recent backup. The file is "
            "removed first, and stays absent when that backup has no version."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List candidates without performing any extraction.",
    )
    parser.add_argument(
        "--stop-on-error",
        action="store_true",
        help="Stop on first extraction failure. By default errors are logged and skipped.",
    )

    args = parser.parse_args(argv)

    _load_password_file()

    try:
        since_date = _parse_date_arg(args.since_date)
        scope = load_scope(Path(args.scope)) if args.scope else PROFILES[args.profile or "numbered"]
    except (ValueError, ScopeError) as exc:
        _fail(str(exc))
        return EXIT_FATAL  # unreachable, satisfies type checker

    state_path = Path(args.state)
    try:
        with _exclusive_run(state_path):
            _, failed, latest_failed = _process(
                backup_dir=Path(args.backup_dir),
                versions_dir=Path(args.versions_dir),
                temp_dir=Path(args.temp_dir),
                state_path=state_path,
                hassio_tar=Path(args.hassio_tar) if args.hassio_tar else None,
                latest_only=args.latest_only,
                limit=args.limit,
                since_date=since_date,
                force=args.force,
                dry_run=args.dry_run,
                continue_on_error=not args.stop_on_error,
                scope=scope,
                manifests_dir=Path(args.manifests_dir) if args.manifests_dir else None,
                quarantine_dir=Path(args.quarantine_dir) if args.quarantine_dir else None,
                restore_missing=args.restore_missing,
                stabilization_delay=args.stabilization_delay,
                latest_version_file=(
                    Path(args.latest_version_file) if args.latest_version_file else None
                ),
                limits=Limits(
                    args.max_files, args.max_file_size * _MIB, args.max_total_size * _MIB
                ),
            )
    except BusyError as exc:
        _log(f"Nothing done: {exc}")
        return EXIT_BUSY
    except Exception as exc:
        _log(f"FATAL: {exc}")
        return EXIT_FATAL

    if latest_failed:
        return EXIT_BACKUP_FAILED
    return EXIT_OLDER_BACKUP_FAILED if failed else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
