"""Capability matching (spec v0.2, "Capability matching").

Matching has two stages:

1. ``match(skill, robot)`` is the **catalogue match**. It uses only the
   skill and the robot profile, so a library can run it without a robot. It
   checks the declared needs, the hands the plan names, each action verb,
   force caps, the skill's minimum limits and, through a resolver, every
   called skill. ``select`` and ``fallback`` branches are reported one by
   one, so a chooser skill can be partly usable on a simpler robot.
2. ``preflight(skill, body)`` is the **runtime check**, run by the robot just
   before starting. It asks the body adapter whether the body is ready,
   whether each object and hand can be found, whether every ``pre``
   condition is true, and that no ``abort`` condition is already true.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .body import Body, State, Tri
from .validator import (
    FORMATS_BY_SUFFIX,
    NUMBER,
    QUANTITY,
    capability_registry,
    read_document,
    validate_document,
)
from .versions import SEMVER, parse_range, satisfies

OK, UNKNOWN, MISSING = 0, 1, 2
STATUS_NAMES = {OK: "ok", UNKNOWN: "unchecked", MISSING: "missing"}
HANDS = ("left", "right")
FORCE_FIELDS = ("force", "torque", "expect")
CONTROL = ("sequence", "parallel", "fallback", "select", "retry", "repeat")
UNIT_SCALE = {"kg": 1.0, "m": 1.0, "mm": 0.001, "N": 1.0}

Resolver = Callable[[str, str], "dict | None"]


class MatchError(ValueError):
    """The skill or robot profile is not valid, so it cannot be matched."""


@dataclass(frozen=True)
class Issue:
    code: str
    path: str
    message: str
    subject: str = field(default="", compare=False)   # for de-duplication, such as "ArmMotion x2"

    def to_dict(self) -> dict:
        return {"code": self.code, "path": self.path, "message": self.message}


@dataclass
class Branch:
    """One alternative of a select or fallback, or one on fail handler."""
    path: str
    label: str
    status: int
    issues: list[Issue]

    def to_dict(self) -> dict:
        return {"path": self.path, "label": self.label, "status": STATUS_NAMES[self.status],
                "issues": [issue.to_dict() for issue in self.issues]}


@dataclass
class MatchReport:
    skill: str
    version: str
    robot: str
    status: str                      # match, partial, unchecked or no-match
    missing: list[Issue] = field(default_factory=list)
    unchecked: list[Issue] = field(default_factory=list)
    branches: list[Branch] = field(default_factory=list)
    dependencies: dict[str, "MatchReport | None"] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        """At least one complete path through the plan is known to work on this robot."""
        return self.status in ("match", "partial")

    def summary(self) -> str:
        alternatives = [b for b in self.branches if not b.label.startswith("on fail")]
        text = f"{self.skill} {self.version} on {self.robot}: {self.status}"
        if alternatives:
            usable = sum(1 for b in alternatives if b.status == OK)
            text += f" ({usable} of {len(alternatives)} alternatives usable)"
        return text

    def to_dict(self) -> dict:
        return {
            "skill": self.skill, "version": self.version, "robot": self.robot, "status": self.status,
            "missing": [i.to_dict() for i in self.missing],
            "unchecked": [i.to_dict() for i in self.unchecked],
            "branches": [b.to_dict() for b in self.branches],
            "dependencies": {name: None if report is None else report.to_dict()
                             for name, report in self.dependencies.items()},
        }


# ------------------------------------------------------------ capabilities

def parse_capability(text: str) -> tuple[str, int]:
    """'ArmMotion x2' -> ('ArmMotion', 2)."""
    name, _, count = text.partition(" x")
    return name.strip(), int(count) if count else 1


def robot_capabilities(robot: dict) -> dict[str, int]:
    """Capabilities a robot has, with counts, after SRDL-style inference."""
    registry = capability_registry()[0]
    counts: dict[str, int] = {}
    for item in robot["has"]:
        name, count = parse_capability(item)
        counts[name] = max(counts.get(name, 0), count)
    for name, count in list(counts.items()):
        # A listed capability brings its parts: Grasping x2 means two arms with grippers.
        for need in registry.get(name, {}).get("needs", []):
            dependency, per_set = parse_capability(need)
            counts[dependency] = max(counts.get(dependency, 0), count * per_set)
    changed = True
    while changed:
        changed = False
        for name, entry in registry.items():
            inferred = counts.get(name, 0)
            if "needs" in entry:
                sets = []
                for need in entry["needs"]:
                    dependency, per_set = parse_capability(need)
                    sets.append(counts.get(dependency, 0) // per_set)
                inferred = max(inferred, min(sets))
            parent = entry.get("kind_of")
            if parent and counts.get(name, 0) > counts.get(parent, 0):
                counts[parent] = counts[name]
                changed = True
            if inferred > counts.get(name, 0):
                counts[name] = inferred
                changed = True
    return {name: count for name, count in counts.items() if count > 0}


def _si(text: str) -> float | None:
    match = QUANTITY.fullmatch(text.strip().lstrip("<>=").strip())
    if not match or match[2] not in UNIT_SCALE:
        return None
    return float(match[1]) * UNIT_SCALE[match[2]]


def hands_named(node: object) -> set[str]:
    """Hands named in a plan by with: and hand: (calls to other skills included)."""
    found, stack = set(), [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in ("with", "hand") and value in HANDS:
                    found.add(value)
                else:
                    stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return found


# ---------------------------------------------------------------- matching

class _Matcher:
    def __init__(self, robot: dict, resolve: Resolver | None, stack: tuple[str, ...] = ()):
        self.robot = robot
        self.caps = robot_capabilities(robot)
        self.resolve = resolve
        self.stack = stack

    def need(self, capability: str, count: int, path: str, why: str) -> list[Issue]:
        have = self.caps.get(capability, 0)
        if have >= count:
            return []
        wanted = capability + (f" x{count}" if count > 1 else "")
        held = f"has x{have}" if have else "does not have it"
        return [Issue("capability.missing", path, f"{why} needs {wanted}; the robot {held}.", wanted)]

    def match(self, skill: dict) -> MatchReport:
        report = MatchReport(skill["skill"], skill["version"], f"{self.robot['robot']} {self.robot['version']}", "match")
        root: list[Issue] = []
        declared: dict[str, int] = {}
        for index, item in enumerate(skill["needs"]):
            name, count = parse_capability(item)
            declared[name] = count
            root += self.need(name, count, f"/needs/{index}", "The skill")
        hands = sorted(hands_named(skill["plan"]))
        for capability in ("ArmMotion", "GripperMotion"):
            if hands and declared.get(capability, 0) < len(hands):
                root += self.need(capability, len(hands), "/plan", f"Using the {' and '.join(hands)} hands")
        unknown: list[Issue] = []
        limits = self.robot.get("limits", {})
        for name, text in skill.get("limits", {}).items():
            wanted = _si(text)
            if name not in limits:
                unknown.append(Issue("limit.unstated", f"/limits/{name}",
                                     f"The robot profile does not state its {name}; check it before running."))
            elif wanted is not None and (_si(limits[name]) or 0.0) < wanted:
                root.append(Issue("limit.short", f"/limits/{name}",
                                  f"The skill needs {name} {text.strip()}; the robot has {limits[name]}."))
        status, issues = self.node(skill, skill["plan"], "/plan", report)
        missing = root + [i for i in issues if status == MISSING]
        unknown += [i for i in issues if status == UNKNOWN]
        report.missing = _unique(missing)
        report.unchecked = _unique(unknown)
        if report.missing:
            report.status = "no-match"
        elif report.unchecked:
            report.status = "unchecked"
        elif any(branch.status != OK for branch in report.branches):
            report.status = "partial"
        return report

    def node(self, skill: dict, node: dict, path: str, report: MatchReport) -> tuple[int, list[Issue]]:
        kind, value = next(iter(node.items()))
        path += "/" + kind
        if kind in ("sequence", "parallel"):
            return _all([self.node(skill, child, f"{path}/{i}", report) for i, child in enumerate(value)])
        if kind in ("retry", "repeat"):
            return _all([self.node(skill, child, f"{path}/do/{i}", report) for i, child in enumerate(value["do"])])
        if kind in ("select", "fallback"):
            options = []
            if kind == "select":
                for i, branch in enumerate(value["branches"]):
                    options.append((f"{path}/branches/{i}", "when " + branch["when"], branch["do"]))
                if "else" in value:
                    options.append((path + "/else", "else", value["else"]))
            else:
                options = [(f"{path}/{i}", f"option {i + 1}", child) for i, child in enumerate(value)]
            results = []
            for option_path, label, child in options:
                status, issues = self.node(skill, child, option_path, report)
                report.branches.append(Branch(option_path, label, status, issues))
                results.append((status, issues))
            return _any(results)
        if kind in ("check", "wait"):
            return OK, []
        if kind == "use":
            result = self.call(skill, value, path, report)
            for i, handler in enumerate(value.get("on_fail", [])):
                handler_path = f"{path}/on_fail/{i}/do"
                status, issues = self.node(skill, handler["do"], handler_path, report)
                report.branches.append(Branch(handler_path, f"on fail({handler['reason']})", status, issues))
            return result
        verbs = capability_registry()[1]
        value = value if isinstance(value, dict) else {}     # say "text"
        issues = []
        for capability in verbs.get(kind, {}).get("needs", []):
            name, count = parse_capability(capability)
            issues += self.need(name, count, path, f"The {kind} action")
        if any(f in value for f in FORCE_FIELDS) or "limit" in value.get("fail_on", {}):
            issues += self.need("ForceSensing", 1, path, f"A force or torque cap on {kind}")
        return (MISSING if issues else OK), issues

    def call(self, skill: dict, value: dict, path: str, report: MatchReport) -> tuple[int, list[Issue]]:
        name = value["skill"]
        entry = skill.get("uses", {}).get(name, {})
        skill_id, version = entry.get("id", value.get("id")), entry.get("version", value.get("version"))
        if skill_id in self.stack:
            return MISSING, [Issue("dependency.cycle", path, f"{name} calls back into a skill already on the call stack.")]
        callee = self.resolve(skill_id, version) if self.resolve and skill_id and version else None
        if callee is not None and (callee.get("id") != skill_id or not satisfies(callee["version"], version)):
            callee = None
        if callee is None:
            report.dependencies.setdefault(name, None)
            return UNKNOWN, [Issue("dependency.unresolved", path, f"{name} {version or ''} was not found, so it is not checked.")]
        inner = _Matcher(self.robot, self.resolve, self.stack + (skill["id"],)).match(callee)
        report.dependencies[name] = inner
        if inner.status == "no-match":
            details = "; ".join(issue.message for issue in inner.missing[:3])
            return MISSING, [Issue("dependency.no-match", path, f"{name} cannot run on this robot: {details}")]
        if inner.status == "unchecked":
            return UNKNOWN, [Issue("dependency.unchecked", path, f"{name} could not be fully checked.")]
        return OK, []


def _all(results: list[tuple[int, list[Issue]]]) -> tuple[int, list[Issue]]:
    status = max((s for s, _ in results), default=OK)
    return status, [issue for s, issues in results if s == status for issue in issues] if status else []


def _any(results: list[tuple[int, list[Issue]]]) -> tuple[int, list[Issue]]:
    status = min((s for s, _ in results), default=MISSING)
    if not results:
        return MISSING, []
    return status, [] if status == OK else [issue for s, issues in results if s == status for issue in issues]


def _unique(issues: list[Issue]) -> list[Issue]:
    seen, result = set(), []
    for issue in issues:
        key = (issue.code, issue.subject) if issue.subject else issue.message
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


def _checked(document: object, kind: str) -> dict:
    result = validate_document(document)
    if not result.valid:
        first = next(item for item in result.diagnostics if item.severity == "error")
        raise MatchError(f"The {kind} is not valid: {first.code} {first.path}: {first.message}")
    if kind == "robot" and "robot" not in document or kind == "skill" and "skill" not in document:
        raise MatchError(f"Expected a {kind} document.")
    return document


def match(skill: dict, robot: dict, resolve: Resolver | None = None) -> MatchReport:
    """Catalogue match of a skill against a robot profile.

    ``resolve(id, range)`` returns a called skill's document or None; without
    it, every called skill is reported as unchecked.
    """
    return _Matcher(_checked(robot, "robot"), resolve).match(_checked(skill, "skill"))


class Library:
    """A resolver over skill files in folders: the highest version of an ID that satisfies the range."""

    def __init__(self, *folders: str | Path):
        self.skills: dict[str, list[dict]] = {}
        for folder in folders:
            for path in sorted(Path(folder).glob("*")):
                form = FORMATS_BY_SUFFIX.get(path.suffix.lower())
                if not form:
                    continue
                try:
                    document = read_document(path.read_text(encoding="utf-8-sig"), form)
                except ValueError:
                    continue
                if isinstance(document, dict) and "skill" in document and validate_document(document).valid:
                    self.skills.setdefault(document["id"], []).append(document)

    def __call__(self, skill_id: str, version: str) -> dict | None:
        parse_range(version)
        found = [d for d in self.skills.get(skill_id, []) if SEMVER.fullmatch(d["version"]) and satisfies(d["version"], version)]
        return max(found, key=lambda d: _version_key(d["version"]), default=None)


def _version_key(text: str) -> tuple[int, int, int]:
    major, minor, patch = re.match(r"(\d+)\.(\d+)\.(\d+)", text).groups()
    return int(major), int(minor), int(patch)


# --------------------------------------------------------------- preflight

@dataclass
class PreflightResult:
    ready: bool
    reason: str | None              # built-in failure reason if not ready: precondition or aborted
    problems: list[Issue]

    def to_dict(self) -> dict:
        return {"ready": self.ready, "reason": self.reason, "problems": [p.to_dict() for p in self.problems]}


def evaluate_condition(text: str, body: Body) -> Tri:
    """Evaluate a condition with three-valued (Kleene) logic, asking the body for each predicate."""
    return _Evaluator(text, body).run()


class _Evaluator:
    token = re.compile(rf"\s*(>=|<=|==|!=|>|<|{NUMBER}|[A-Za-z][A-Za-z0-9.-]*|[(),])")

    def __init__(self, text: str, body: Body):
        self.body, self.tokens, self.index = body, [], 0
        offset, text = 0, text.rstrip()
        while offset < len(text):
            found = self.token.match(text, offset)
            if not found:
                raise ValueError(f"Invalid condition near character {offset + 1}.")
            self.tokens.append(found[1])
            offset = found.end()

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def take(self):
        self.index += 1
        return self.tokens[self.index - 1]

    def run(self) -> Tri:
        value = self.disjunction()
        if self.peek() is not None:
            raise ValueError(f"Unexpected token: {self.peek()}")
        return value

    def disjunction(self) -> Tri:
        value = self.conjunction()
        while self.peek() == "or":
            self.take()
            other = self.conjunction()
            value = Tri.TRUE if Tri.TRUE in (value, other) else Tri.UNKNOWN if Tri.UNKNOWN in (value, other) else Tri.FALSE
        return value

    def conjunction(self) -> Tri:
        value = self.atom()
        while self.peek() == "and":
            self.take()
            other = self.atom()
            value = Tri.FALSE if Tri.FALSE in (value, other) else Tri.UNKNOWN if Tri.UNKNOWN in (value, other) else Tri.TRUE
        return value

    def atom(self) -> Tri:
        negate = False
        while self.peek() == "not":
            self.take()
            negate = not negate
        if self.peek() == "(":
            self.take()
            value = self.disjunction()
            self.take()
        elif self.peek() in ("force", "torque"):
            value = self.measurement(self.take(), self.take(), float(self.take()))
            self.take()   # unit, already checked by the validator
        else:
            name, args = self.take(), []
            self.take()   # (
            while self.peek() != ")":
                token = self.take()
                if token != ",":
                    args.append(token)
            self.take()   # )
            value = self.body.evaluate(name, tuple(args))
        if negate and value != Tri.UNKNOWN:
            value = Tri.FALSE if value == Tri.TRUE else Tri.TRUE
        return value

    def measurement(self, quantity: str, comparator: str, number: float) -> Tri:
        readings = [w for w in (self.body.read_wrench(hand) for hand in HANDS) if w is not None]
        if not readings:
            return Tri.UNKNOWN
        part = slice(0, 3) if quantity == "force" else slice(3, 6)
        value = max(math.hypot(*w[part]) for w in readings)
        compare = {">": value > number, ">=": value >= number, "<": value < number,
                   "<=": value <= number, "==": value == number, "!=": value != number}
        return Tri.TRUE if compare[comparator] else Tri.FALSE


def preflight(skill: dict, body: Body) -> PreflightResult:
    """Runtime check just before a skill starts (spec v0.2, "Capability matching")."""
    _checked(skill, "skill")
    problems: list[Issue] = []
    state = body.status(0).state
    if state in (State.FAULTED, State.HALTED):
        problems.append(Issue("body.state", "/", f"The body is {state.name.lower()}, not ready."))
    for hand in sorted(hands_named(skill["plan"])):
        if body.locate(hand) is None:
            problems.append(Issue("body.effector", "/plan", f"The body cannot find its {hand} hand."))
    for name in skill["objects"]:
        if body.locate(name) is None:
            problems.append(Issue("object.unseen", f"/objects/{name}", f"Cannot locate {name}."))
    for index, text in enumerate(skill["pre"]):
        answer = evaluate_condition(text, body)
        if answer != Tri.TRUE:
            word = "false" if answer == Tri.FALSE else "unknown"
            problems.append(Issue(f"pre.{word}", f"/pre/{index}", f"Precondition is {word}: {text}"))
    reason = "precondition" if problems else None
    if "abort" in skill and evaluate_condition(skill["abort"], body) == Tri.TRUE:
        problems.append(Issue("abort.true", "/abort", f"Abort condition already holds: {skill['abort']}"))
        reason = "aborted"
    return PreflightResult(not problems, reason, problems)


# -------------------------------------------------------------- command line

def _load(path: Path) -> dict:
    form = FORMATS_BY_SUFFIX.get(path.suffix.lower())
    if not form:
        raise MatchError(f"Unsupported file type: {path.suffix}")
    return read_document(path.read_text(encoding="utf-8-sig"), form)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Catalogue match of RS skills against a robot profile.")
    parser.add_argument("robot", type=Path, help="Robot profile (.rsk, YAML or JSON).")
    parser.add_argument("skills", nargs="+", type=Path)
    parser.add_argument("--library", action="append", type=Path, default=[],
                        help="Folder of skills used to resolve calls (may be repeated).")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        robot = _load(args.robot)
        library = Library(*args.library) if args.library else None
        reports = [match(_load(path), robot, library) for path in args.skills]
    except (MatchError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"api_version": 1, "results": [r.to_dict() for r in reports]}, ensure_ascii=True))
    else:
        for report in reports:
            print(report.summary())
            for issue in report.missing:
                print(f"  missing   {issue.path}: {issue.message}")
            for issue in report.unchecked:
                print(f"  unchecked {issue.path}: {issue.message}")
            for branch in report.branches:
                print(f"  branch    {branch.label}: {STATUS_NAMES[branch.status]}")
    return 0 if all(r.usable for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
