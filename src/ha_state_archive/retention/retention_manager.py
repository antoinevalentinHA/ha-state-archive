#!/usr/bin/env python3
"""
retention_manager.py — Home Assistant state archive retention manager.

Design goals:
- dry-run by default;
- asymmetric retention;
- quarantine-before-purge;
- explicit blast-radius control;
- traceable Markdown reports.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from ha_state_archive.common.files import atomic_write_text, load_manifest, move_to_quarantine


__version__ = "1.2.0"

# Exit codes. A move that failed must not look like a success to a scheduler.
EXIT_OK = 0
EXIT_INVALID = 1
EXIT_MOVE_ERROR = 2
# Done, but some versions were set aside: see the report.
EXIT_SET_ASIDE = 3

# Entries created by NAS systems and filesystems, never archived artifacts.
_IGNORED_PREFIXES = (".", "@", "#")
_IGNORED_NAMES = {"_quarantine", "lost+found", "$RECYCLE.BIN", "System Volume Information"}

DECISION_KEEP_MAJOR = "KEEP_MAJOR"
DECISION_KEEP_CRITICAL = "KEEP_CRITICAL"
DECISION_KEEP_AUTOMATIC_RECENT = "KEEP_AUTOMATIC_RECENT"
DECISION_QUARANTINE_AUTOMATIC_OLD = "QUARANTINE_AUTOMATIC_OLD"
DECISION_KEEP_RECENT = "KEEP_RECENT"
DECISION_KEEP_DAILY = "KEEP_DAILY"
DECISION_KEEP_WEEKLY = "KEEP_WEEKLY"
DECISION_CANDIDATE_DELETE = "CANDIDATE_DELETE"


SET_ASIDE_REASONS = ("uncertain_date_kept", "unusable_version_kept")


class PolicyError(ValueError):
    """The retention policy cannot be applied safely."""


def load_policy(policy_path: Path) -> dict:
    try:
        with policy_path.open("r", encoding="utf-8") as f:
            policy = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PolicyError(f"cannot read policy {policy_path}: {exc}") from exc
    if not isinstance(policy, dict):
        raise PolicyError(f"policy is empty or not a mapping: {policy_path}")
    errors = validate_policy(policy)
    if errors:
        raise PolicyError(f"invalid policy {policy_path}: {'; '.join(errors)}")
    return policy


def validate_policy(policy: dict) -> list[str]:
    """A mistyped value must stop the run, not silently change decisions."""
    errors = []

    def is_count(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    for key in ("protected_name_prefixes", "critical_name_patterns", "automatic_backup_prefixes"):
        value = policy.get(key, [])
        # An empty string matches every name.
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            errors.append(f"{key} must be a list of non-empty strings")
        elif not all(_comparable(v).strip("_") for v in value):
            errors.append(f"{key} must contain letters or digits")
    if not is_count(policy.get("automatic_backup_keep_count", 10)):
        errors.append("automatic_backup_keep_count must be a non-negative integer")
    retention = policy.get("retention")
    if not isinstance(retention, dict):
        errors.append("retention must be a mapping")
    else:
        for key in ("keep_all_days", "keep_daily_days", "keep_weekly_days"):
            if not is_count(retention.get(key)):
                errors.append(f"retention.{key} must be a non-negative integer")
    for key in ("quarantine_only_automatic_backups", "quarantine_candidate_delete"):
        if not isinstance(policy.get(key, False), bool):
            errors.append(f"{key} must be true or false")
    quarantine = policy.get("quarantine_dir", "_quarantine")
    if not isinstance(quarantine, str) or not quarantine.strip():
        errors.append("quarantine_dir must be a non-empty path")
    return errors


_VERSION_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}_(.+)$")


def extract_logical_name(name: str) -> str:
    """Extract the logical label from a versioned directory name.

    Expected format produced by the ingestion layer:
        YYYY-MM-DD_HH-MM_<label>_<id>

    Where:
        parts[0] = date        (YYYY-MM-DD)
        parts[1] = time        (HH-MM)
        parts[2:-1] = label    (one or more segments)
        parts[-1] = identifier (backup id or short hash)

    A name with neither date nor time is returned unchanged, with a warning:
    classification then relies on the full name.
    """
    match = _VERSION_NAME_RE.match(name)
    if match:
        parts = match.group(1).split("_")
        # Without identifier, a one-word label is all there is.
        return "_".join(parts[:-1]) if len(parts) > 1 else parts[0]

    print(
        f"[retention_manager] WARNING: directory name does not match expected "
        f"format YYYY-MM-DD_HH-MM_<label>_<id>: {name!r}. "
        f"Falling back to full name for classification.",
        file=sys.stderr,
    )
    return name


def extract_date(path: Path) -> tuple[datetime, str]:
    name = path.name

    # The time matters: several versions of the same day must be ordered.
    match = re.match(r"(20\d{2})-(\d{2})-(\d{2})_(\d{2})-(\d{2})(?:_|$)", name)
    if match:
        try:
            return datetime(*map(int, match.groups())), "name"
        except ValueError:
            pass

    patterns = [
        r"(20\d{2})-(\d{2})-(\d{2})",
        r"(20\d{2})(\d{2})(\d{2})",
    ]

    for pattern in patterns:
        match = re.search(pattern, name)

        if not match:
            continue

        try:
            year, month, day = map(int, match.groups())
            return datetime(year, month, day), "name"
        except ValueError:
            continue

    return datetime.fromtimestamp(path.stat().st_mtime), "mtime"


def _comparable(text: str) -> str:
    """Ingestion replaces spaces and punctuation in names by `_`. Protection
    rules are compared the same way, whichever way they are written."""
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._-]", "_", text))


def unused_rules(names: list[str], policy: dict) -> list[str]:
    """Rules that match no version: possibly a typing mistake."""
    checks = {
        "protected_name_prefixes": is_protected_by_prefix,
        "critical_name_patterns": is_critical_by_name,
        "automatic_backup_prefixes": is_automatic_backup,
    }
    return [
        f"{key}: {rule!r}"
        for key, matches in checks.items()
        for rule in policy.get(key, [])
        if names and not any(matches(name, [rule]) for name in names)
    ]


def is_protected_by_prefix(name: str, prefixes: list[str]) -> bool:
    # When in doubt, protect: a version archived without identifier is also
    # compared with its whole label.
    match = _VERSION_NAME_RE.match(name)
    labels = {extract_logical_name(name), match.group(1) if match else name}

    return any(
        _comparable(label).startswith(_comparable(prefix))
        for label in labels
        for prefix in prefixes
    )


def is_critical_by_name(name: str, patterns: list[str]) -> bool:
    lowered = _comparable(name).lower()

    return any(_comparable(pattern).lower() in lowered for pattern in patterns)


def is_automatic_backup(name: str, prefixes: list[str]) -> bool:
    logical_name = extract_logical_name(name)

    return any(logical_name.startswith(prefix) for prefix in prefixes)


def scan_artifacts(root: Path) -> list[Path]:
    if not root.exists():
        return []

    return sorted(
        [
            p for p in root.iterdir()
            if (p.is_file() or p.is_dir())
            and not p.name.startswith(_IGNORED_PREFIXES)
            and p.name not in _IGNORED_NAMES
        ],
        key=lambda p: p.name.lower(),
    )


def is_usable(path: Path, manifests_dir: Path | None = None) -> bool:
    """Whether a version can restore something.

    It must hold a configuration.yaml and, when it has a manifest, the files of
    the manifest with their size. Contents are checked by `ha-state-verify`.
    """
    try:
        if not path.is_dir():
            return path.stat().st_size > 0
        if not (path / "configuration.yaml").stat().st_size:
            return False
        manifest = load_manifest(manifests_dir, path.name) if manifests_dir else None
        return manifest is None or all(
            (path / name).lstat().st_size == entry["size"]
            for name, entry in manifest["files"].items()
            if "size" in entry
        )
    except (OSError, ValueError, TypeError):
        return False


def classify_artifacts(
    artifacts: list[Path], policy: dict, unusable: frozenset[Path] = frozenset()
) -> list[dict]:
    now = datetime.now()

    protected_prefixes = policy.get("protected_name_prefixes", [])
    critical_patterns = policy.get("critical_name_patterns", [])
    automatic_prefixes = policy.get("automatic_backup_prefixes", [])
    automatic_keep_count = policy.get("automatic_backup_keep_count", 10)

    keep_all_days = policy["retention"]["keep_all_days"]
    keep_daily_days = policy["retention"]["keep_daily_days"]
    keep_weekly_days = policy["retention"]["keep_weekly_days"]

    protected = []
    critical = []
    automatic = []
    temporal_candidates = []

    for artifact in artifacts:
        artifact_date, date_source = extract_date(artifact)
        name = artifact.name

        if is_protected_by_prefix(name, protected_prefixes):
            protected.append(
                {
                    "path": artifact,
                    "date": artifact_date,
                    "date_source": date_source,
                    "decision": DECISION_KEEP_MAJOR,
                    "reason": "protected_major_release",
                }
            )
            continue

        if is_critical_by_name(name, critical_patterns):
            critical.append(
                {
                    "path": artifact,
                    "date": artifact_date,
                    "date_source": date_source,
                    "decision": DECISION_KEEP_CRITICAL,
                    "reason": "critical_artifact_name",
                }
            )
            continue

        # A move must rest on established facts. A date read from the
        # filesystem changes with every copy, and a version that restores
        # nothing must not take the place of a sound one: both are kept,
        # reported, and count for nothing.
        automatic_name = is_automatic_backup(name, automatic_prefixes)
        doubt = (
            "unusable_version_kept" if artifact in unusable
            else "uncertain_date_kept" if automatic_name and date_source != "name"
            else None
        )
        if doubt:
            protected.append(
                {
                    "path": artifact,
                    "date": artifact_date,
                    "date_source": date_source,
                    "decision": (
                        DECISION_KEEP_AUTOMATIC_RECENT
                        if automatic_name
                        else DECISION_KEEP_RECENT
                    ),
                    "reason": doubt,
                }
            )
            continue

        if automatic_name:
            automatic.append(
                {
                    "path": artifact,
                    "date": artifact_date,
                    "date_source": date_source,
                }
            )
            continue

        temporal_candidates.append(
            {
                "path": artifact,
                "date": artifact_date,
                "date_source": date_source,
            }
        )

    results = protected + critical

    automatic.sort(key=lambda x: x["date"], reverse=True)

    for index, item in enumerate(automatic):
        if index < automatic_keep_count:
            decision = DECISION_KEEP_AUTOMATIC_RECENT
            reason = f"top_{automatic_keep_count}_recent"
        else:
            decision = DECISION_QUARANTINE_AUTOMATIC_OLD
            reason = f"outside_top_{automatic_keep_count}_quarantine"

        results.append(
            {
                "path": item["path"],
                "date": item["date"],
                "date_source": item["date_source"],
                "decision": decision,
                "reason": reason,
            }
        )

    daily_kept = set()
    weekly_kept = set()

    # Dated versions first: an uncertain one never takes their daily slot.
    temporal_candidates.sort(
        key=lambda x: (x["date_source"] == "name", x["date"]), reverse=True
    )

    for item in temporal_candidates:
        age = now - item["date"]
        day_key = item["date"].date().isoformat()
        iso_year, iso_week, _ = item["date"].isocalendar()
        week_key = f"{iso_year}-W{iso_week:02d}"

        if age <= timedelta(days=keep_all_days):
            decision = DECISION_KEEP_RECENT
            reason = "recent_keep_all_period"

        elif age <= timedelta(days=keep_daily_days) and day_key not in daily_kept:
            decision = DECISION_KEEP_DAILY
            reason = "daily_retention"

            daily_kept.add(day_key)

        elif age <= timedelta(days=keep_weekly_days) and week_key not in weekly_kept:
            decision = DECISION_KEEP_WEEKLY
            reason = "weekly_retention"

            weekly_kept.add(week_key)

        else:
            decision = DECISION_CANDIDATE_DELETE
            reason = "outside_retention_policy"

        results.append(
            {
                "path": item["path"],
                "date": item["date"],
                "date_source": item["date_source"],
                "decision": decision,
                "reason": reason,
            }
        )

    results.sort(key=lambda x: (x["date"], x["path"].name), reverse=True)

    # Backups may have stopped months ago: whatever the policy, the last known
    # state of the installation stays in the archive.
    sound = [item for item in results if item["reason"] not in SET_ASIDE_REASONS]
    if sound and sound[0]["decision"] in (
        DECISION_QUARANTINE_AUTOMATIC_OLD, DECISION_CANDIDATE_DELETE,
    ):
        sound[0].update(decision=DECISION_KEEP_RECENT, reason="most_recent_version")

    return results


def quarantine_artifacts(
    results: list[dict],
    quarantine_dir: Path,
    quarantine_only_automatic: bool,
    quarantine_candidate_delete: bool,
    apply_mode: bool,
) -> list[dict]:
    today_dir = datetime.now().strftime("%Y-%m-%d")

    eligible_decisions = {DECISION_QUARANTINE_AUTOMATIC_OLD}

    if quarantine_candidate_delete is True:
        eligible_decisions.add(DECISION_CANDIDATE_DELETE)

    for item in results:
        item["move_planned"] = False
        item["move_target"] = None
        item["move_done"] = False
        item["move_error"] = None

        decision = item["decision"]

        if decision not in eligible_decisions:
            continue

        if item["date_source"] != "name":
            item["reason"] = "uncertain_date_kept"
            continue

        if decision == DECISION_QUARANTINE_AUTOMATIC_OLD and quarantine_only_automatic is not True:
            item["move_error"] = "quarantine_only_automatic_backups_must_be_true"
            continue

        if decision == DECISION_CANDIDATE_DELETE and quarantine_candidate_delete is not True:
            item["move_error"] = "quarantine_candidate_delete_must_be_true"
            continue

        target_dir = quarantine_dir / today_dir
        target_path = target_dir / item["path"].name

        item["move_planned"] = True
        item["move_target"] = str(target_path)

        if not apply_mode:
            continue

        try:
            item["move_target"] = str(
                move_to_quarantine(item["path"], quarantine_dir, today_dir)
            )
            item["move_done"] = True
        except Exception as exc:
            item["move_error"] = str(exc)

    return results


def write_report(
    results: list[dict],
    report_path: Path,
    apply_mode: bool,
    quarantine_dir: Path,
    quarantine_only_automatic: bool,
    quarantine_candidate_delete: bool,
    in_progress: bool = False,
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode_label = "apply" if apply_mode else "dry-run"
    if in_progress:
        mode_label += " (in progress: the moves below were about to start)"

    lines = [
        "# Retention report",
        "",
        f"- Generated at: `{now}`",
        f"- Script version: `{__version__}`",
        f"- Mode: `{mode_label}`",
        f"- Quarantine: `{quarantine_dir}`",
        f"- Quarantine only automatic backups: `{quarantine_only_automatic}`",
        f"- Quarantine candidate delete: `{quarantine_candidate_delete}`",
        "- Scan mode: `flat`",
        "",
        "## Summary",
        "",
    ]

    counts = {}

    for item in results:
        counts[item["decision"]] = counts.get(item["decision"], 0) + 1

    for decision, count in sorted(counts.items()):
        lines.append(f"- `{decision}`: {count}")

    moves_planned = sum(1 for r in results if r.get("move_planned"))
    moves_done = sum(1 for r in results if r.get("move_done"))
    moves_error = sum(1 for r in results if r.get("move_error"))

    lines.extend(
        [
            "",
            "## Quarantine",
            "",
            f"- Planned moves: {moves_planned}",
            f"- Completed moves: {moves_done}",
            f"- Move errors: {moves_error}",
            "",
            "## Details",
            "",
            "| Decision | Date | Date source | Name | Reason | Move |",
            "|---|---:|---|---|---|---|",
        ]
    )

    for item in results:
        if item.get("move_done"):
            move_label = f"→ `{item['move_target']}`"
        elif item.get("move_error"):
            move_label = f"error: `{item['move_error']}`"
        elif item.get("move_planned"):
            move_label = f"planned: `{item['move_target']}`"
        else:
            move_label = "—"

        lines.append(
            f"| `{item['decision']}` | "
            f"{item['date'].strftime('%Y-%m-%d')} | "
            f"`{item['date_source']}` | "
            f"`{item['path'].name}` | "
            f"`{item['reason']}` | "
            f"{move_label} |"
        )

    atomic_write_text(report_path, "\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Home Assistant state archive retention manager."
    )

    parser.add_argument(
        "--root",
        required=True,
        help="Directory to analyze.",
    )

    parser.add_argument(
        "--policy",
        required=True,
        help="Retention policy YAML file.",
    )

    parser.add_argument(
        "--report",
        required=True,
        help="Markdown report to produce.",
    )

    parser.add_argument(
        "--manifests-dir",
        default=None,
        help="Integrity manifests, to set incomplete versions aside.",
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply quarantine moves. Without this flag, strict dry-run mode is used.",
    )

    args = parser.parse_args(argv)

    root = Path(args.root)
    policy_path = Path(args.policy)
    report_path = Path(args.report)

    try:
        policy = load_policy(policy_path)
        if not root.is_dir():
            raise PolicyError(f"--root is not a directory: {root}")
        quarantine_dir = Path(policy.get("quarantine_dir", "_quarantine"))
        if not quarantine_dir.is_absolute():
            quarantine_dir = root / quarantine_dir
        if root.resolve().is_relative_to(quarantine_dir.resolve()):
            raise PolicyError("quarantine_dir must not be the archive root nor contain it")
    except PolicyError as exc:
        print(f"[retention_manager] ERROR: {exc}", file=sys.stderr)
        return EXIT_INVALID

    quarantine_only_automatic = policy.get(
        "quarantine_only_automatic_backups",
        True,
    )

    quarantine_candidate_delete = policy.get(
        "quarantine_candidate_delete",
        False,
    )

    artifacts = scan_artifacts(root)

    artifacts = [
        a for a in artifacts
        if a.resolve() != quarantine_dir.resolve()
    ]

    manifests_dir = Path(args.manifests_dir) if args.manifests_dir else None
    unusable = frozenset(a for a in artifacts if not is_usable(a, manifests_dir))
    results = classify_artifacts(artifacts, policy, unusable)

    for rule in unused_rules([a.name for a in artifacts], policy):
        print(f"[retention_manager] NOTE: rule matches no version: {rule}", file=sys.stderr)

    settings = {
        "quarantine_dir": quarantine_dir,
        "quarantine_only_automatic": quarantine_only_automatic,
        "quarantine_candidate_delete": quarantine_candidate_delete,
    }

    try:
        if args.apply:
            # No trace, no action: the plan is on disk before the first move.
            planned = quarantine_artifacts(results, apply_mode=False, **settings)
            write_report(planned, report_path, apply_mode=True, in_progress=True, **settings)

        results = quarantine_artifacts(results, apply_mode=args.apply, **settings)
        write_report(results, report_path, apply_mode=args.apply, **settings)
    except OSError as exc:
        print(f"[retention_manager] ERROR: cannot write report: {exc}", file=sys.stderr)
        return EXIT_INVALID

    errors = [item for item in results if item.get("move_error")]
    for item in errors:
        print(
            f"[retention_manager] ERROR: {item['path'].name}: {item['move_error']}",
            file=sys.stderr,
        )
    set_aside = [item for item in results if item["reason"] in SET_ASIDE_REASONS]
    for item in set_aside:
        print(
            f"[retention_manager] WARNING: {item['path'].name}: {item['reason']}",
            file=sys.stderr,
        )
    if errors:
        return EXIT_MOVE_ERROR
    return EXIT_SET_ASIDE if set_aside else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
