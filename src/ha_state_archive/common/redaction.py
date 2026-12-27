"""
redaction.py -- keep credentials out of human-readable reports.

Archived versions are faithful copies and are never altered. Reports travel
further than archives (tickets, forums, AI assistants), so credential-shaped
values are masked when text is copied into them.

This is a safety net based on key names and well-known shapes. It cannot
recognise an arbitrary secret under an innocuous name: review a report before
sharing it.
"""

from __future__ import annotations

import re

MASK = "<redacted>"

_WORDS = (
    r"password|passwd|passphrase|passwort|mot[_\- ]?de[_\- ]?passe|pwd|secret|token|api[_\- ]?key|apikey|"
    r"(?:private|network|encryption|access|auth|security|shared)[_\- ]?key|"
    r"client[_\- ]?id|webhook[_\- ]?id|credentials?|authorization|bearer|psk|pin[_\- ]?code"
)
# Too short to be searched inside other words: `bypass`, `pinned`, `author`.
_KEY = (
    r"(?:[\w.\- ]{0,60}(?:" + _WORDS + r")[\w.\-]{0,60}"
    r"|(?:[\w.\-]{0,60}[_.\-])?(?:pass|pin|auth|cle|clef|clé))"
)
# key: value / "key": "value" / key = value
_HEAD_RE = re.compile(
    r"(?P<q>[\"']?)(?<![\w.\-])" + _KEY + r"(?P=q)\s*(?::(?=\s|$|[\"'])|=)\s*", re.IGNORECASE
)
# Inside `{...}` or `[...]`, the value ends at the next separator.
_FLOW_VALUE_RE = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'|[^,}\]]+")
# What reveals nothing stays readable.
_REFERENCE_RE = re.compile(r"!(?:secret|env_var|input)\s+\S+\s*(?:#.*)?,?$")
_TEMPLATE_RE = re.compile(r"([\"']?)\{[{%].*[%}]\}\1\s*(?:#.*)?,?$")
_NEUTRAL_RE = re.compile(r"(?:true|false|null|none|~|\"\"|''|\{\}|\[\])?\s*(?:#.*)?,?$", re.IGNORECASE)
_BLOCK_RE = re.compile(r"[|>][+\-0-9]*\s*(?:#.*)?$")
_MAPPING_RE = re.compile(r"\s*(?:-\s+)*(?:\"[^\"]*\"|'[^']*'|[^\s\"'#][^\"'#]*?)\s*:(?:\s|$)")

_CODE_RE = re.compile(r"^(?P<head>\s*(?:-\s+)*(?:[\w\-]*_)?code\s*:\s*)[\"']?\d{3,}.*$")
_URL_RE = re.compile(r"(?P<scheme>\b[a-z][a-z0-9+.\-]*://)[^\s/\"'<>]+@", re.IGNORECASE)
_QUERY_RE = re.compile(r"(?P<head>[?&](?:auth|key|sig|signature|code|pass|pin)=)[^&\s\"']+", re.IGNORECASE)
# Passwords given to a command: `curl -u me:pass`, `mosquitto_pub -P pass`.
_OPTION_RE = re.compile(
    r"(?P<head>\bcurl\b.*?\s(?:-u|--user)[\s=]*[\"']?[^\s:\"']+:"
    r"|\bmosquitto_\w+\b.*?\s(?:-P|--pw)[\s=]*"
    r"|\bsshpass\s+-p\s*)(?:\"[^\"]*\"|'[^']*'|[^\s\"']+)"
)
_SHAPES_RE = re.compile(
    r"\beyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]*"  # JWT, including HA long-lived tokens
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|(?<=/api/webhook/)[\w\-]+"
    r"|(?<=Bearer )[\w.\-~+/]{8,}=*"
)
_PEM_BEGIN = "-----BEGIN "
_PEM_END = "-----END "


def _open_quote(value: str) -> str | None:
    """The quote that a value opens without closing it on the same line."""
    quote = value[:1]
    if quote == '"':
        return None if re.match(r'"(?:[^"\\]|\\.)*"', value) else quote
    if quote == "'":
        return None if re.match(r"'(?:[^']|'')*'", value) else quote
    return None


def _is_harmless(value: str) -> bool:
    return any(r.match(value) for r in (_REFERENCE_RE, _TEMPLATE_RE, _NEUTRAL_RE))


