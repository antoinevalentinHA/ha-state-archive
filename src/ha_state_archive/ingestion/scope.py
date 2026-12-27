"""
scope.py -- which files of a backup become part of an archived version.

A scope is a pure function of a path relative to the Home Assistant
configuration directory. Built-in profiles:

- numbered: the historical fixed list (configuration.yaml, recorder.yaml,
            utility_meter.yaml, `00_*` to `19_*` directories). Default, kept
            for compatibility with existing archives.
- standard: every YAML file Home Assistant may load, whatever the layout,
            plus templates, Python scripts and the Home Assistant version.

DENIED applies to every profile and to custom scopes. It cannot be lifted:
those files hold credentials and must stay in the encrypted backup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

ENTITY_REGISTRY = ".storage/core.entity_registry"

NUMBERED_PATHS = (
    "configuration.yaml",
    "recorder.yaml",
    "utility_meter.yaml",
    # Minimal registry required by the audit engine.
    ENTITY_REGISTRY,
    "00_documentation",
    "01_customize",
    "02_groups",
    "03_input_numbers",
    "04_input_texts",
    "05_input_booleans",
    "06_input_selects",
    "07_input_datetimes",
    "08_timers",
    "09_counters",
    "10_scripts",
    "11_automations",
    "12_template_sensors",
    "13_sensor_platforms",
    "14_mqtt_sensors",
    "15_mqtt_binary_sensors",
    "16_template_alarm_panels",
    "17_zones",
    "18_lovelace",
    "19_button_card_templates",
)

STANDARD_INCLUDE = (
    "**/*.yaml",
    "**/*.yml",
    "**/*.jinja",
    "**/*.jinja2",
    "**/*.j2",
    "python_scripts/**/*.py",
    ".HA_VERSION",
    ENTITY_REGISTRY,
)

# Third-party payloads and files that commonly embed credentials in clear text
# (Zigbee network key, camera URLs, Wi-Fi and API keys). A custom scope may
# include them deliberately.
STANDARD_EXCLUDE = (
    "custom_components/**",
    "www/**",
    "deps/**",
    "tts/**",
    "media/**",
    "backups/**",
    "**/node_modules/**",
    "esphome/**",
    "**/zigbee2mqtt*/**",
    "**/go2rtc*.y*ml",
    "**/frigate*.y*ml",
    "**/frigate*/**",
    "known_devices.yaml",
    "ip_bans.yaml",
)

# Compared without regard to case, at any level: copies such as
# `old/.storage/` or `Secrets.yaml.bak` hold the same credentials.
DENIED = (
    "**/secret.*",
    "**/secrets.*",
    "**/secrets_*",
    "**/secrets-*",
    "**/secrets/**",
    "**/*secret*.y*ml*",
    "**/password*.y*ml*",
    "**/credential*.y*ml*",
    "**/.storage*/**",
    "**/.cloud*/**",
    "**/.HA_RESTORE",
    "**/.ssh/**",
    "**/.git/**",
    "**/.env*",
    "**/id_rsa*",
    "**/id_dsa*",
    "**/id_ecdsa*",
    "**/id_ed25519*",
    "**/*.pem",
    "**/*.key",
    "**/*.p12",
    "**/*.pfx",
    "**/SERVICE_ACCOUNT.json",
    "**/*.db",
    "**/*.db-shm",
    "**/*.db-wal",
)
_DENIED_EXCEPTIONS = frozenset({ENTITY_REGISTRY})


def _compile(patterns, flags: int = 0) -> re.Pattern[str]:
    """Translate globs. `**` crosses directories, `*` and `?` do not."""
    parts = []
    for pattern in patterns:
        regex = ""
        i = 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                regex += "(?:.*/)?"
                i += 3
            elif pattern.startswith("**", i):
                regex += ".*"
                i += 2
            elif pattern[i] == "*":
                regex += "[^/]*"
                i += 1
            elif pattern[i] == "?":
                regex += "[^/]"
                i += 1
            else:
                regex += re.escape(pattern[i])
                i += 1
        parts.append(regex)
    # An empty pattern list must match nothing.
    return re.compile("(?:" + "|".join(parts) + r")\Z" if parts else r"(?!)", re.DOTALL | flags)


_DENIED_RE = _compile(DENIED, re.IGNORECASE)


def is_denied(path: str) -> bool:
    return path not in _DENIED_EXCEPTIONS and bool(_DENIED_RE.match(path))


class ScopeError(ValueError):
    """Invalid custom scope file."""


@dataclass(frozen=True)
class Scope:
    name: str
    include: tuple[str, ...]
    exclude: tuple[str, ...] = ()
    # Fixed paths whose absence is worth recording (numbered profile only).
    expected: tuple[str, ...] = ()
    _include_re: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _exclude_re: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_include_re", _compile(self.include))
        object.__setattr__(self, "_exclude_re", _compile(self.exclude, re.IGNORECASE))

    def selects(self, path: str) -> bool:
        if is_denied(path):
            return False
        # The registry and the root file are required by every consumer.
        if path in (ENTITY_REGISTRY, "configuration.yaml"):
            return True
        return bool(self._include_re.match(path)) and not self._exclude_re.match(path)

    def keeps_directory(self, path: str) -> bool:
        """Empty directories matter: they may be `!include_dir_*` targets."""
        if self.expected:
            return self.selects(path + "/_")
        probe = path + "/_.yaml"
        return not path.startswith(".") and self.selects(probe)


NUMBERED = Scope(
    "numbered",
    include=tuple(p for path in NUMBERED_PATHS for p in (path, path + "/**")),
    expected=NUMBERED_PATHS,
)
STANDARD = Scope("standard", include=STANDARD_INCLUDE, exclude=STANDARD_EXCLUDE)
PROFILES = {scope.name: scope for scope in (NUMBERED, STANDARD)}


def load_scope(path: Path) -> Scope:
    """Load a custom scope: `include` (required) and `exclude` glob lists."""
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ScopeError(f"cannot read scope file {path}: {exc}") from exc
    if not isinstance(data, dict) or not set(data) <= {"include", "exclude"}:
        raise ScopeError(f"{path}: expected only the keys 'include' and 'exclude'")
    for key in ("include", "exclude"):
        value = data.get(key) or []
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            raise ScopeError(f"{path}: '{key}' must be a list of glob patterns")
    if not data.get("include"):
        raise ScopeError(f"{path}: 'include' must not be empty")
    return Scope(
        f"custom:{path.name}",
        include=tuple(data["include"]),
        exclude=tuple(data.get("exclude") or ()),
    )
