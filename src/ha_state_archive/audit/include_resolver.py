"""
include_resolver.py -- reads a configuration the way Home Assistant does.

Starting from `configuration.yaml`, every `!include*` tag is followed and each
piece of YAML is attributed to the integration under which Home Assistant would
load it (`automation:`, `template:`, a package...). Nothing is inferred from
file or directory names: any repository layout is supported.

Loading rules reproduced from Home Assistant:
- `!include_dir_*` is recursive, reads `*.yaml` only, and ignores hidden
  entries and `secrets.yaml`;
- `automation ui:` and `automation:` both belong to `automation`;
- packages contribute sections exactly like `configuration.yaml`.

Nothing outside the configuration directory is ever read.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_DIR_TAGS = (
    "!include_dir_list",
    "!include_dir_named",
    "!include_dir_merge_list",
    "!include_dir_merge_named",
)


class IncludeResolverError(Exception):
    """Fatal include resolver error."""


class Text(str):
    """A YAML string that remembers its line."""

    line: int = 0


@dataclass(frozen=True)
class Include:
    """An include tag, resolved lazily because its meaning is contextual."""

    tag: str
    target: str
    line: int


@dataclass
class Document:
    path: Path
    data: Any
    error: str | None = None
    # (line, key) of keys silently overridden within one mapping.
    duplicate_keys: list[tuple[int, str]] = field(default_factory=list)


@dataclass(frozen=True)
class Problem:
    """Something that prevented a part of the configuration from being read.

    `detail` never quotes file content, only positions and parser messages.
    """

    kind: str  # "unreadable" | "missing" | "outside"
    path: Path
    domain: str
    detail: str


@dataclass(frozen=True)
class Section:
    """The value of one integration key, e.g. everything under `sensor:`."""

    domain: str
    value: Any
    file: Path


# The C parser is the one Home Assistant uses; it is optional in PyYAML.
_BaseLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _Loader(_BaseLoader):
    duplicates: list[tuple[int, str]]


def _construct_text(loader: _Loader, node: yaml.ScalarNode) -> Text:
    text = Text(loader.construct_scalar(node))
    text.line = node.start_mark.line + (2 if node.style in ("|", ">") else 1)
    return text


def _construct_mapping(loader: _Loader, node: yaml.MappingNode) -> dict:
    seen: set[str] = set()
    for key, _ in node.value:
        if isinstance(key, yaml.ScalarNode) and key.value != "<<":
            if key.value in seen:
                loader.duplicates.append((key.start_mark.line + 1, key.value))
            seen.add(key.value)
    loader.flatten_mapping(node)
    return loader.construct_mapping(node, deep=True)


def _construct_tagged(loader: _Loader, suffix: str, node: yaml.Node) -> Any:
    tag = "!" + suffix
    if isinstance(node, yaml.ScalarNode):
        if tag == "!include" or tag in _DIR_TAGS:
            return Include(tag, loader.construct_scalar(node).strip(), node.start_mark.line + 1)
        # !secret, !env_var, !input, and any tag added later: opaque value.
        return None
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return _construct_mapping(loader, node)


_Loader.add_constructor("tag:yaml.org,2002:str", _construct_text)
_Loader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)
_Loader.add_multi_constructor("!", _construct_tagged)


def load_document(path: Path) -> Document:
    try:
        with path.open(encoding="utf-8") as handle:
            loader = _Loader(handle)
            loader.duplicates = []
            try:
                data = loader.get_single_data()
            finally:
                loader.dispose()
        return Document(path, data, duplicate_keys=loader.duplicates)
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        where = f"line {mark.line + 1}: " if mark else ""
        # PyYAML may quote the file: `password: *Sup3r` is an undefined alias.
        problem = re.sub(
            r"\b(alias|anchor|tag|handle|directive|character)\b.*", r"\1", exc.problem or "invalid YAML"
        )
        return Document(path, None, error=f"{where}{problem}")
    except UnicodeDecodeError:
        return Document(path, None, error="not valid UTF-8")
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        return Document(path, None, error=f"invalid YAML ({type(exc).__name__})")
    except OSError as exc:
        return Document(path, None, error=f"unreadable ({exc.strerror})")


class Configuration:
    """The effective configuration, with the origin file of every value."""

    def __init__(self, ha_root: Path, not_archived: Iterable[str] = ()) -> None:
        self.root = ha_root.resolve()
        self.not_archived = [self.root / name for name in not_archived]
        self.documents: dict[Path, Document] = {}
        self._problems: dict[tuple[str, Path, str], Problem] = {}
        self.sections: list[Section] = []
        self.filled: set[str] = set()  # domains holding something, see read_everything

        main = self.root / "configuration.yaml"
        document = self._document(main)
        if document.error is not None:
            raise IncludeResolverError(f"configuration.yaml cannot be read: {document.error}")
        self._collect(document.data, main)

    # -- access -------------------------------------------------------------

    @property
    def problems(self) -> list[Problem]:
        return sorted(self._problems.values(), key=lambda p: (p.kind, str(p.path)))

    def domains(self) -> set[str]:
        return {section.domain for section in self.sections}

    def relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def of(self, *domains: str) -> Iterator[Section]:
        return (section for section in self.sections if section.domain in domains)

    # -- traversal ----------------------------------------------------------

    def mapping(
        self, value: Any, file: Path, domain: str, _stack: tuple[Path, ...] = ()
    ) -> Iterator[tuple[Any, Any, Path]]:
        """(key, body, file) of a mapping, whatever the include style. An
        object declared in two files is yielded twice."""
        if isinstance(value, Include):
            for name, data, origin in self.open(value, file, domain):
                self.guard(origin, _stack)
                if value.tag == "!include_dir_named":
                    yield Text(name), data, origin
                else:
                    yield from self.mapping(data, origin, domain, (*_stack, origin))
        elif isinstance(value, dict):
            for key, body in value.items():
                yield key, body, file

    def items(
        self, value: Any, file: Path, domain: str, _stack: tuple[Path, ...] = ()
    ) -> Iterator[tuple[Any, Path]]:
        """(item, file) of a list. A single mapping counts as one item."""
        if isinstance(value, Include):
            for _, data, origin in self.open(value, file, domain):
                self.guard(origin, _stack)
                yield from self.items(data, origin, domain, (*_stack, origin))
        elif isinstance(value, list):
            for item in value:
                yield from self.items(item, file, domain, _stack)
        elif value is not None:
            yield value, file

    def open(self, include: Include, file: Path, domain: str) -> list[tuple[str, Any, Path]]:
        """(stem, content, file) of every file designated by an include."""
        origin = f"{self.relative(file)}:{include.line}"
        target = Path(os.path.normpath(file.parent / include.target))
        if not target.resolve().is_relative_to(self.root):
            self._problem("outside", target, domain, f"included from {origin}")
            return []
        if include.tag == "!include":
            if not target.is_file():
                self._problem("missing", target, domain, f"included from {origin}")
                return []
            paths = [target]
        else:
            if not target.is_dir():
                self._problem("missing", target, domain, f"directory included from {origin}")
                return []
            paths = self._yaml_files(target, domain)

        out = []
        for path in paths:
            document = self._document(path)
            if document.error is not None:
                self._problem("unreadable", path, domain, document.error)
            elif document.data is not None:
                out.append((path.stem, document.data, path))
        return out

    def read_everything(self) -> None:
        """Open the includes that no extractor follows, `customize` for example.
        A file nobody opened would otherwise look like a file that was read."""
        for section in list(self.sections):
            self._visit(section.value, section.file, section.domain, ())

    def _visit(self, value: Any, file: Path, domain: str, stack: tuple[Path, ...]) -> None:
        if isinstance(value, Include):
            for _, data, origin in self.open(value, file, domain):
                self.guard(origin, stack)
                self._visit(data, origin, domain, (*stack, origin))
            return
        if value:
            self.filled.add(domain)
        if isinstance(value, dict):
            for body in value.values():
                self._visit(body, file, domain, stack)
        elif isinstance(value, list):
            for item in value:
                self._visit(item, file, domain, stack)

    # -- internals ----------------------------------------------------------

    def _document(self, path: Path) -> Document:
        if path not in self.documents:
            self.documents[path] = load_document(path)
        return self.documents[path]

    def _problem(self, kind: str, path: Path, domain: str, detail: str) -> None:
        self._problems.setdefault((kind, path, domain), Problem(kind, path, domain, detail))

    def _yaml_files(self, directory: Path, domain: str) -> list[Path]:
        found = []

        def unread(error: OSError) -> None:
            self._problem("unread_directory", Path(error.filename), domain, str(error.strerror))

        for path in self.not_archived:
            if path.is_relative_to(directory) and not os.path.lexists(path):
                self._problem("not_archived", path, domain, "left out of the archive")
        for current, dirs, names in os.walk(directory, onerror=unread):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(names):
                if name.startswith(".") or not name.endswith(".yaml") or name == "secrets.yaml":
                    continue
                path = Path(current) / name
                if path.resolve().is_relative_to(self.root):
                    found.append(path)
                else:
                    self._problem("outside", path, domain, "symbolic link")
        return found

    @staticmethod
    def guard(path: Path, stack: tuple[Path, ...]) -> None:
        if path in stack:
            cycle = " -> ".join(p.name for p in (*stack, path))
            raise IncludeResolverError(f"Include cycle detected: {cycle}")

    def _collect(self, data: Any, file: Path, *, package: bool = False) -> None:
        for key, value, origin in self.mapping(data, file, "homeassistant"):
            if not isinstance(key, str) or not key.strip():
                continue
            domain = key.split()[0]  # "automation ui" is a labelled "automation"
            self.sections.append(Section(domain, value, origin))
            if domain != "homeassistant" or package:
                continue
            for name, body, source in self.mapping(value, origin, "homeassistant"):
                if name != "packages":
                    continue
                for _, content, pkg_file in self.mapping(body, source, "packages"):
                    self._collect(content, pkg_file, package=True)
