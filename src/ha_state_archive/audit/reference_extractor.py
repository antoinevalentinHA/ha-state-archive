"""reference_extractor.py -- entity references found in the configuration."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ha_state_archive.audit.declaration_extractor import ENTITY_DOMAINS
from ha_state_archive.audit.include_resolver import Configuration, Include, Text

RefType = Literal["structured", "jinja_simple", "jinja_dynamic"]
ContextType = Literal["automation", "script", "template", "sensor_platform", "other"]

_CONTEXTS: dict[str, ContextType] = {
    "automation": "automation",
    "script": "script",
    "template": "template",
    "sensor": "sensor_platform",
    "binary_sensor": "sensor_platform",
    "scene": "other",
    "group": "other",
    **{domain: "other" for domain in ENTITY_DOMAINS - {"sensor", "binary_sensor"}},
}


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------

@dataclass
class EntityReference:
    entity_id: str
    ref_type: RefType
    context_type: ContextType
    file_path: Path
    line_no: int | None
    raw_snippet: str


@dataclass
class ReferenceResult:
    references: list[EntityReference] = field(default_factory=list)
    dynamic_refs: list[EntityReference] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_FUNCS = r"\b(?:states|is_state|state_attr|has_value|is_state_attr)"
_ID = r"[a-z_]+\.[a-zA-Z0-9_]+"

# The closing parenthesis or comma matters: `states('sensor.a' ~ x)` builds a
# name, it does not reference `sensor.a`.
_JINJA_SIMPLE_RE = re.compile(_FUNCS + rf"""\s*\(\s*(['"])({_ID})\1\s*(?=[,)])""")
_JINJA_FILTER_RE = re.compile(
    rf"""(['"])({_ID})\1\s*\|\s*(?:states|is_state|state_attr|has_value|is_state_attr)\b"""
)
_JINJA_CALL_RE = re.compile(_FUNCS + r"\s*\(")
_JINJA_ATTRIBUTE_RE = re.compile(r"\bstates\.([a-z_]+)\.([a-zA-Z0-9_]+)\b(?!\s*\()")
_JINJA_EXPAND_RE = re.compile(r"\b(?:expand|area_entities|device_entities)\s*\(")
_JINJA_COMMENT_RE = re.compile(r"\{#.*?#\}", re.DOTALL)

_ENTITY_ID_RE = re.compile(rf"^{_ID}$")

# Structured YAML keys that carry entity_id values.
# "to" / "from" intentionally excluded:
# they represent states, not entity references.
_STRUCTURED_KEYS = {"entity_id", "entity", "entities"}


def _is_valid_entity_id(value: str) -> bool:
    return bool(_ENTITY_ID_RE.match(value))


def _is_template(value: str) -> bool:
    return "{{" in value or "{%" in value


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

class _Extractor:
    def __init__(self, config: Configuration) -> None:
        self.config = config
        self.result = ReferenceResult()
        # A file included twice under the same integration counts once.
        self.seen: set[tuple[str, Path]] = set()

    def _add(self, entity_id: str, kind: RefType, context: ContextType, file: Path,
             line: int | None, snippet: str) -> None:
        target = (
            self.result.dynamic_refs if kind == "jinja_dynamic" else self.result.references
        )
        target.append(EntityReference(entity_id, kind, context, file, line, snippet[:120]))

    def structured(self, value: Any, context: ContextType, file: Path, domain: str) -> None:
        """Value of an `entity_id`-like key."""
        if isinstance(value, str):
            if _is_template(value):
                self.jinja(value, context, file)
                return
            # CSV form: rare but accepted by Home Assistant.
            for part in (p.strip() for p in value.split(",")):
                if _is_valid_entity_id(part):
                    self._add(part, "structured", context, file,
                              getattr(value, "line", None), part)
        elif isinstance(value, list):
            for item in value:
                self.structured(item, context, file, domain)
        elif isinstance(value, dict):
            for key, body in value.items():
                if isinstance(key, str) and _is_valid_entity_id(key):  # scene entities
                    self._add(str(key), "structured", context, file,
                              getattr(key, "line", None), key)
                else:
                    self.walk({key: body}, context, file, domain, ())
        elif isinstance(value, Include):
            for _, data, origin in self.config.open(value, file, domain):
                self.structured(data, context, origin, domain)

    def jinja(self, text: str, context: ContextType, file: Path) -> None:
        first_line = getattr(text, "line", 1)
        # Blank out comments, keeping offsets.
        body = _JINJA_COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
        lines = text.splitlines() or [""]

        def add(entity_id: str, kind: RefType, offset: int) -> None:
            index = min(body.count("\n", 0, offset), len(lines) - 1)
            self._add(entity_id, kind, context, file, first_line + index, lines[index].strip())

        static = set()
        for match in _JINJA_SIMPLE_RE.finditer(body):
            static.add(match.start())
            add(match.group(2), "jinja_simple", match.start())
        for match in _JINJA_FILTER_RE.finditer(body):
            add(match.group(2), "jinja_simple", match.start())
        for match in _JINJA_ATTRIBUTE_RE.finditer(body):
            add(f"{match.group(1)}.{match.group(2)}", "jinja_simple", match.start())
        for match in _JINJA_CALL_RE.finditer(body):
            if match.start() not in static:
                add("<dynamic>", "jinja_dynamic", match.start())
        for match in _JINJA_EXPAND_RE.finditer(body):
            add("<expand_or_area>", "jinja_dynamic", match.start())

    def walk(self, value: Any, context: ContextType, file: Path, domain: str,
             stack: tuple[Path, ...]) -> None:
        if isinstance(value, dict):
            for key, body in value.items():
                if isinstance(key, str) and key in _STRUCTURED_KEYS:
                    self.structured(body, context, file, domain)
                else:
                    self.walk(body, context, file, domain, stack)
        elif isinstance(value, list):
            for item in value:
                self.walk(item, context, file, domain, stack)
        elif isinstance(value, Text):
            if _is_template(value):
                self.jinja(value, context, file)
        elif isinstance(value, Include):
            for _, data, origin in self.config.open(value, file, domain):
                Configuration.guard(origin, stack)
                if (domain, origin) not in self.seen:
                    self.seen.add((domain, origin))
                    self.walk(data, context, origin, domain, (*stack, origin))


def extract_references(config: Configuration) -> ReferenceResult:
    extractor = _Extractor(config)
    for section in config.sections:
        context = _CONTEXTS.get(section.domain)
        if context is not None:
            extractor.walk(section.value, context, section.file, section.domain, ())
    return extractor.result
