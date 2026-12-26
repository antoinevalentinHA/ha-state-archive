"""
declaration_extractor.py -- entities declared in YAML.

Two kinds of results:

- `entities`: declarations of the platforms covered by the audit contract,
  cross-checked against the entity registry;
- `unregistered`: entity ids that exist at runtime but that Home Assistant
  does not register, because the declaration has no `unique_id`. They are never
  an anomaly by themselves; a reference to one of them is not broken.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from slugify import slugify

from ha_state_archive.audit.include_resolver import Configuration, Include

# `object_id: {...}` helpers, entity_id = <domain>.<object_id>.
NAMED_HELPERS = (
    "input_boolean",
    "input_text",
    "input_number",
    "input_datetime",
    "input_select",
    "input_button",
    "counter",
    "timer",
)

# Domains whose entities can be declared by a YAML platform.
ENTITY_DOMAINS = frozenset({
    "alarm_control_panel", "binary_sensor", "button", "camera", "climate", "cover",
    "device_tracker", "event", "fan", "humidifier", "image", "light", "lock",
    "media_player", "notify", "number", "remote", "scene", "select", "sensor",
    "siren", "switch", "text", "update", "vacuum", "valve", "water_heater", "weather",
})

# `platform: template` below these keys, and the key holding its entities.
# Home Assistant 2026.6 removed this syntax.
LEGACY_TEMPLATE_KEYS = {
    "alarm_control_panel": "panels",
    "binary_sensor": "sensors",
    "cover": "covers",
    "fan": "fans",
    "light": "lights",
    "lock": "locks",
    "sensor": "sensors",
    "switch": "switches",
    "vacuum": "vacuums",
    "weather": None,
}


# ---------------------------------------------------------------------------
# Authority classification
# ---------------------------------------------------------------------------

REGISTRY_AUTHORITY = "registry_authority"
RUNTIME_YAML_AUTHORITY = "runtime_yaml_authority"

# Contractual mapping (docs/audit.md). Any other platform is registry_authority.
RUNTIME_YAML_PLATFORMS = frozenset({
    "group",
    "utility_meter",
    "statistics",
    "history_stats",
    "manual_alarm_panel",
    "zone",
})


def _authority_class_for(platform: str) -> str:
    return RUNTIME_YAML_AUTHORITY if platform in RUNTIME_YAML_PLATFORMS else REGISTRY_AUTHORITY


@dataclass
class DeclaredEntity:
    entity_id: str | None
    domain: str | None
    platform: str
    file_path: Path
    raw_name: str | None
    raw_unique_id: str | None
    confidence: str              # "high" | "partial"
    derivation: str             # "direct_key" | "derived_from_name" | "structural"
    authority_class: str = field(init=False)  # Derived from platform

    def __post_init__(self) -> None:
        if not self.platform:
            raise ValueError(
                "DeclaredEntity: platform is required to resolve authority_class"
            )

        self.authority_class = _authority_class_for(self.platform)


@dataclass
class ExtractionResult:
    entities: list[DeclaredEntity] = field(default_factory=list)
    # entity_id -> declaring files
    unregistered: dict[str, set[Path]] = field(default_factory=dict)
    # (domain, file) of removed `platform: template` declarations
    removed_syntax: set[tuple[str, Path]] = field(default_factory=set)


# ---------------------------------------------------------------------------
# Home Assistant slugify
# ---------------------------------------------------------------------------

def _ha_slugify(value: str) -> str:
    """Same library and separator as `homeassistant.util.slugify`, except that
    a name without any usable character gives an empty string."""
    return slugify(value, separator="_")


def _text(value: Any) -> str | None:
    """A literal, non-empty string. Templated names are unknown until runtime."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    value = str(value).strip()
    return None if not value or "{{" in value or "{%" in value else value


def _derive_entity_id_from_name(domain: str, raw_name: str | None) -> str | None:
    slug = _ha_slugify(raw_name) if raw_name else ""
    return f"{domain}.{slug}" if slug else None


# ---------------------------------------------------------------------------
# Contractual platforms
# ---------------------------------------------------------------------------

def _named(config: Configuration, *domains: str) -> Iterator[tuple[str, str, dict, Path]]:
    """(domain, object_id, body, file) for `domain: {object_id: {...}}`."""
    for section in config.of(*domains):
        for key, body, file in config.mapping(section.value, section.file, section.domain):
            # `2026: {...}` is a valid object id, YAML reads it as an integer.
            object_id = _text(key)
            if object_id is None:
                continue
            if isinstance(body, Include):
                opened = config.open(body, file, section.domain)
                if len(opened) == 1:
                    _, body, file = opened[0]
            yield section.domain, object_id, body if isinstance(body, dict) else {}, file


def _platform_items(config: Configuration, *domains: str) -> Iterator[tuple[str, dict, Path]]:
    """(domain, item, file) for `domain: [{...}, ...]`."""
    for section in config.of(*domains):
        for item, file in config.items(section.value, section.file, section.domain):
            if isinstance(item, dict):
                yield section.domain, item, file


