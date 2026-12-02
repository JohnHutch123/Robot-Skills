"""Command-line entry point with a versioned, JSON-serializable result."""

import argparse
import sys
import json
from pathlib import Path

from .validator import PROFILE, DocumentError, read_document, validate_file, write_document

FORMATS = {".yaml": "yaml", ".yml": "yaml", ".json": "json", ".rsk": "rsk"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate RS sources (.rsk, YAML, JSON), not robot safety.")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true", help="Emit structured JSON diagnostics.")
    parser.add_argument("--warnings-as-errors", action="store_true", help="Fail if any check is incomplete or recommended field is missing.")
    parser.add_argument("--emit", choices=("rsk", "yaml", "json"),
                        help="Convert one valid source file and print it in this form.")
    args = parser.parse_args(argv)
    if args.emit:
        if len(args.files) != 1 or args.json:
            parser.error("--emit takes exactly one file and cannot be combined with --json")
        return _emit(args.files[0], args.emit)
    results = [(str(path), validate_file(path)) for path in args.files]
    passed = all(
        result.valid and not (args.warnings_as_errors and result.diagnostics)
        for _, result in results
    )
    if args.json:
        print(json.dumps({
            "api_version": 1,
            "profile": PROFILE,
            "passed": passed,
            "results": [{"file": name, **result.to_dict()} for name, result in results],
        }, ensure_ascii=True, allow_nan=False))
    else:
        for name, result in results:
            print(f"{name}: {'VALID' if result.valid else 'INVALID'} ({PROFILE})")
            for item in result.diagnostics:
                location = item.path or "/"
                if item.line is not None:
                    location += f" (line {item.line}, column {item.column})"
                print(f"  {item.severity} {item.code} {location}: {item.message}")
    return 0 if passed else 1


def _emit(path: Path, form: str) -> int:
    result = validate_file(path)
    if not result.valid:
        for item in result.diagnostics:
            print(f"{item.severity} {item.code} {item.path or '/'}: {item.message}", file=sys.stderr)
        return 1
    try:
        document = read_document(path.read_text(encoding="utf-8-sig"), FORMATS[path.suffix.lower()])
        sys.stdout.write(write_document(document, form))
    except DocumentError as error:
        print(f"error {error.diagnostic.code}: {error.diagnostic.message}", file=sys.stderr)
        return 1
    return 0
