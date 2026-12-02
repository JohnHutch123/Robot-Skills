"""Robot Skills source reading, writing and validation; no execution or signature verification."""

from .match import Library, MatchReport, match, preflight
from .rsk import RskError, canonical_condition, normalize, read_rsk, write_rsk
from .versions import RangeError, parse_range, satisfies
from .validator import (
    Diagnostic,
    DocumentError,
    ValidationResult,
    read_document,
    validate_document,
    validate_file,
    validate_text,
    write_document,
)

__all__ = [
    "Library",
    "MatchReport",
    "match",
    "preflight",
    "RangeError",
    "RskError",
    "canonical_condition",
    "normalize",
    "parse_range",
    "read_rsk",
    "satisfies",
    "write_rsk",
    "Diagnostic",
    "DocumentError",
    "ValidationResult",
    "read_document",
    "validate_document",
    "validate_file",
    "validate_text",
    "write_document",
]
