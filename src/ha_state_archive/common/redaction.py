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

_KEY = (
    r"[\w.\- ]{0,60}(?:password|passwd|passphrase|pwd|secret|token|api[_\- ]?key|apikey|"
    r"private[_\- ]?key|network[_\- ]?key|encryption[_\- ]?key|access[_\- ]?key|"
    r"client[_\- ]?id|webhook[_\- ]?id|credentials?|authorization|bearer|psk|pin[_\- ]?code)"
    r"[\w.\-]{0,60}"
)
# key: value / "key": "value" / key = value. Tags (`!secret name`), templates
# and empty values reveal nothing and stay readable.
_KEY_VALUE_RE = re.compile(
    r"(?P<head>(?P<q>[\"']?)\b(?P<key>" + _KEY + r")(?P=q)\s*[:=]\s*)"
    r"(?P<value>\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'|[^\s,#}\]][^,#}\]]*)",
    re.IGNORECASE,
)
_CODE_RE = re.compile(r"^(?P<head>[+\- ]?\s*(?:-\s+)?code\s*:\s*)(?P<value>[\"']?\d{3,}[\"']?)\s*$")
_URL_RE = re.compile(r"(?P<scheme>\b[a-z][a-z0-9+.\-]*://)[^\s/@\"']+:[^\s/@\"']+@", re.IGNORECASE)
_SHAPES_RE = re.compile(
    r"\beyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]*"  # JWT, including HA long-lived tokens
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|(?<=/api/webhook/)[\w\-]+"
    r"|(?<=Bearer )[\w.\-~+/]{8,}=*"
)
_BLOCK_KEY_RE = re.compile(r"^(?P<indent>\s*)(?:-\s+)?[\"']?" + _KEY + r"[\"']?\s*:\s*[|>][+\-0-9]*\s*$", re.IGNORECASE)
_PEM_BEGIN = "-----BEGIN "
_PEM_END = "-----END "


def _mask_value(match: re.Match[str]) -> str:
    value = match.group("value").strip()
    bare = value.strip("\"'")
    if not bare or bare.startswith(("!secret", "!env_var", "!input", "{{", "{%", "|", ">", "&", "*")):
        return match.group(0)
    if bare.lower() in ("true", "false", "null", "none", "~", MASK) or bare.startswith(("{", "[")):
        return match.group(0)
    return match.group("head") + MASK


def redact_line(line: str) -> str:
    line = _URL_RE.sub(lambda m: f"{m.group('scheme')}{MASK}@", line)
    line = _SHAPES_RE.sub(MASK, line)
    line = _CODE_RE.sub(lambda m: m.group("head") + MASK, line)
    return _KEY_VALUE_RE.sub(_mask_value, line)


def redact_lines(lines: list[str]) -> list[str]:
    """Redact whole-file text, including multi-line values. One line in, one
    line out, so that positions stay meaningful."""
    out: list[str] = []
    block_indent: int | None = None
    in_pem = False
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                out.append(line[:indent] + MASK if line.strip() else line)
                continue
            block_indent = None
        if in_pem or _PEM_BEGIN in line:
            in_pem = _PEM_END not in line
            out.append(line[:indent] + MASK)
            continue
        if match := _BLOCK_KEY_RE.match(line):
            block_indent = len(match.group("indent"))
        out.append(redact_line(line))
    return out


def count_inline_credentials(text: str) -> int:
    lines = text.splitlines()
    return sum(1 for a, b in zip(lines, redact_lines(lines)) if a != b)
