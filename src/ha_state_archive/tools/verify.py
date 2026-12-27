#!/usr/bin/env python3
"""
verify.py -- integrity check of archived versions.

Compares every archived version with the manifest written when it was
extracted. A manifest proves that a version is what the backup contained; one
recorded later (`--record-missing`) only proves that nothing changed since.

Read-only: neither the versions nor the existing manifests are ever modified.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ha_state_archive.common.files import (
    index_tree,
    list_versions,
    load_manifest,
    manifest_path,
    write_manifest,
)

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_ALTERED = 4
EXIT_UNVERIFIED = 5


def compare(expected: dict[str, dict], actual: dict[str, dict]) -> list[str]:
    changes = [f"missing: {name}" for name in expected if name not in actual]
    changes += [f"unexpected: {name}" for name in actual if name not in expected]
    changes += [
        f"modified: {name}" for name in expected
        if name in actual and expected[name] != actual[name]
    ]
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ha-state-verify",
        description="Verify archived versions against their integrity manifests.",
        epilog=(
            "Exit codes: 0 all verified, 1 invalid input, 4 at least one version altered, "
            "5 at least one version without manifest, or no version at all."
        ),
    )
    parser.add_argument("--versions-dir", required=True, type=Path)
    parser.add_argument("--manifests-dir", required=True, type=Path)
    parser.add_argument(
        "--quarantine-dir", type=Path, help="Defaults to <versions-dir>/_quarantine."
    )
    parser.add_argument(
        "--record-missing",
        action="store_true",
        help="Record a manifest for versions that have none (e.g. archived before 0.10).",
    )
    args = parser.parse_args(argv)

    if not args.versions_dir.is_dir():
        print(f"ERROR: not a directory: {args.versions_dir}", file=sys.stderr)
        return EXIT_INVALID

    verified = altered = unverified = 0
    for version in list_versions(args.versions_dir):
        try:
            manifest = load_manifest(args.manifests_dir, version.name)
        except (OSError, ValueError) as exc:
            # Never overwritten: a damaged manifest is evidence to look at.
            altered += 1
            print(f"ALTERED     {version.name}: unusable manifest ({type(exc).__name__})")
            continue
        actual = index_tree(version)
        if manifest is None:
            if args.record_missing:
                write_manifest(
                    args.manifests_dir, version.name, actual, origin="recorded-after-extraction"
                )
                verified += 1
                print(f"RECORDED    {version.name}")
            else:
                unverified += 1
                print(f"UNVERIFIED  {version.name}: {manifest_path(args.manifests_dir, version.name)} is absent")
            continue
        changes = compare(manifest["files"], actual)
        if changes:
            altered += 1
            print(f"ALTERED     {version.name}")
            for change in changes[:20]:
                print(f"              {change}")
            if len(changes) > 20:
                print(f"              ... and {len(changes) - 20} more")
        else:
            verified += 1
            print(f"OK          {version.name} ({len(actual)} files)")

    present = {path.name for path in list_versions(args.versions_dir)}
    quarantine = args.quarantine_dir or args.versions_dir / "_quarantine"
    present |= {path.name for path in quarantine.glob("*/*")}
    absent = sorted(
        path.stem for path in args.manifests_dir.glob("[0-9]*.json") if path.stem not in present
    )
    for name in absent:
        print(f"ABSENT      {name}: neither in the archive nor in quarantine (purged, or lost)")

    print(
        f"{verified} verified, {altered} altered, {unverified} without manifest, "
        f"{len(absent)} absent"
    )
    if altered:
        return EXIT_ALTERED
    # An empty archive proves nothing.
    return EXIT_UNVERIFIED if unverified or not verified else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
