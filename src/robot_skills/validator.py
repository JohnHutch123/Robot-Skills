"""Strict source loading and static checks for the RS authoring profile."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import struct
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Literal

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from yaml.constructor import ConstructorError
from yaml.events import AliasEvent

from .motion import MotionError, evaluate
from .rsk import RskError, read_rsk, write_rsk
from .versions import SEMVER, RangeError, parse_range

PROFILE = "rs-authoring-v2"
MAX_BYTES = 1_048_576
MAX_DEPTH = 64
MAX_NODES = 50_000
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?)(?:[eE][+-]?[0-9]+)?"
QUANTITY = re.compile(rf"({NUMBER})\s+(m|mm|deg|rad|s|ms|N|Nm|kg)")
REFERENCE = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?:\.[a-z][a-z0-9]*(?:-[a-z0-9]+)*)*"


def _valid_range(text: str) -> bool:
    try:
        parse_range(text)
    except RangeError:
        return False
    return True

# RS Reasonable Human profile 1.0 (profiles/rs-rh.yaml): action -> (quantity, weak, reasonable).
# Twist values are for REFERENCE_DIAMETER_MM and scale with diameter.
RH_PROFILE = "rs-rh"
RH_ACTIONS = {
    "grip": ("force", Decimal("184"), Decimal("250")),
    "push-arm": ("force", Decimal("186"), Decimal("275")),
    "pull-arm": ("force", Decimal("169"), Decimal("225")),
    "push-arm-free": ("force", Decimal("30"), Decimal("62")),
    "pull-arm-free": ("force", Decimal("28"), Decimal("55")),
    "push-body": ("force", Decimal("119"), Decimal("200")),
    "pull-body": ("force", Decimal("96"), Decimal("145")),
    "twist": ("torque", Decimal("3.6"), Decimal("6.5")),
}
RH_SCALED = {"twist"}
RH_REFERENCE_DIAMETER_MM = Decimal("66")
RH_DIAMETER_RANGE_MM = (Decimal("20"), Decimal("110"))
RH_LIMIT = re.compile(
    rf"<=\s*rh\.([a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?:\(\s*d:\s*({NUMBER})\s+(mm|m)\s*\))?\.([a-z]+)"
)
EXPECT = re.compile(rf"(force|torque)\s*~\s*({NUMBER})\s+(N|Nm)")
CAPABILITIES = {
    "BaseMotion", "Walking", "ArmMotion", "GripperMotion", "FingerMotion",
    "Grasping", "Bimanual", "ForceSensing", "TactileSensing", "Camera",
    "DepthCamera", "Microphone", "Speaker",
}


@dataclass(frozen=True)
class Diagnostic:
    severity: Literal["error", "warning"]
    code: str
    path: str
    message: str
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True)
class ValidationResult:
    diagnostics: tuple[Diagnostic, ...]

    @property
    def valid(self) -> bool:
        return not any(item.severity == "error" for item in self.diagnostics)

    def to_dict(self) -> dict:
        return {
            "profile": PROFILE,
            "valid": self.valid,
            "diagnostics": [asdict(item) for item in self.diagnostics],
        }


class DocumentError(ValueError):
    """Source cannot be read or written without losing the profile's contract."""

    def __init__(self, diagnostic: Diagnostic):
        self.diagnostic = diagnostic
        super().__init__(diagnostic.message)


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, AliasEvent):
            raise ConstructorError(
                None, None, "YAML aliases are not supported", event.start_mark
            )
        if event.tag is not None:
            raise ConstructorError(
                None, None, "Explicit YAML tags are not supported", event.start_mark
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConstructorError(
                    None, None, "mapping keys must be strings", key_node.start_mark
                )
            if key in result:
                raise ConstructorError(
                    None, None, f"duplicate mapping key: {key}", key_node.start_mark
                )
            result[key] = self.construct_object(value_node, deep=deep)
        return result


# Keep dates as strings and avoid YAML 1.1 surprises such as "on" becoming True.
_Loader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern) for tag, pattern in resolvers
        if tag not in {
            "tag:yaml.org,2002:timestamp", "tag:yaml.org,2002:bool",
            "tag:yaml.org,2002:int", "tag:yaml.org,2002:float",
        }
    ]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf")
)
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:int", re.compile(r"^-?(?:0|[1-9][0-9]*)$"), list("-0123456789")
)
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:[eE][+-]?[0-9]+)?|[eE][+-]?[0-9]+)$"),
    list("-0123456789"),
)


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.yaml_implicit_resolvers = _Loader.yaml_implicit_resolvers