def _extract_contractual(config: Configuration, result: ExtractionResult) -> None:
    def add(entity_id, domain, platform, file, name=None, unique_id=None,
            confidence="high", derivation="direct_key") -> None:
        result.entities.append(DeclaredEntity(
            entity_id=entity_id,
            domain=domain,
            platform=platform,
            file_path=file,
            raw_name=name,
            raw_unique_id=unique_id if isinstance(unique_id, str) else None,
            confidence=confidence,
            derivation=derivation,
        ))

    for domain, object_id, body, file in _named(config, *NAMED_HELPERS):
        add(f"{domain}.{object_id}", domain, domain, file, _text(body.get("name")))

    for _, object_id, _, file in _named(config, "group"):
        add(f"group.{object_id}", "group", "group", file, object_id)

    for _, object_id, body, file in _named(config, "utility_meter"):
        name = _text(body.get("name"))
        derived = _derive_entity_id_from_name("sensor", name)
        add(
            derived or f"sensor.{object_id}", "sensor", "utility_meter", file, name,
            body.get("unique_id"),
            derivation="derived_from_name" if derived else "direct_key",
        )
        tariffs = body.get("tariffs")
        if isinstance(tariffs, list):
            extra = [f"select.{object_id}"] + [
                _derive_entity_id_from_name("sensor", f"{base} {tariff}")
                for tariff in tariffs
                for base in {object_id, name or object_id}
            ]
            for entity_id in filter(None, extra):
                result.unregistered.setdefault(entity_id, set()).add(file)

    derived_from_name = [
        ("sensor", "statistics", "statistics", "sensor"),
        ("sensor", "history_stats", "history_stats", "sensor"),
        ("alarm_control_panel", "manual", "manual_alarm_panel", "alarm_control_panel"),
        ("zone", None, "zone", "zone"),
    ]
    for section, yaml_platform, platform, domain in derived_from_name:
        for _, item, file in _platform_items(config, section):
            if yaml_platform is not None and item.get("platform") != yaml_platform:
                continue
            name = _text(item.get("name"))
            entity_id = _derive_entity_id_from_name(domain, name)
            if entity_id is not None:
                add(entity_id, domain, platform, file, name, item.get("unique_id"),
                    derivation="derived_from_name")

    # Template entities: structure only, their entity_id is not asserted.
    for _, block, file in _platform_items(config, "template"):
        for key in ("sensor", "binary_sensor"):
            for item, origin in config.items(block.get(key), file, "template"):
                if isinstance(item, dict):
                    name = item.get("name")
                    add(None, key, "template", origin, name if isinstance(name, str) else None,
                        item.get("unique_id"), confidence="partial", derivation="structural")


# ---------------------------------------------------------------------------
# Entities that Home Assistant does not register
# ---------------------------------------------------------------------------

def _entity_domain(key: Any) -> str | None:
    """`sensor` or `sensors` (modbus style) names an entity domain."""
    if not isinstance(key, str):
        return None
    for candidate in (key, key.removesuffix("s"), key.removesuffix("es")):
        if candidate in ENTITY_DOMAINS:
            return candidate
    return None


def _extract_unregistered(config: Configuration, result: ExtractionResult) -> None:
    def add(entity_id: str | None, file: Path) -> None:
        if entity_id is not None:
            result.unregistered.setdefault(entity_id, set()).add(file)

    def add_entity(domain: str, item: dict, file: Path) -> None:
        if item.get("unique_id") is not None:
            return  # registered: the registry is the authority
        explicit = _text(item.get("default_entity_id")) or _text(item.get("object_id"))
        if explicit:
            add(explicit if "." in explicit else f"{domain}.{explicit}", file)
        add(_derive_entity_id_from_name(domain, _text(item.get("name"))), file)

    def walk(value: Any, file: Path, domain: str, depth: int = 0) -> None:
        """Integrations nesting entities below a domain key: template, mqtt,
        rest, command_line, modbus, knx..."""
        if depth > 6:
            return
        for item, origin in config.items(value, file, domain):
            if not isinstance(item, dict):
                continue
            for key, body in item.items():
                kind = _entity_domain(key)
                if kind is None:
                    if isinstance(body, (dict, list)):
                        walk(body, origin, domain, depth + 1)
                    continue
                for entity, source in config.items(body, origin, domain):
                    if isinstance(entity, dict):
                        add_entity(kind, entity, source)

    for section in list(config.sections):
        domain = section.domain
        if domain in ENTITY_DOMAINS:
            for _, item, file in _section_items(config, section):
                if item.get("platform") == "template" and domain in LEGACY_TEMPLATE_KEYS:
                    result.removed_syntax.add((domain, file))
                    entities = item.get(LEGACY_TEMPLATE_KEYS[domain] or "")
                    for key, body, origin in config.mapping(entities, file, domain):
                        if object_id := _text(key):
                            add(f"{domain}.{object_id}", origin)
                add_entity(domain, item, file)
        elif domain == "script":
            for key, _, file in config.mapping(section.value, section.file, domain):
                if object_id := _text(key):
                    add(f"script.{object_id}", file)
        elif domain == "automation":
            for _, item, file in _section_items(config, section):
                if item.get("id") is None:
                    add(_derive_entity_id_from_name("automation", _text(item.get("alias"))), file)
        elif domain not in ("homeassistant", "group", "zone", *NAMED_HELPERS):
            walk(section.value, section.file, domain)


def _section_items(config: Configuration, section) -> Iterator[tuple[str, dict, Path]]:
    for item, file in config.items(section.value, section.file, section.domain):
        if isinstance(item, dict):
            yield section.domain, item, file


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def extract_declarations(config: Configuration) -> ExtractionResult:
    result = ExtractionResult()
    _extract_contractual(config, result)
    _extract_unregistered(config, result)
    result.entities.sort(key=lambda e: (e.entity_id or "", e.platform))
    return result