def _in_flow(before: str) -> bool:
    return before.count("{") + before.count("[") > before.count("}") + before.count("]")


def _redact_keys(line: str) -> tuple[str, str]:
    """Mask the values of sensitive keys. Also returns what the following
    lines hold: "" (nothing), "value" (the rest of a masked value), "children"
    (an empty value), or the quote character still open."""
    position = 0
    while match := _HEAD_RE.search(line, position):
        start = match.end()
        value = line[start:].rstrip()
        if _in_flow(line[: match.start()]):
            flow = _FLOW_VALUE_RE.match(line, start)
            position = flow.end() if flow else start + 1
            if flow and flow.group().strip() != MASK and not _is_harmless(flow.group().strip()):
                line = line[:start] + MASK + line[flow.end():]
                position = start + len(MASK)
            if position >= len(line):
                return line, ""
            continue
        if not value or value.startswith("#"):
            return line, "children"
        if _BLOCK_RE.match(value):
            return line, "value"
        if _is_harmless(value):
            return line, ""
        return line[:start] + MASK, _open_quote(value) or "value"
    return line, ""


def _redact_shapes(line: str) -> str:
    line = _URL_RE.sub(lambda m: f"{m.group('scheme')}{MASK}@", line)
    line = _QUERY_RE.sub(lambda m: m.group("head") + MASK, line)
    line = _OPTION_RE.sub(lambda m: m.group("head") + MASK, line)
    line = _SHAPES_RE.sub(MASK, line)
    return _CODE_RE.sub(lambda m: m.group("head") + MASK, line)


def redact_line(line: str) -> str:
    return _redact_keys(_redact_shapes(line))[0]


def redact_lines(lines: list[str]) -> list[str]:
    """Redact whole-file text, including multi-line values. One line in, one
    line out, so that positions stay meaningful."""
    out: list[str] = []
    pending = ""
    key_indent = 0
    in_pem = False
    for line in lines:
        indent = len(line) - len(line.lstrip())
        masked = line[:indent] + MASK if line.strip() else line

        if in_pem or _PEM_BEGIN in line:
            in_pem = _PEM_END not in line
            out.append(masked)
            continue

        if pending in ('"', "'"):
            out.append(masked)
            if _open_quote(pending + line.strip()) is None:
                pending = "value"
            continue
        if pending and line.strip():
            deeper = indent > key_indent
            if pending == "value" and deeper:
                out.append(masked)
                continue
            # `key:` alone: a scalar or a list of scalars follows, possibly at
            # the same indentation. A mapping is handled key by key.
            item = indent == key_indent and line.lstrip().startswith("- ")
            if pending == "children" and (deeper or item) and not line.lstrip().startswith("#"):
                if not _MAPPING_RE.match(line):
                    content = line.lstrip().lstrip("- ")
                    out.append(line if _is_harmless(content) else masked)
                    continue
            else:
                pending = ""

        shown, following = _redact_keys(_redact_shapes(line))
        out.append(shown)
        if following:
            pending = following
            # `- key: value`: the key starts after the dash.
            key_indent = indent + (len(re.match(r"(?:-\s+)*", line.lstrip()).group()))
    return out


_SECRET_LINE_RE = re.compile(r"^[\w.\- ]+:\s*(?P<value>\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'|[^#]*?)\s*(?:\s#.*)?$")


def secret_values(text: str) -> set[str]:
    """Values of a secrets.yaml worth looking for elsewhere: long enough, and
    not an ordinary word, a number, an address or a host name."""
    values = set()
    for line in text.splitlines():
        match = _SECRET_LINE_RE.match(line)
        value = match.group("value").strip("\"'") if match else ""
        if (
            len(value) >= 8
            and re.search(r"[A-Za-z]", value)
            and re.search(r"[^A-Za-z_\- ]", value)
            and not re.fullmatch(r"(?:https?://)?[\w\-]+(?:\.[\w\-]+)+(?::\d+)?/?", value)
            and not re.fullmatch(r"[^@\s]+@[\w.\-]+", value)
        ):
            values.add(value)
    return values


def count_inline_credentials(text: str) -> int:
    lines = text.splitlines()
    return sum(1 for a, b in zip(lines, redact_lines(lines)) if a != b)
