"""
backup_reader.py -- read-only access to Home Assistant backup archives.

A Home Assistant backup is an outer, uncompressed tar holding a clear-text
`backup.json` and one inner tar per component. The configuration lives in
`homeassistant.tar[.gz]`, which is encrypted (SecureTar v1, v2 or v3) when the
backup is protected.

Two interchangeable decryption backends are supported:

- external: a `hassio-tar` compatible binary (stdin -> stdout filter);
- native:   the `securetar` library maintained by the Home Assistant project
            (`pip install ha-state-archive[decrypt]`).

Unprotected backups need neither. No shell is involved, nothing is written to
the backup directory, and the inner stream is always consumed to its end so
that truncation and corruption are detected before a version is committed.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import IO

GZIP_MAGIC = b"\x1f\x8b"
_INNER_NAMES = ("homeassistant.tar.gz", "homeassistant.tar")
_CHUNK = 1024 * 1024
_METADATA_MAX_BYTES = 16 * 1024 * 1024


class BackupReadError(RuntimeError):
    """The backup cannot be read, decrypted or verified."""


def normalize_member_name(name: str) -> str:
    """`./data/x` and `data/x` name the same member. Dotfiles are preserved."""
    while name.startswith("./"):
        name = name[2:]
    return name.rstrip("/")


def read_backup_json(backup: Path) -> dict:
    """Return the clear-text `backup.json`, or {} when absent or unreadable.

    An unreadable archive is not reported here: extraction fails on it
    explicitly, and one damaged file must not prevent the others from
    being listed.
    """
    try:
        with tarfile.open(backup, "r:") as outer:
            for member in outer:
                if normalize_member_name(member.name) != "backup.json":
                    continue
                handle = outer.extractfile(member)
                if handle is None or member.size > _METADATA_MAX_BYTES:
                    return {}
                data = json.loads(handle.read())
                return data if isinstance(data, dict) else {}
    except (tarfile.TarError, OSError, ValueError, EOFError):
        return {}
    return {}


@contextmanager
def _inner_member(backup: Path) -> Iterator[tuple[str, IO[bytes]]]:
    with tarfile.open(backup, "r:") as outer:
        for member in outer:
            if normalize_member_name(member.name) in _INNER_NAMES and member.isreg():
                handle = outer.extractfile(member)
                assert handle is not None
                if backup.stat().st_size < member.offset_data + member.size:
                    raise BackupReadError("backup file is truncated")
                yield member.name, handle
                return
    raise BackupReadError(
        "homeassistant.tar[.gz] not found: this backup does not contain "
        "the Home Assistant configuration"
    )


def native_backend_available() -> bool:
    try:
        import securetar  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def _decrypt_external(source: IO[bytes], binary: Path) -> Iterator[IO[bytes]]:
    """Pipe the encrypted member through a hassio-tar compatible filter."""
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            [str(binary)],
            env=os.environ.copy(),  # carries HASSIO_PASSWORD, never argv
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
        )
        assert process.stdin is not None and process.stdout is not None
        feed_errors: list[BaseException] = []

        def feed() -> None:
            try:
                shutil.copyfileobj(source, process.stdin, _CHUNK)
            except BrokenPipeError:
                pass  # the exit code of the binary tells the story
            except BaseException as exc:  # noqa: BLE001 - re-raised by the reader
                feed_errors.append(exc)
            finally:
                try:
                    process.stdin.close()
                except BrokenPipeError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        failure: BaseException | None = None
        try:
            yield process.stdout
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            failure = exc
            process.kill()
        finally:
            process.stdout.close()
            feeder.join()
            returncode = process.wait()

        errors.seek(0)
        detail = errors.read(2000).decode("utf-8", "replace").strip()
        if failure is not None:
            if detail and isinstance(failure, Exception):
                raise BackupReadError(f"{failure} (hassio-tar: {detail})") from failure
            raise failure
        if feed_errors:
            raise BackupReadError(f"reading backup failed: {feed_errors[0]}")
        if returncode != 0:
            raise BackupReadError(f"hassio-tar exited with {returncode}: {detail}")


@contextmanager
def _decrypt_native(backup: Path, member_name: str) -> Iterator[IO[bytes]]:
    """Decrypt with securetar, the library Home Assistant itself uses."""
    try:
        import securetar
    except ImportError as exc:
        raise BackupReadError(
            "this backup is encrypted and no decryption backend is available: "
            "install 'ha-state-archive[decrypt]' or provide --hassio-tar"
        ) from exc

    password = os.environ["HASSIO_PASSWORD"]
    try:
        with securetar.SecureTarArchive(backup, "r", password=password) as archive:
            for member in archive.tar:
                if member.name == member_name:
                    with archive.extract_tar(member) as stream:
                        yield stream
                    return
    except securetar.InvalidPasswordError as exc:
        raise BackupReadError("wrong backup password") from exc
    except (securetar.SecureTarError, ValueError) as exc:
        raise BackupReadError(
            f"decryption failed (wrong password or damaged backup): {exc}"
        ) from exc


class _Raw(io.RawIOBase):
    """Adapt a minimal `.read(n)` object to a buffered stream."""

    def __init__(self, source) -> None:
        self._source = source
        self._pending = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if not self._pending:
            self._pending = self._source.read(max(len(buffer), 64 * 1024)) or b""
        count = min(len(buffer), len(self._pending))
        buffer[:count] = self._pending[:count]
        self._pending = self._pending[count:]
        return count


@contextmanager
def open_config_tar(backup: Path, hassio_tar: Path | None) -> Iterator[tarfile.TarFile]:
    """Yield the decrypted configuration tar, in sequential (stream) mode.

    On normal exit the stream has been read to its last byte: the gzip
    checksum, the SecureTar v3 authentication tags and the exit code of the
    external binary have all been verified.
    """
    with _inner_member(backup) as (member_name, member):
        head = member.read(512)
        member.seek(0)
        clear = head.startswith(GZIP_MAGIC) or head[257:262] == b"ustar"

        if clear:
            source = _nullcontext(member)
        else:
            if not os.environ.get("HASSIO_PASSWORD"):
                raise BackupReadError("backup is encrypted and HASSIO_PASSWORD is not set")
            if hassio_tar is not None:
                source = _decrypt_external(member, hassio_tar)
            else:
                source = _decrypt_native(backup, member_name)

        try:
            with source as raw:
                buffered = io.BufferedReader(_Raw(raw), _CHUNK)
                stream: IO[bytes] = buffered
                if buffered.peek(2)[:2] == GZIP_MAGIC:
                    stream = gzip.GzipFile(fileobj=buffered, mode="rb")
                with tarfile.open(fileobj=stream, mode="r|") as inner:
                    yield inner
                _drain(stream)
                _drain(buffered)
        except (tarfile.TarError, zlib.error, EOFError, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno is not None:
                raise  # local filesystem problem, not a damaged backup
            raise BackupReadError(f"backup is damaged or cannot be decrypted: {exc}") from exc


@contextmanager
def _nullcontext(value: IO[bytes]) -> Iterator[IO[bytes]]:
    yield value


def _drain(stream: IO[bytes]) -> None:
    """Consume the padding after the tar. Anything but zeros is damage."""
    while chunk := stream.read(_CHUNK):
        if chunk.strip(b"\0"):
            raise BackupReadError("backup is damaged: unexpected data after the archive end")


def safe_parts(name: str) -> tuple[str, ...] | None:
    """Split a member name, or None when it could escape the target directory."""
    path = PurePosixPath(normalize_member_name(name))
    if path.is_absolute() or not path.parts or ".." in path.parts or "\0" in name:
        return None
    return path.parts
