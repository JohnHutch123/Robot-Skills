"""RS version ranges (spec v0.2, section "Version ranges").

A range is one or more space-separated terms, all of which must hold:

    term    = [ op ] version | "^" version
    op      = ">=" | "<=" | ">" | "<" | "="
    version = major "." minor [ "." patch ]          (no leading zeros)

A term without an operator means "=". A missing patch part counts
as 0. ``^X.Y.Z`` allows changes that do not modify the left-most non-zero
part: ``^1.2`` is ``>=1.2.0 <2.0.0``, ``^0.3`` is ``>=0.3.0 <0.4.0``,
``^0.0.3`` is ``>=0.0.3 <0.0.4``.

Prerelease versions (``1.0.0-beta``) never satisfy a range until the
publication rules (spec v0.2, Q5) define their ordering.
"""

from __future__ import annotations

import re

_PART = r"(?:0|[1-9][0-9]*)"
TERM = re.compile(rf"(>=|<=|>|<|=|\^)?({_PART}(?:\.{_PART}){{1,2}})")
SEMVER = re.compile(
    rf"({_PART})\.({_PART})\.({_PART})"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?"
)

Version = tuple[int, int, int]


class RangeError(ValueError):
    pass


def _version(text: str) -> Version:
    parts = [int(part) for part in text.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))  # type: ignore[return-value]


def _caret(low: Version) -> list[tuple[str, Version]]:
    major, minor, patch = low
    if major:
        high = (major + 1, 0, 0)
    elif minor:
        high = (0, minor + 1, 0)
    else:
        high = (0, 0, patch + 1)
    return [(">=", low), ("<", high)]


def parse_range(text: str) -> list[tuple[str, Version]]:
    """Return the range as (operator, version) pairs; raises RangeError."""
    terms = text.split()
    if not terms:
        raise RangeError("A version range needs at least one term.")
    result: list[tuple[str, Version]] = []
    for term in terms:
        match = TERM.fullmatch(term)
        if not match:
            raise RangeError(f"Invalid range term: {term!r}. Use forms such as >=1.0, <2.0 or ^1.2.")
        operator, version = match[1] or "=", _version(match[2])
        if operator == "^":
            result.extend(_caret(version))
        else:
            result.append((operator, version))
    return result


def canonical_range(text: str) -> str:
    """Collapse whitespace; the written form (including ^) is kept."""
    parse_range(text)
    return " ".join(text.split())


def satisfies(version: str, range_text: str) -> bool:
    match = SEMVER.fullmatch(version)
    if not match:
        raise RangeError(f"Not a semantic version: {version!r}")
    if match[4] is not None:
        return False
    value = (int(match[1]), int(match[2]), int(match[3]))
    checks = {
        ">=": value.__ge__, "<=": value.__le__, ">": value.__gt__,
        "<": value.__lt__, "=": value.__eq__,
    }
    return all(checks[operator](bound) for operator, bound in parse_range(range_text))