def _pointer(parts) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _input_error(code: str, message: str) -> DocumentError:
    return DocumentError(Diagnostic("error", code, "", message))


def _check_tree(document: object) -> None:
    stack = [(document, 0)]
    count = 0
    while stack:
        value, depth = stack.pop()
        count += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            raise _input_error("input.limit", "Document exceeds the depth or node limit.")
        if isinstance(value, dict):
            if any(not isinstance(key, str) for key in value):
                raise _input_error("input.type", "Mapping keys must be strings.")
            for key in value:
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError as error:
                    raise _input_error("input.encoding", "Mapping keys must contain valid Unicode scalar values.") from error
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise _input_error("input.number", "Non-finite numbers are not supported.")
        elif isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as error:
                raise _input_error("input.encoding", "Strings must contain valid Unicode scalar values.") from error
        elif value is not None and type(value) not in (str, int, bool):
            raise _input_error("input.type", "Only JSON-compatible values are supported.")


def _json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate mapping key: {key}")
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError(f"Non-finite number: {value}")


def read_document(text: str, format: Literal["yaml", "json", "rsk"] = "yaml") -> object:
    """Read JSON-compatible data without semantic validation; raises DocumentError."""
    if format not in ("yaml", "json", "rsk"):
        raise _input_error("input.format", "Supported source formats are yaml, json and rsk, not .rsp.")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise _input_error("input.encoding", str(error)) from error
    if size > MAX_BYTES:
        raise _input_error("input.limit", f"Source exceeds {MAX_BYTES} bytes.")
    try:
        if format == "rsk":
            document = read_rsk(text)
        elif format == "json":
            document = json.loads(text, object_pairs_hook=_json_pairs, parse_constant=_nonfinite)
        else:
            document = yaml.load(text, Loader=_Loader)
    except RskError as error:
        raise DocumentError(Diagnostic(
            "error", "input.syntax", "", error.message, error.line, error.column,
        )) from error
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        raise DocumentError(Diagnostic(
            "error", "input.syntax", "", str(error),
            mark.line + 1 if mark else None, mark.column + 1 if mark else None,
        )) from error
    except json.JSONDecodeError as error:
        raise DocumentError(Diagnostic(
            "error", "input.syntax", "", error.msg, error.lineno, error.colno,
        )) from error
    except (ValueError, RecursionError) as error:
        raise _input_error("input.syntax", str(error)) from error
    _check_tree(document)
    return document


@lru_cache(maxsize=1)
def vocabulary() -> tuple[dict, dict]:
    """The packaged predicate and object-type registries (spec v0.2)."""
    folder = files("robot_skills").joinpath("vocabulary")
    predicates = yaml.load(folder.joinpath("predicates.yaml").read_text(encoding="utf-8"), Loader=_Loader)
    types = yaml.load(folder.joinpath("object-types.yaml").read_text(encoding="utf-8"), Loader=_Loader)
    return predicates["predicates"], types["types"]


@lru_cache(maxsize=1)
def capability_registry() -> tuple[dict, dict]:
    """The packaged capability and action-verb registry (spec v0.2): (capabilities, verbs)."""
    text = files("robot_skills").joinpath("vocabulary", "capabilities.yaml").read_text(encoding="utf-8")
    registry = yaml.load(text, Loader=_Loader)
    return registry["capabilities"], registry["verbs"]


def type_ancestors(name: str) -> list[str]:
    """The type followed by its parents up to Object; empty if unknown."""
    types = vocabulary()[1]
    chain = []
    while name in types and name not in chain:
        chain.append(name)
        name = types[name].get("parent")
    return chain


BUILTIN_FAILURES = (
    "precondition", "not-achieved", "timeout", "aborted", "cancelled",
    "no-branch", "lost-observation",
)


@lru_cache(maxsize=2)
def _schema_validator(name: str = "skill") -> Draft202012Validator:
    schema = json.loads(files("robot_skills").joinpath(f"{name}.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


class _Checks:
    def __init__(self, document: dict):
        self.document = document
        self.diagnostics: list[Diagnostic] = []
        self.references: set[str] = set()
        self.used: set[str] = set()
        self._objects(document["objects"])

    def add(self, code: str, path: str, message: str, severity="error"):
        self.diagnostics.append(Diagnostic(severity, code, path, message))

    def _objects(self, objects: dict, prefix=""):
        for name, value in objects.items():
            ref = f"{prefix}.{name}" if prefix else name
            self.references.add(ref)
            type_name = value["type"] if isinstance(value, dict) else value
            pointer = "/objects/" + "/parts/".join(ref.split("."))
            self.known_type(type_name, pointer + ("/type" if isinstance(value, dict) else ""))
            if isinstance(value, dict):
                self._objects(value.get("parts", {}), ref)

    def known_type(self, name: str, path: str):
        if not type_ancestors(name):
            self.add("type.unknown", path, f"Type is not in the object type registry yet: {name}", "warning")

    def hands(self, node: dict) -> set[str]:
        """Hands named anywhere in a plan subtree (with: and hand:)."""
        found: set[str] = set()
        stack = [node]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                for key, value in item.items():
                    if key in ("with", "hand") and value in ("left", "right"):
                        found.add(value)
                    else:
                        stack.append(value)
            elif isinstance(item, list):
                stack.extend(item)
        return found

    def ref(self, value: str, path: str):
        if value not in self.references:
            self.add("reference.object", path, f"Undeclared object or part: {value}")

    def quantity(self, text: str, units: set[str], path: str, *, comparator="", positive=True):
        match = re.fullmatch(re.escape(comparator) + r"\s*" + QUANTITY.pattern, text.strip())
        if not match or match[2] not in units:
            self.add("quantity.unit", path, f"Expected {comparator + ' ' if comparator else ''}a quantity in {', '.join(sorted(units))}.")
        else:
            try:
                number = Decimal(match[1])
            except InvalidOperation:
                self.add("quantity.value", path, "Quantity exponent is outside the supported numeric range.")
                return
            if positive and number <= 0:
                self.add("quantity.value", path, "Quantity must be greater than zero.")

    def condition(self, text: str, path: str):
        try:
            _Condition(text, self, path).parse()
        except ValueError as error:
            self.add("condition.syntax", path, str(error))

    def node(self, node: dict, path: str):
        kind, value = next(iter(node.items()))
        path += "/" + kind
        if kind in ("sequence", "fallback", "parallel"):
            for index, child in enumerate(value):
                self.node(child, f"{path}/{index}")
            if kind == "parallel":
                claimed: dict[str, int] = {}
                for index, child in enumerate(value):
                    for hand in sorted(self.hands(child)):
                        if hand in claimed:
                            self.add("parallel.resource", f"{path}/{index}",
                                     f"The {hand} hand is already used by branch {claimed[hand]}; parallel branches cannot share a hand.")
                        else:
                            claimed[hand] = index
        elif kind in ("retry", "repeat"):
            for index, child in enumerate(value["do"]):
                self.node(child, f"{path}/do/{index}")
        elif kind == "select":
            for index, branch in enumerate(value["branches"]):
                self.condition(branch["when"], f"{path}/branches/{index}/when")
                self.node(branch["do"], f"{path}/branches/{index}/do")
            if "else" in value:
                self.node(value["else"], path + "/else")
        elif kind == "check":
            self.condition(value, path)
        elif kind == "wait":
            self.quantity(value, {"s", "ms"}, path)
        elif kind == "say":
            return
        elif kind == "use":
            if self.document["rs"] == "0.1":
                if "version" not in value:
                    self.add("dependency.range", path, "rs 0.1 calls need a version range.")
                elif not _valid_range(value["version"]):
                    self.add("dependency.range", path + "/version", "Expected space-separated terms such as >=1.0 <2.0 or ^1.2.")
            else:
                if "version" in value or "id" in value:
                    self.add("dependency.inline", path, "In rs 0.2 the ID and version range belong in the uses section, not the call.")
                if value["skill"] not in self.document.get("uses", {}):
                    self.add("dependency.undeclared", path + "/skill", f"Skill is not listed in uses: {value['skill']}")
                self.used.add(value["skill"])
            if "target" in value:
                self.ref(value["target"], path + "/target")
            if "within" in value:
                self.quantity(value["within"], {"s", "ms"}, path + "/within")
            reasons = set()
            for index, handler in enumerate(value.get("on_fail", [])):
                if handler["reason"] in reasons:
                    self.add("failure.duplicate", f"{path}/on_fail/{index}/reason",
                             f"Failure reason handled more than once: {handler['reason']}")
                reasons.add(handler["reason"])
                self.node(handler["do"], f"{path}/on_fail/{index}/do")
            self.add("dependency.unresolved", path, "Dependency is not resolved or validated by this local validator.", "warning")
        else:
            for field in ("what", "to", "about", "in"):
                if field in value:
                    self.ref(value[field], path + "/" + field)
            if "motion" in value and value["motion"] not in self.document.get("motions", {}):
                self.add("reference.motion", path + "/motion", f"Unknown motion: {value['motion']}")
            if "within" in value:
                self.quantity(value["within"], {"s", "ms"}, path + "/within")
            if "by" in value:
                units = {"deg", "rad"} if kind in ("rotate", "orient") else {"m", "mm"}
                self.quantity(value["by"], units, path + "/by", positive=False)
            caps = {}
            for field, unit in (("force", "N"), ("torque", "Nm")):
                if field in value:
                    caps[field] = self.limit(value[field], field, unit, path + "/" + field)
            if "expect" in value:
                self.expect(value["expect"], caps, path + "/expect")
            for event, reason in value.get("fail_on", {}).items():
                if event == "limit" and not caps:
                    self.add("failure.limit", f"{path}/fail_on/limit",
                             "fail_on limit needs a force or torque cap on the same action.")
                if reason not in self.document.get("failures", []):
                    self.add("failure.undeclared", f"{path}/fail_on/{event}",
                             f"Failure reason is not listed in failures: {reason}")

    def motion(self, name: str, motion: dict, path: str):
        data = self.document.get("data", {})
        fields = {"dmp": ("weights",), "promp": ("mean", "spread"),
                  "spline": ("points",), "force": ("points",)}[motion["kind"]]
        blocks = {}
        for field in fields:
            block = data.get(motion[field][1:])
            if block is None:
                self.add("reference.data", f"{path}/{field}", f"Unknown data block: {motion[field]}")
                return
            blocks[field] = block
        if motion["kind"] in ("dmp", "promp"):
            for field, block in blocks.items():
                if block["count"] != motion["dims"] * motion["basis"]:
                    self.add("motion.shape", f"{path}/{field}",
                             f"{motion['kind'].upper()} {field} count must equal dims multiplied by basis.")
                    return
        else:
            block = blocks["points"]
            if block["type"] != "f32":
                self.add("motion.precision", path + "/points", "Spline and force points need f32 so their times stay exact.")
                return
        if any(item.severity == "error" and (item.path.startswith(path) or item.path.startswith("/data/"))
               for item in self.diagnostics):
            return
        try:
            evaluate(motion, data)
        except MotionError as error:
            self.add("motion.data", path, str(error))
        except (ValueError, binascii.Error):
            self.add("motion.data", path, "Motion data could not be decoded.")

    def limit(self, text: str, quantity: str, unit: str, path: str):
        """Check a cap; return its value in N or Nm when known, else None."""
        text = text.strip()
        match = RH_LIMIT.fullmatch(text)
        if not match:
            self.quantity(text, {unit}, path, comparator="<=")
            number = re.fullmatch(r"<=\s*" + QUANTITY.pattern, text)
            try:
                return Decimal(number[1]) if number and number[2] == unit else None
            except InvalidOperation:
                return None
        action, size, size_unit, level = match.groups()
        if RH_PROFILE not in {item["name"] for item in self.document.get("profiles", [])}:
            self.add("profile.missing", path, f"rh. references need profiles to list {RH_PROFILE}.")
        if action not in RH_ACTIONS:
            self.add("profile.action", path, f"Unknown {RH_PROFILE} action: {action}")
            return None
        kind, weak, reasonable = RH_ACTIONS[action]
        if level not in ("weak", "reasonable"):
            self.add("profile.level", path, "Expected level weak or reasonable.")
            return None
        if kind != quantity:
            self.add("profile.quantity", path, f"rh.{action} is a {kind} value and cannot cap {quantity}.")
            return None
        value = weak if level == "weak" else reasonable
        if action in RH_SCALED:
            if size is None:
                self.add("profile.diameter", path, f"rh.{action} needs a diameter, such as rh.{action}(d: 28 mm).{level}.")
                return None
            try:
                millimetres = Decimal(size) * (1000 if size_unit == "m" else 1)
            except InvalidOperation:
                self.add("quantity.value", path, "Quantity exponent is outside the supported numeric range.")
                return None
            low, high = RH_DIAMETER_RANGE_MM
            if not low <= millimetres <= high:
                self.add("profile.diameter", path, f"Diameter must be between {low} mm and {high} mm.")
                return None
            return value * millimetres / RH_REFERENCE_DIAMETER_MM
        if size is not None:
            self.add("profile.diameter", path, f"rh.{action} does not take a diameter.")
            return None
        return value

    def expect(self, text: str, caps: dict, path: str):
        match = EXPECT.fullmatch(text.strip())
        if not match or match[3] != {"force": "N", "torque": "Nm"}[match[1]]:
            self.add("quantity.unit", path, "Expected force ~ <number> N or torque ~ <number> Nm.")
            return
        try:
            number = Decimal(match[2])
        except InvalidOperation:
            self.add("quantity.value", path, "Quantity exponent is outside the supported numeric range.")
            return
        if number <= 0:
            self.add("quantity.value", path, "Quantity must be greater than zero.")
        cap = caps.get(match[1])
        if cap is not None and number > cap:
            self.add("limit.expect", path, "Expected value is above the action's cap.")

    def data(self):
        for name, block in self.document.get("data", {}).items():
            path = "/data/" + name
            kind = block["type"]
            format, size = {"f16": ("e", 2), "f32": ("f", 4), "i16": ("h", 2)}[kind]
            if "b64" in block:
                try:
                    raw = base64.b64decode(block["b64"], validate=True)
                except (ValueError, binascii.Error):
                    self.add("data.encoding", path + "/b64", "Expected strict base64, not placeholder weights.")
                    continue
                if len(raw) != block["count"] * size:
                    self.add("data.count", path + "/b64", "Decoded byte length does not match count and numeric type.")
                    continue
                if kind != "i16" and any(not math.isfinite(item[0]) for item in struct.iter_unpack("<" + format, raw)):
                    self.add("data.number", path + "/b64", "Decoded floating-point values must be finite.")
            else:
                if len(block["values"]) != block["count"]:
                    self.add("data.count", path + "/values", "Number of values does not match count.")
                for index, number in enumerate(block["values"]):
                    try:
                        if kind == "i16":
                            if int(number) != number:
                                raise ValueError("i16 requires an integer")
                            number = int(number)
                        struct.pack("<" + format, number)
                    except (OverflowError, struct.error, ValueError):
                        self.add("data.number", f"{path}/values/{index}", f"Value is not representable as {kind}.")

    def run(self) -> list[Diagnostic]:
        needs = set()
        for index, need in enumerate(self.document["needs"]):
            capability = need.split()[0]
            if capability in needs:
                self.add("capability.duplicate", f"/needs/{index}", f"Capability declared more than once: {capability}")
            if capability not in CAPABILITIES:
                self.add("capability.unknown", f"/needs/{index}", f"Unknown starter capability: {capability}")
            needs.add(capability)
        for field in ("pre", "effect"):
            for index, value in enumerate(self.document[field]):
                self.condition(value, f"/{field}/{index}")
        self.condition(self.document["success"]["when"], "/success/when")
        self.quantity(self.document["success"]["within"], {"s", "ms"}, "/success/within")
        if "abort" in self.document:
            self.condition(self.document["abort"], "/abort")
        else:
            self.add("contract.abort", "/abort", "No abort condition is declared.", "warning")
        for name, text in self.document.get("limits", {}).items():
            self.quantity(text, {"payload": {"kg"}, "reach": {"m", "mm"}, "grip_force": {"N"}}[name],
                          "/limits/" + name, comparator=">=")
        for index, item in enumerate(self.document.get("profiles", [])):
            if item["name"] != RH_PROFILE:
                self.add("profile.unknown", f"/profiles/{index}/name", f"Unknown reference profile: {item['name']}")
            if not _valid_range(item["version"]):
                self.add("dependency.range", f"/profiles/{index}/version", "Expected space-separated terms such as >=1.0 <2.0 or ^1.2.")
        uses = self.document.get("uses", {})
        if uses and self.document["rs"] == "0.1":
            self.add("dependency.uses", "/uses", "The uses section needs rs 0.2.")
        for name, entry in uses.items():
            if not _valid_range(entry["version"]):
                self.add("dependency.range", f"/uses/{name}/version", "Expected space-separated terms such as >=1.0 <2.0 or ^1.2.")
            if entry["id"] == self.document["id"]:
                self.add("dependency.self", f"/uses/{name}/id", "A skill cannot use itself.")
        self.node(self.document["plan"], "/plan")
        for name in uses:
            if name not in self.used:
                self.add("dependency.unused", f"/uses/{name}", f"Listed in uses but never called: {name}", "warning")
        self.data()
        for name, motion in self.document.get("motions", {}).items():
            path = "/motions/" + name
            self.ref(motion["frame"], path + "/frame")
            self.quantity(motion["duration"], {"s", "ms"}, path + "/duration")
            self.motion(name, motion, path)
        provenance = self.document["provenance"]
        if date.fromisoformat(provenance["modified"]) < date.fromisoformat(provenance["created"]):
            self.add("provenance.dates", "/provenance/modified", "Modified date precedes created date.")
        tested = provenance.get("tested")
        if tested and tested["passed"] > tested["runs"]:
            self.add("provenance.tests", "/provenance/tested/passed", "Passed tests cannot exceed runs.")
        parent = provenance.get("parent")
        if parent and parent["id"] == self.document["id"]:
            self.add("provenance.parent", "/provenance/parent/id", "A variant must have a different ID from its parent.")
        if "requires_ext" in self.document and self.document["rs"] == "0.1":
            self.add("extension.required", "/requires_ext", "requires_ext needs rs 0.2.")
        for index, vendor in enumerate(self.document.get("requires_ext", [])):
            if vendor not in self.document.get("ext", {}):
                self.add("extension.missing", f"/requires_ext/{index}", f"Required extension has no ext block: {vendor}")
            self.add("extension.unsupported", f"/requires_ext/{index}",
                     f"This validator does not understand the required extension {vendor}, so it must refuse the skill.")
        for vendor in self.document.get("ext", {}):
            self.add("extension.unchecked", "/ext/" + vendor, "Extension content is preserved but not semantically validated.", "warning")
        return self.diagnostics


@lru_cache(maxsize=1)
def _predicate_arguments() -> dict:
    kinds = {"object": "ref", "type": "type", "hand": "hand"}
    return {name: tuple(kinds[kind] for kind in entry["args"]) for name, entry in vocabulary()[0].items()}


class _Condition:
    """Small predicate/measurement parser; no evaluation or inferred truth."""

    token = re.compile(
        rf"\s*(>=|<=|==|>|<|!=|{NUMBER}|[A-Za-z][A-Za-z0-9.-]*|[(),])"
    )
    @property
    def predicates(self) -> dict:
        return _predicate_arguments()

    def __init__(self, text: str, checks: _Checks, path: str):
        self.checks, self.path = checks, path
        self.tokens = []
        self.index = 0
        self.depth = 0
        offset = 0
        while offset < len(text.rstrip()):
            match = self.token.match(text, offset)
            if not match:
                raise ValueError(f"Invalid condition token near character {offset + 1}.")
            self.tokens.append(match[1])
            offset = match.end()

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def take(self, expected=None):
        value = self.peek()
        if value is None or expected is not None and value != expected:
            raise ValueError(f"Expected {expected or 'a token'}, found {value!r}.")
        self.index += 1
        return value

    def parse(self):
        self.expression("or")
        if self.peek() is not None:
            raise ValueError(f"Unexpected token: {self.peek()}")

    def expression(self, operator):
        def child():
            self.expression("and") if operator == "or" else self.atom()
        child()
        while self.peek() == operator:
            self.take()
            child()

    def atom(self):
        # Iterative "not" avoids recursion proportional to untrusted input.
        while self.peek() == "not":
            self.take()
        if self.peek() == "(":
            self.take()
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise ValueError("Condition nesting exceeds the profile limit.")
            self.expression("or")
            self.take(")")
            self.depth -= 1
            return
        name = self.take()
        if name in ("force", "torque"):
            comparator, number, unit = self.take(), self.take(), self.take()
            if comparator not in (">", ">=", "<", "<=", "==", "!=") or not re.fullmatch(NUMBER, number):
                raise ValueError("Expected a numeric force or torque comparison.")
            expected_unit = "N" if name == "force" else "Nm"
            if unit != expected_unit:
                raise ValueError(f"{name} requires {expected_unit}.")
            return
        if name not in self.predicates:
            raise ValueError(f"Unsupported predicate: {name}")
        self.take("(")
        for index, kind in enumerate(self.predicates[name]):
            if index:
                self.take(",")
            value = self.take()
            if kind == "ref":
                if not re.fullmatch(REFERENCE, value):
                    raise ValueError(f"Expected an object reference, found {value!r}.")
                self.checks.ref(value, self.path)
            elif kind == "hand" and value not in ("left", "right"):
                raise ValueError(f"{name}() requires left or right for its hand argument.")
            elif kind == "type":
                if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", value):
                    raise ValueError(f"{name}() requires a CamelCase type as its second argument.")
                self.checks.known_type(value, self.path)
        self.take(")")


def validate_document(document: object) -> ValidationResult:
    """Validate a JSON-compatible data tree without mutating or executing it."""
    try:
        _check_tree(document)
    except DocumentError as error:
        return ValidationResult((error.diagnostic,))
    if isinstance(document, dict) and "robot" in document and "skill" not in document:
        return _validate_robot(document)
    errors = sorted(
        _schema_validator().iter_errors(document),
        key=lambda error: (_pointer(error.absolute_path), error.message),
    )
    if errors:
        return ValidationResult(tuple(
            Diagnostic("error", "schema." + str(error.validator), _pointer(error.absolute_path), error.message)
            for error in errors
        ))
    return ValidationResult(tuple(_Checks(document).run()))


VERBS = {
    "store", "stack", "retrieve", "separate", "allocate", "combine", "sort",
    "rotate", "shift", "orient", "position", "order", "guide", "convey",
    "hold", "release", "clamp", "unclamp", "inspect", "measure", "count",
    "apply", "walk", "look-at", "say", "wait",
}


def _validate_robot(document: dict) -> ValidationResult:
    errors = sorted(
        _schema_validator("robot").iter_errors(document),
        key=lambda error: (_pointer(error.absolute_path), error.message),
    )
    if errors:
        return ValidationResult(tuple(
            Diagnostic("error", "schema." + str(error.validator), _pointer(error.absolute_path), error.message)
            for error in errors
        ))
    diagnostics = []
    if document["rs"] != "0.1" and not SEMVER.fullmatch(document["version"]):
        diagnostics.append(Diagnostic("error", "robot.version", "/version", "Robot profile versions are semantic versions such as 1.0.0."))
    seen = set()
    for index, item in enumerate(document["has"]):
        capability = item.split()[0]
        if capability in seen:
            diagnostics.append(Diagnostic("error", "capability.duplicate", f"/has/{index}", f"Capability listed more than once: {capability}"))
        if capability not in CAPABILITIES:
            diagnostics.append(Diagnostic("error", "capability.unknown", f"/has/{index}", f"Unknown starter capability: {capability}"))
        seen.add(capability)
    units = {"payload": {"kg"}, "reach": {"m", "mm"}, "grip_force": {"N"}}
    for name, text in document.get("limits", {}).items():
        match = QUANTITY.fullmatch(text.strip())
        if not match or match[2] not in units[name]:
            diagnostics.append(Diagnostic("error", "quantity.unit", "/limits/" + name, f"Expected a quantity in {', '.join(sorted(units[name]))}."))
    if isinstance(document.get("actions"), list):
        for index, verb in enumerate(document["actions"]):
            if verb not in VERBS:
                diagnostics.append(Diagnostic("error", "robot.action", f"/actions/{index}", f"Unknown action verb: {verb}"))
    for vendor in document.get("ext", {}):
        diagnostics.append(Diagnostic("warning", "extension.unchecked", "/ext/" + vendor, "Extension content is preserved but not semantically validated."))
    return ValidationResult(tuple(diagnostics))


def validate_text(text: str, format: Literal["yaml", "json", "rsk"] = "yaml") -> ValidationResult:
    try:
        document = read_document(text, format)
    except DocumentError as error:
        return ValidationResult((error.diagnostic,))
    return validate_document(document)


FORMATS_BY_SUFFIX = {".yaml": "yaml", ".yml": "yaml", ".json": "json", ".rsk": "rsk"}


def validate_file(path: str | Path) -> ValidationResult:
    path = Path(path)
    format = FORMATS_BY_SUFFIX.get(path.suffix.lower())
    if format is None:
        return ValidationResult((Diagnostic("error", "input.format", "", "Expected a .rsk, .yaml, .yml or .json file; .rsp packets are not implemented yet."),))
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise _input_error("input.limit", f"Source exceeds {MAX_BYTES} bytes.")
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        return ValidationResult((Diagnostic("error", "input.read", "", str(error)),))
    except DocumentError as error:
        return ValidationResult((error.diagnostic,))
    return validate_text(text, format)


def write_document(document: object, format: Literal["yaml", "json", "rsk"] = "yaml") -> str:
    """Validate then serialize source data; does not preserve comments or signatures."""
    if format not in ("yaml", "json", "rsk"):
        raise _input_error("input.format", "Supported output formats are yaml, json and rsk.")
    result = validate_document(document)
    if not result.valid:
        raise DocumentError(next(item for item in result.diagnostics if item.severity == "error"))
    if format == "rsk":
        text = write_rsk(document)
    elif format == "json":
        text = json.dumps(document, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
    else:
        text = yaml.dump(document, Dumper=_Dumper, sort_keys=False, allow_unicode=False)
    # Serialized output must satisfy the same input size and type constraints.
    read_document(text, format)
    return text
