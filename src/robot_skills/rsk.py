"""Reader and writer for the RS text form (``.rsk``), spec v0.2 "Grammar".

``read_rsk`` turns source text into the same JSON-compatible data model that
the YAML and JSON forms use, so one validator and one compiler serve every
source form. ``write_rsk`` turns a data model back into canonical text.
The parser is a hand-written recursive-descent parser with one token of
lookahead, so it can be ported directly to Delphi, C or any other language.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .versions import RangeError, canonical_range

MAX_BYTES = 1_048_576
MAX_DEPTH = 64

VERBS = (
    "store", "stack", "retrieve", "separate", "allocate", "combine", "sort",
    "rotate", "shift", "orient", "position", "order", "guide", "convey",
    "hold", "release", "clamp", "unclamp", "inspect", "measure", "count",
    "apply", "walk", "look-at",
)
CONTROLS = ("sequence", "fallback", "parallel")
COUNTED = ("retry", "repeat")
UNITS = ("m", "mm", "deg", "rad", "s", "ms", "N", "Nm", "kg")
NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)")
NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
WORD_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-+@")
OPERATORS = (">=", "<=", "==", "!=", ">", "<", "=", "^", "~")
PUNCTUATION = set("{}()[],:")


class RskError(ValueError):
    """Syntax error with a 1-based source position."""

    def __init__(self, message: str, line: int | None = None, column: int | None = None):
        self.line, self.column = line, column
        where = f" (line {line}, column {column})" if line is not None else ""
        super().__init__(message + where)
        self.message = message


@dataclass
class Token:
    kind: str    # word, string, b64, punct, op, nl, eof
    text: str
    line: int
    column: int
    value: object = None


# ---------------------------------------------------------------- lexer

def _raw_tokens(text: str):
    """Yield (token, first_on_line, indent) for every token, skipping comments."""
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.rstrip("\r")
        indent = len(line) - len(line.lstrip(" \t"))
        position, first = indent, True
        while position < len(line):
            char = line[position]
            column = position + 1
            if char in " \t":
                position += 1
                continue
            if char == "#":
                break
            if char == '"' or (line.startswith('b64"', position)):
                start = position + (3 if char == "b" else 0)
                end = start + 1
                while end < len(line) and line[end] != '"':
                    end += 2 if line[end] == "\\" else 1
                if end >= len(line):
                    raise RskError("Unterminated string.", number, column)
                literal = line[start:end + 1]
                try:
                    value = json.loads(literal)
                except json.JSONDecodeError as error:
                    raise RskError(f"Invalid string escape: {error.msg}.", number, column) from error
                kind = "b64" if char == "b" else "string"
                yield Token(kind, line[position:end + 1], number, column, value), first, indent
                position = end + 1
            elif char in PUNCTUATION and not (
                char == ":" and position > 0 and line[position - 1] in WORD_CHARS
                and position + 1 < len(line) and line[position + 1] in WORD_CHARS
            ):
                yield Token("punct", char, number, column), first, indent
                position += 1
            elif any(line.startswith(op, position) for op in OPERATORS):
                op = next(op for op in OPERATORS if line.startswith(op, position))
                yield Token("op", op, number, column), first, indent
                position += len(op)
            elif char in WORD_CHARS:
                end = position
                while end < len(line) and (
                    line[end] in WORD_CHARS
                    or (line[end] == ":" and end + 1 < len(line) and line[end + 1] in WORD_CHARS)
                ):
                    end += 1
                yield Token("word", line[position:end], number, column), first, indent
                position = end
            else:
                raise RskError(f"Unexpected character {char!r}.", number, column)
            first = False


def tokenize(text: str) -> list[Token]:
    """Tokens with statement breaks ("nl") placed by the v0.2 line rules.

    A line break ends a statement unless a ( or [ is still open, the line ends
    with a comma, or the next line is indented further than the line that
    started the statement (a continuation line). Lines after { or } always
    start a new statement.
    """
    tokens: list[Token] = []
    depth = 0
    statement_indent = 0
    new_statement = True
    for token, first, indent in _raw_tokens(text):
        if first and tokens:
            previous = tokens[-1]
            if previous.kind == "punct" and previous.text == "{":
                new_statement = True
            elif depth == 0 and previous.text != "," and (
                new_statement or indent <= statement_indent
                or (previous.kind == "punct" and previous.text == "}")
            ):
                tokens.append(Token("nl", "", token.line, 1))
                new_statement = True
        if new_statement:
            if first:
                statement_indent = indent
            new_statement = False
        if token.kind == "punct":
            if token.text in "([":
                depth += 1
            elif token.text in ")]":
                depth = max(0, depth - 1)
            else:
                new_statement = token.text in "{}" or new_statement
        tokens.append(token)
    line = tokens[-1].line + 1 if tokens else 1
    tokens.append(Token("eof", "", line, 1))
    return tokens


# --------------------------------------------------------------- parser

class _Parser:
    def __init__(self, text: str):
        self.tokens = tokenize(text)
        self.index = 0
        self.depth = 0
        self.rs = None

    # -- token helpers
    def peek(self, offset=0) -> Token:
        return self.tokens[min(self.index + offset, len(self.tokens) - 1)]

    def next(self) -> Token:
        token = self.peek()
        self.index += 1
        return token

    def error(self, message: str, token: Token | None = None):
        token = token or self.peek()
        raise RskError(message, token.line, token.column)

    def at(self, text: str, kind: str | None = None) -> bool:
        token = self.peek()
        return token.text == text and (kind is None or token.kind == kind) and token.kind not in ("string", "b64")

    def accept(self, text: str) -> bool:
        if self.at(text):
            self.index += 1
            return True
        return False

    def expect(self, text: str) -> Token:
        if not self.at(text):
            found = self.peek().text or self.peek().kind
            self.error(f"Expected {text!r}, found {found!r}.")
        return self.next()

    def word(self, what="a word") -> str:
        token = self.peek()
        if token.kind != "word":
            self.error(f"Expected {what}, found {token.text or token.kind!r}.")
        return self.next().text

    def name(self, what="a name") -> str:
        token = self.peek()
        value = self.word(what)
        if not NAME.fullmatch(value):
            self.error(f"Expected {what} in lower-case words joined by hyphens, found {value!r}.", token)
        return value

    def string(self, what="a quoted string") -> str:
        token = self.peek()
        if token.kind != "string":
            self.error(f"Expected {what}, found {token.text or token.kind!r}.")
        self.index += 1
        return token.value

    def integer(self, what="a whole number") -> int:
        token = self.peek()
        text = self.word(what)
        if not INTEGER.fullmatch(text):
            self.error(f"Expected {what}, found {text!r}.", token)
        return int(text)

    def number(self) -> int | float:
        token = self.peek()
        text = self.word("a number")
        if INTEGER.fullmatch(text):
            return int(text)
        if NUMBER.fullmatch(text):
            return float(text)
        self.error(f"Expected a number, found {text!r}.", token)

    def quantity(self) -> str:
        token = self.peek()
        number = self.word("a number")
        if not NUMBER.fullmatch(number):
            self.error(f"Expected a number, found {number!r}.", token)
        unit_token = self.peek()
        unit = self.word("a unit")
        if unit not in UNITS:
            self.error(f"Unknown unit {unit!r}; use one of {', '.join(UNITS)}.", unit_token)
        return f"{number} {unit}"

    def end_of_statement(self) -> bool:
        return self.peek().kind in ("nl", "eof") or self.at("}", "punct")

    def end_statement(self):
        if self.peek().kind == "nl":
            self.skip_breaks()
        elif not (self.at("}", "punct") or self.peek().kind == "eof"):
            self.error(f"Unexpected {self.peek().text!r}; expected the end of the statement.")

    def skip_breaks(self):
        while self.peek().kind == "nl":
            self.index += 1

    def comma_list(self, item):
        values = [item()]
        while self.accept(","):
            values.append(item())
        return values

    def enter(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            self.error("Nesting exceeds the limit of 64 levels.")

    def leave(self):
        self.depth -= 1

    def block(self, entry):
        """Parse '{' entries '}' calling entry() for each statement."""
        self.expect("{")
        self.enter()
        self.skip_breaks()
        while not self.at("}", "punct"):
            if self.peek().kind == "eof":
                self.error("Missing '}'.")
            entry()
            self.end_statement()
        self.next()
        self.leave()

    # -- shared pieces
    def range_text(self) -> str:
        """Version range terms up to a comma, '(' or the end of the statement."""
        start = self.peek()
        terms = []
        while self.peek().kind in ("op", "word") and not self.at("on"):
            term = ""
            if self.peek().kind == "op":
                term = self.next().text
            term += self.word("a version")
            terms.append(term)
        if not terms:
            self.error("Expected a version range such as >=1.0 <2.0 or ^1.2.", start)
        try:
            return canonical_range(" ".join(terms))
        except RangeError as error:
            self.error(str(error), start)

    def condition(self, stop: tuple[str, ...] = ()) -> str:
        """Collect a condition up to a top-level stop word or the statement end."""
        start = self.peek()
        parts, depth = [], 0
        while not self.end_of_statement():
            token = self.peek()
            if depth == 0 and token.kind in ("word", "punct") and token.text in stop:
                break
            if token.kind in ("string", "b64"):
                self.error("Conditions cannot contain strings.")
            if token.text == "(":
                depth += 1
            elif token.text == ")":
                depth -= 1
            parts.append(self.next().text)
        if not parts:
            self.error("Expected a condition.", start)
        return canonical_condition(" ".join(parts))

    def reference(self, what="an object reference") -> str:
        return self.word(what)

    # -- file
    def file(self) -> dict:
        self.skip_breaks()
        if not self.at("rs"):
            self.error("The first line must be 'rs <major>.<minor>', for example 'rs 0.2'.")
        self.next()
        version = self.peek()
        self.rs = self.word("the RS version")
        if not re.fullmatch(r"[0-9]+\.[0-9]+", self.rs):
            self.error("The RS version must be <major>.<minor>, for example 0.2.", version)
        self.end_statement()
        if self.at("skill"):
            document = self.skill()
        elif self.at("robot"):
            document = self.robot()
        else:
            self.error("Expected 'skill' or 'robot'.")
        self.skip_breaks()
        if self.peek().kind != "eof":
            self.error("Only one skill or robot is allowed per file.")
        return document

    # -- skill
    def skill(self) -> dict:
        self.next()
        document: dict = {"rs": self.rs, "skill": self.name("the skill name")}
        document["version"] = self.word("the skill version")
        sections = {
            "id": self.s_id, "title": self.s_title, "class": self.s_class,
            "tags": self.s_tags, "needs": self.s_needs, "limits": self.s_limits,
            "profile": self.s_profile, "failures": self.s_failures,
            "uses": self.s_uses, "requires-ext": self.s_requires_ext,
            "objects": self.s_objects, "pre": self.s_pre, "effect": self.s_effect,
            "success": self.s_success, "abort": self.s_abort, "plan": self.s_plan,
            "motion": self.s_motion, "data": self.s_data,
            "provenance": self.s_provenance, "ext": self.s_ext,
        }
        repeatable = {"profile", "motion", "data", "ext"}
        seen: set[str] = set()

        def section():
            token = self.peek()
            keyword = token.text if token.kind == "word" else ""
            if keyword not in sections:
                self.error(f"Unknown section {token.text or token.kind!r}.")
            if keyword in seen and keyword not in repeatable:
                self.error(f"Section {keyword!r} appears more than once.")
            seen.add(keyword)
            self.next()
            sections[keyword](document)

        self.block(section)
        return document

    def s_id(self, d):
        d["id"] = self.word("a UUID")

    def s_title(self, d):
        d["title"] = self.string("the title in quotes")

    def s_class(self, d):
        if not self.accept("RS"):
            self.error("A class code starts with RS, for example 'RS 2.1.2'.")
        d["class"] = "RS " + self.word("a class number")

    def s_tags(self, d):
        tags = d.setdefault("tags", [])
        while not self.end_of_statement():
            tags.append(self.word("a facet:value tag"))
            self.accept(",")

    def s_needs(self, d):
        def need():
            text = self.word("a capability")
            if self.peek().kind == "word" and re.fullmatch(r"x[0-9]+", self.peek().text):
                text += " " + self.next().text
            return text
        d["needs"] = self.comma_list(need)

    def s_limits(self, d):
        limits = d.setdefault("limits", {})

        def limit():
            name = self.word("a limit name")
            op = self.peek()
            if op.kind != "op":
                self.error("Expected a comparison such as >=.")
            self.next()
            limits[name] = f"{op.text} {self.quantity()}"
        self.comma_list(limit)

    def s_profile(self, d):
        profiles = d.setdefault("profiles", [])

        def profile():
            profiles.append({"name": self.name("a profile name"), "version": self.range_text()})
        self.comma_list(profile)

    def s_failures(self, d):
        d["failures"] = self.comma_list(lambda: self.name("a failure reason"))

    def s_uses(self, d):
        uses = d["uses"] = {}

        def entry():
            token = self.peek()
            name = self.name("a skill name")
            if name in uses:
                self.error(f"Skill {name!r} is listed twice in uses.", token)
            uses[name] = {"id": self.word("the skill's UUID"), "version": self.range_text()}
        self.block(entry)

    def s_requires_ext(self, d):
        d["requires_ext"] = self.comma_list(lambda: self.name("an extension name"))

    def s_objects(self, d):
        objects = d["objects"] = {}

        def entry():
            token = self.peek()
            name = self.name("an object role")
            if name in objects:
                self.error(f"Object {name!r} is declared twice.", token)
            self.expect(":")
            objects[name] = self.object_type(leaf_as_string=False)
        self.block(entry)

    def object_type(self, leaf_as_string: bool):
        token = self.peek()
        type_name = self.word("a CamelCase type")
        if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", type_name):
            self.error(f"Types are CamelCase, found {type_name!r}.", token)
        if not self.at("{", "punct"):
            return type_name if leaf_as_string else {"type": type_name}
        parts = {}
        self.expect("{")
        self.enter()
        self.skip_breaks()
        self.expect("has")

        def part():
            self.skip_breaks()
            part_token = self.peek()
            name = self.name("a part name")
            if name in parts:
                self.error(f"Part {name!r} is declared twice.", part_token)
            self.expect(":")
            parts[name] = self.object_type(leaf_as_string=True)
        self.comma_list(part)
        self.skip_breaks()
        self.expect("}")
        self.leave()
        return {"type": type_name, "parts": parts}

    def s_pre(self, d):
        d["pre"] = self.comma_list(lambda: self.condition((",",)))

    def s_effect(self, d):
        d["effect"] = self.comma_list(lambda: self.condition((",",)))

    def s_success(self, d):
        when = self.condition(("within",))
        self.expect("within")
        d["success"] = {"when": when, "within": self.quantity()}

    def s_abort(self, d):
        d["abort"] = self.condition()

    def s_plan(self, d):
        d["plan"] = self.node()

    def s_motion(self, d):
        motions = d.setdefault("motions", {})
        token = self.peek()
        name = self.word("a motion name")
        if name in motions:
            self.error(f"Motion {name!r} is declared twice.", token)
        self.expect(":")
        motion = {"kind": self.word("a motion kind")}
        fields = {
            "frame": self.reference, "dims": self.integer, "basis": self.integer,
            "duration": self.quantity, "weights": lambda: self.word("@data-name"),
            "mean": lambda: self.word("@data-name"), "spread": lambda: self.word("@data-name"),
            "points": lambda: self.word("@data-name"),
        }
        self.expect("{")
        self.skip_breaks()
        while not self.at("}", "punct"):
            key_token = self.peek()
            key = self.word("a motion field")
            if key not in fields:
                self.error(f"Unknown motion field {key!r}.", key_token)
            if key in motion:
                self.error(f"Motion field {key!r} appears twice.", key_token)
            motion[key] = fields[key]()
            self.skip_breaks()
        self.next()
        motions[name] = motion

    def s_data(self, d):
        blocks = d.setdefault("data", {})
        token = self.peek()
        name = self.word("a data name")
        if name in blocks:
            self.error(f"Data block {name!r} is declared twice.", token)
        self.expect(":")
        block = {"type": self.word("f16, f32 or i16")}
        self.expect("[")
        block["count"] = self.integer("a count")
        self.expect("]")
        self.expect("=")
        if self.peek().kind == "b64":
            block["b64"] = self.next().value
        else:
            self.expect("[")
            self.skip_breaks()
            values = []
            if not self.at("]"):
                values = self.comma_list(self.number)
            self.expect("]")
            block["values"] = values
        blocks[name] = block

    def s_provenance(self, d):
        provenance = d["provenance"] = {}

        def author():
            name = self.string("the author's name in quotes")
            self.expect("key")
            return {"name": name, "key": self.word("an ed25519: key")}

        def parent():
            result = {}
            simple = {"id": self.word, "version": self.word, "sha256": self.word,
                      "skill": lambda: self.name("a skill name")}
            self.fields(result, simple)
            return result

        def tested():
            result = {}
            simple = {"simulator": self.string, "runs": self.integer, "passed": self.integer,
                      "robots": lambda: self.comma_list(self.string)}
            self.fields(result, simple)
            return result

        self.fields(provenance, {
            "author": author, "created": self.word, "modified": self.word,
            "origin": self.word, "licence": self.word, "robot": self.string,
            "region": self.word, "parent": parent, "tested": tested,
        }, statements=True)

    def fields(self, result: dict, handlers: dict, statements=False):
        """'{' key value ... '}' where each key has its own value parser."""
        self.expect("{")
        self.enter()
        self.skip_breaks()
        while not self.at("}", "punct"):
            token = self.peek()
            key = self.word("a field name")
            if key not in handlers:
                self.error(f"Unknown field {key!r}.", token)
            if key in result:
                self.error(f"Field {key!r} appears twice.", token)
            result[key] = handlers[key]()
            if statements:
                self.end_statement()
            else:
                self.skip_breaks()
        self.next()
        self.leave()

    def s_ext(self, d):
        ext = d.setdefault("ext", {})
        token = self.peek()
        vendor = self.name("a vendor name")
        if vendor in ext:
            self.error(f"Extension {vendor!r} appears twice.", token)
        if not self.at("{", "punct"):
            self.error("An extension's content is a { ... } object.")
        ext[vendor] = self.value()

    def value(self):
        """JSON-like value used inside ext blocks."""
        token = self.peek()
        if token.kind == "string":
            self.next()
            return token.value
        if self.accept("{"):
            self.enter()
            result = {}
            self.skip_breaks()
            while not self.at("}", "punct"):
                key_token = self.peek()
                if key_token.kind == "string":
                    key = self.next().value
                else:
                    key = self.word("a key")
                if key in result:
                    self.error(f"Key {key!r} appears twice.", key_token)
                self.expect(":")
                self.skip_breaks()
                result[key] = self.value()
                self.skip_breaks()
                if not self.accept(","):
                    self.skip_breaks()
                    if not self.at("}", "punct"):
                        self.error("Expected ',' or '}'.")
                self.skip_breaks()
            self.next()
            self.leave()
            return result
        if self.accept("["):
            self.enter()
            result = []
            self.skip_breaks()
            while not self.at("]"):
                result.append(self.value())
                self.skip_breaks()
                if not self.accept(","):
                    break
                self.skip_breaks()
            self.expect("]")
            self.leave()
            return result
        if token.kind == "word":
            if token.text in ("true", "false"):
                self.next()
                return token.text == "true"
            if token.text == "null":
                self.next()
                return None
            return self.number()
        self.error(f"Expected a value, found {token.text or token.kind!r}.")

    # -- plan nodes
    def node(self) -> dict:
        self.enter()
        token = self.peek()
        keyword = token.text if token.kind == "word" else ""
        if keyword in CONTROLS:
            self.next()
            result = {keyword: self.children()}
        elif keyword in COUNTED:
            self.next()
            times = self.integer("a repeat count")
            result = {keyword: {"times": times, "do": self.children()}}
        elif keyword == "select":
            self.next()
            result = {"select": self.select()}
        elif keyword == "use":
            self.next()
            result = {"use": self.use()}
        elif keyword == "check":
            self.next()
            result = {"check": self.condition()}
        elif keyword == "say":
            self.next()
            result = {"say": self.string("the words to say in quotes")}
        elif keyword == "wait":
            self.next()
            result = {"wait": self.quantity()}
        elif keyword in VERBS:
            self.next()
            result = {keyword: self.action()}
        else:
            self.error(f"Expected a plan step (control, use, check or an action verb), found {token.text or token.kind!r}.")
        self.leave()
        return result

    def children(self) -> list:
        nodes = []

        def child():
            nodes.append(self.node())
        self.block(child)
        if not nodes:
            self.error("A block needs at least one step.")
        return nodes

    def select(self) -> dict:
        result: dict = {"branches": []}

        def branch():
            token = self.peek()
            if self.accept("when"):
                when = self.condition((":",))
                self.expect(":")
                result["branches"].append({"when": when, "do": self.node()})
            elif self.accept("else"):
                if "else" in result:
                    self.error("A select has only one else.", token)
                self.expect(":")
                result["else"] = self.node()
            else:
                self.error("Expected 'when' or 'else'.")
        self.block(branch)
        if not result["branches"]:
            self.error("A select needs at least one 'when'.")
        return result

    def use(self) -> dict:
        result: dict = {"skill": self.name("a skill name")}
        if self.peek().kind == "op" or (self.peek().kind == "word" and not self.at("on")):
            result["version"] = self.range_text()
        if self.accept("("):
            fields = {"target": self.reference, "hand": lambda: self.word("left or right"),
                      "id": lambda: self.word("a UUID")}

            def argument():
                token = self.peek()
                key = self.word("an argument name")
                if key not in fields:
                    self.error(f"Unknown argument {key!r}; use target or hand.", token)
                if key in result:
                    self.error(f"Argument {key!r} appears twice.", token)
                self.expect(":")
                result[key] = fields[key]()
            if not self.at(")"):
                self.comma_list(argument)
            self.expect(")")
        if self.accept("within"):
            result["within"] = self.quantity()
        while self.at("on") and self.peek(1).text == "fail":
            self.next()
            self.next()
            self.expect("(")
            reason = self.name("a failure reason")
            self.expect(")")
            self.expect(":")
            result.setdefault("on_fail", []).append({"reason": reason, "do": self.node()})
        return result

    def action(self) -> dict:
        result: dict = {"what": self.reference()}
        for preposition in ("to", "about", "in"):
            if self.accept(preposition):
                result[preposition] = self.reference()
                break
        if self.accept("by"):
            result["by"] = self.quantity()
        while not self.end_of_statement():
            token = self.peek()
            if token.kind != "word":
                self.error(f"Unexpected {token.text!r} in an action.")
            option = self.next().text
            if option in result:
                self.error(f"Option {option!r} appears twice.", token)
            if option == "motion":
                self.expect(":")
                result["motion"] = self.word("a motion name")
            elif option == "with":
                result["with"] = self.word("left or right")
            elif option in ("force", "torque"):
                op = self.peek()
                if op.text != "<=":
                    self.error(f"A {option} cap is written {option} <= value.")
                self.next()
                result[option] = "<= " + self.cap()
            elif option == "within":
                result["within"] = self.quantity()
            elif option == "expect":
                kind = self.word("force or torque")
                self.expect("~")
                result["expect"] = f"{kind} ~ {self.quantity()}"
            elif option == "on":
                event_token = self.peek()
                event = self.word("limit or slip")
                fail_on = result.setdefault("fail_on", {})
                if event in fail_on:
                    self.error(f"'on {event}' appears twice.", event_token)
                self.expect(":")
                self.expect("fail")
                fail_on[event] = self.name("a failure reason")
            else:
                self.error(f"Unknown action option {option!r}.", token)
        return result

    def cap(self) -> str:
        token = self.peek()
        text = self.word("a quantity or an rh. reference")
        if not text.startswith("rh."):
            unit_token = self.peek()
            unit = self.word("a unit")
            if unit not in UNITS:
                self.error(f"Unknown unit {unit!r}.", unit_token)
            if not NUMBER.fullmatch(text):
                self.error(f"Expected a number, found {text!r}.", token)
            return f"{text} {unit}"
        if self.accept("("):
            self.expect("d")
            self.expect(":")
            size = self.quantity()
            self.expect(")")
            level = self.word("the level, such as .reasonable")
            if not level.startswith("."):
                self.error("Expected .weak or .reasonable after the diameter.")
            return f"{text}(d: {size}){level}"
        return text

    # -- robot profile
    def robot(self) -> dict:
        self.next()
        document: dict = {"rs": self.rs, "robot": self.name("the robot name")}
        document["version"] = self.word("the robot profile version")
        seen: set[str] = set()

        def section():
            token = self.peek()
            keyword = self.word("a robot section")
            if keyword in seen:
                self.error(f"Section {keyword!r} appears more than once.", token)
            seen.add(keyword)
            if keyword == "body":
                kind = self.word("urdf or mjcf")
                document["body"] = {kind: self.string("the body file in quotes")}
            elif keyword == "has":
                document["has"] = self.comma_list(lambda: self._capability())
            elif keyword == "limits":
                limits = document["limits"] = {}

                def limit():
                    name = self.word("a limit name")
                    limits[name] = self.quantity()
                self.comma_list(limit)
            elif keyword == "actions":
                if self.accept("all"):
                    document["actions"] = "all"
                else:
                    document["actions"] = self.comma_list(lambda: self.word("a verb"))
            elif keyword == "ext":
                ext = document.setdefault("ext", {})
                ext[self.name("a vendor name")] = self.value()
                seen.discard("ext")
            else:
                self.error(f"Unknown robot section {keyword!r}.", token)
        self.block(section)
        return document

    def _capability(self) -> str:
        text = self.word("a capability")
        if self.peek().kind == "word" and re.fullmatch(r"x[0-9]+", self.peek().text):
            text += " " + self.next().text
        return text


# ------------------------------------------------------ canonical forms

_CONDITION_TOKEN = re.compile(r"\s*(>=|<=|==|!=|>|<|[(),]|[^\s(),<>=!]+)")
_KEYWORDS = {"and", "or", "not"}


def canonical_condition(text: str) -> str:
    """One spelling per condition: f(a, b), single spaces elsewhere."""
    tokens = []
    position, text = 0, text.strip()
    while position < len(text):
        match = _CONDITION_TOKEN.match(text, position)
        if not match:
            return " ".join(text.split())
        tokens.append(match[1])
        position = match.end()
    out = ""
    previous = None
    for token in tokens:
        if previous is None or token in (")", ",") or previous == "(" or (
            token == "(" and previous not in _KEYWORDS and previous not in ("(", ",")
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]*", previous)
        ):
            out += token
        else:
            out += " " + token
        previous = token
    return out


def normalize(document):
    """Return a copy of a skill model with conditions and spacing canonical.

    YAML and JSON authors may space conditions and ranges freely; the RS text
    reader always produces this form, so normalized models compare equal.
    """
    if not isinstance(document, dict):
        return document
    import copy
    result = copy.deepcopy(document)

    def space(text):
        return " ".join(text.split()) if isinstance(text, str) else text

    for key in ("pre", "effect"):
        if isinstance(result.get(key), list):
            result[key] = [canonical_condition(item) if isinstance(item, str) else item for item in result[key]]
    if isinstance(result.get("success"), dict):
        success = result["success"]
        if isinstance(success.get("when"), str):
            success["when"] = canonical_condition(success["when"])
        success["within"] = space(success.get("within"))
    if isinstance(result.get("abort"), str):
        result["abort"] = canonical_condition(result["abort"])
    for item in result.get("profiles", []) if isinstance(result.get("profiles"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("version"), str):
            item["version"] = space(item["version"])
    for entry in (result.get("uses") or {}).values() if isinstance(result.get("uses"), dict) else []:
        if isinstance(entry, dict) and isinstance(entry.get("version"), str):
            entry["version"] = space(entry["version"])
    if isinstance(result.get("limits"), dict):
        result["limits"] = {key: space(value) for key, value in result["limits"].items()}

    def walk(node):
        if not isinstance(node, dict) or len(node) != 1:
            return
        kind, value = next(iter(node.items()))
        if kind in CONTROLS and isinstance(value, list):
            for child in value:
                walk(child)
        elif kind in COUNTED and isinstance(value, dict):
            for child in value.get("do", []):
                walk(child)
        elif kind == "select" and isinstance(value, dict):
            for branch in value.get("branches", []):
                if isinstance(branch.get("when"), str):
                    branch["when"] = canonical_condition(branch["when"])
                walk(branch.get("do"))
            walk(value.get("else"))
        elif kind == "check" and isinstance(value, str):
            node[kind] = canonical_condition(value)
        elif kind == "wait":
            node[kind] = space(value)
        elif kind == "use" and isinstance(value, dict):
            if isinstance(value.get("version"), str):
                value["version"] = space(value["version"])
            if isinstance(value.get("within"), str):
                value["within"] = space(value["within"])
            for handler in value.get("on_fail", []):
                walk(handler.get("do"))
        elif kind in VERBS and isinstance(value, dict):
            for field in ("by", "force", "torque", "expect", "within"):
                if isinstance(value.get(field), str):
                    value[field] = space(value[field])

    walk(result.get("plan"))
    for motion in (result.get("motions") or {}).values() if isinstance(result.get("motions"), dict) else []:
        if isinstance(motion, dict):
            motion["duration"] = space(motion.get("duration"))
    return result


# ---------------------------------------------------------------- API

def read_rsk(text: str) -> dict:
    """Parse RS text into the shared data model; raises RskError."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise RskError(f"Source exceeds {MAX_BYTES} bytes.")
    if text.startswith("﻿"):
        text = text[1:]
    return _Parser(text).file()


# --------------------------------------------------------------- writer

def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _number(value) -> str:
    if isinstance(value, bool):
        raise ValueError("Booleans are not numbers.")
    return repr(value) if isinstance(value, float) else str(value)


def _value(value, indent: str) -> str:
    if isinstance(value, dict):
        if not value:
            return "{}"
        inner = indent + "  "
        items = []
        for key, item in value.items():
            label = key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key) and key not in ("true", "false", "null") else _quote(key)
            items.append(f"{inner}{label}: {_value(item, inner)}")
        return "{\n" + ",\n".join(items) + "\n" + indent + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_value(item, indent) for item in value) + "]"
    if isinstance(value, str):
        return _quote(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return _number(value)


class _Writer:
    def __init__(self):
        self.lines: list[str] = []

    def emit(self, indent: int, text: str):
        self.lines.append("  " * indent + text)

    def object_type(self, value) -> str:
        if isinstance(value, str):
            return value
        if not value.get("parts"):
            return value["type"]
        parts = ", ".join(f"{name} : {self.object_type(part)}" for name, part in value["parts"].items())
        return f"{value['type']} {{ has {parts} }}"

    def node(self, node: dict, indent: int, prefix: str = ""):
        kind, value = next(iter(node.items()))
        pad = "  " * indent
        if kind in CONTROLS or kind in COUNTED:
            head = kind if kind in CONTROLS else f"{kind} {value['times']}"
            children = value if kind in CONTROLS else value["do"]
            self.emit(indent, f"{prefix}{head} {{")
            for child in children:
                self.node(child, indent + 1)
            self.emit(indent, "}")
        elif kind == "select":
            self.emit(indent, f"{prefix}select {{")
            for branch in value["branches"]:
                self.node(branch["do"], indent + 1, f"when {branch['when']}: ")
            if "else" in value:
                self.node(value["else"], indent + 1, "else: ")
            self.emit(indent, "}")
        elif kind == "use":
            text = f"{prefix}use {value['skill']}"
            if "version" in value:
                text += f" {value['version']}"
            args = [f"{key}: {value[key]}" for key in ("id", "target", "hand") if key in value]
            if args:
                text += " (" + ", ".join(args) + ")"
            if "within" in value:
                text += f" within {value['within']}"
            self.emit(indent, text)
            for handler in value.get("on_fail", []):
                self.node(handler["do"], indent + 2, f"on fail({handler['reason']}): ")
        elif kind == "check":
            self.emit(indent, f"{prefix}check {value}")
        elif kind == "say":
            self.emit(indent, f"{prefix}say {_quote(value)}")
        elif kind == "wait":
            self.emit(indent, f"{prefix}wait {value}")
        else:
            text = f"{prefix}{kind} {value['what']}"
            for preposition in ("to", "about", "in"):
                if preposition in value:
                    text += f" {preposition} {value[preposition]}"
            if "by" in value:
                text += f" by {value['by']}"
            if "with" in value:
                text += f" with {value['with']}"
            if "motion" in value:
                text += f" motion: {value['motion']}"
            if "within" in value:
                text += f" within {value['within']}"
            self.emit(indent, text)
            more = pad + "    "
            for option in ("expect", "force", "torque"):
                if option in value:
                    self.lines.append(more + (f"expect {value[option]}" if option == "expect" else f"{option} {value[option]}"))
            for event, reason in value.get("fail_on", {}).items():
                self.lines.append(more + f"on {event}: fail {reason}")

    def skill(self, d: dict) -> str:
        self.emit(0, f"rs {d['rs']}")
        self.emit(0, "")
        self.emit(0, f"skill {d['skill']} {d['version']} {{")
        self.emit(1, f"id {d['id']}")
        self.emit(1, f"title {_quote(d['title'])}")
        self.emit(1, f"class {d['class']}")
        if d.get("tags"):
            self.emit(1, "tags " + " ".join(d["tags"]))
        self.emit(1, "needs " + ", ".join(d["needs"]))
        if d.get("limits"):
            self.emit(1, "limits " + ", ".join(f"{key} {value}" for key, value in d["limits"].items()))
        if d.get("profiles"):
            self.emit(1, "profile " + ", ".join(f"{item['name']} {item['version']}" for item in d["profiles"]))
        if d.get("failures"):
            self.emit(1, "failures " + ", ".join(d["failures"]))
        if d.get("requires_ext"):
            self.emit(1, "requires-ext " + ", ".join(d["requires_ext"]))
        if "uses" in d:
            self.emit(1, "uses {")
            for name, entry in d["uses"].items():
                self.emit(2, f"{name} {entry['id']} {entry['version']}")
            self.emit(1, "}")
        self.emit(1, "objects {")
        for name, value in d["objects"].items():
            self.emit(2, f"{name} : {self.object_type(value)}")
        self.emit(1, "}")
        self.emit(1, "pre " + ", ".join(d["pre"]))
        self.emit(1, "effect " + ", ".join(d["effect"]))
        self.emit(1, f"success {d['success']['when']} within {d['success']['within']}")
        if "abort" in d:
            self.emit(1, f"abort {d['abort']}")
        self.node(d["plan"], 1, "plan ")
        for name, motion in d.get("motions", {}).items():
            fields = " ".join(f"{key} {motion[key]}" for key in ("frame", "dims", "basis", "duration", "weights", "mean", "spread", "points") if key in motion)
            self.emit(1, f"motion {name} : {motion['kind']} {{ {fields} }}")
        for name, block in d.get("data", {}).items():
            head = f"data {name} : {block['type']}[{block['count']}] = "
            if "b64" in block:
                self.emit(1, head + "b64" + _quote(block["b64"]))
            else:
                self.emit(1, head + "[" + ", ".join(_number(value) for value in block["values"]) + "]")
        p = d["provenance"]
        self.emit(1, "provenance {")
        self.emit(2, f"author {_quote(p['author']['name'])} key {p['author']['key']}")
        for key in ("created", "modified", "origin", "licence"):
            self.emit(2, f"{key} {p[key]}")
        if "robot" in p:
            self.emit(2, f"robot {_quote(p['robot'])}")
        if "region" in p:
            self.emit(2, f"region {p['region']}")
        if "parent" in p:
            parts = " ".join(f"{key} {p['parent'][key]}" for key in ("id", "version", "sha256", "skill") if key in p["parent"])
            self.emit(2, f"parent {{ {parts} }}")
        if "tested" in p:
            t = p["tested"]
            robots = ", ".join(_quote(robot) for robot in t["robots"])
            self.emit(2, f"tested {{ simulator {_quote(t['simulator'])} robots {robots} runs {t['runs']} passed {t['passed']} }}")
        self.emit(1, "}")
        for vendor, value in d.get("ext", {}).items():
            self.emit(1, f"ext {vendor} {_value(value, '  ')}")
        self.emit(0, "}")
        return "\n".join(self.lines) + "\n"

    def robot(self, d: dict) -> str:
        self.emit(0, f"rs {d['rs']}")
        self.emit(0, "")
        self.emit(0, f"robot {d['robot']} {d['version']} {{")
        for kind, path in d.get("body", {}).items():
            self.emit(1, f"body {kind} {_quote(path)}")
        self.emit(1, "has " + ", ".join(d["has"]))
        if d.get("limits"):
            self.emit(1, "limits " + ", ".join(f"{key} {value}" for key, value in d["limits"].items()))
        if "actions" in d:
            actions = d["actions"]
            self.emit(1, "actions " + (actions if isinstance(actions, str) else ", ".join(actions)))
        for vendor, value in d.get("ext", {}).items():
            self.emit(1, f"ext {vendor} {_value(value, '  ')}")
        self.emit(0, "}")
        return "\n".join(self.lines) + "\n"


def write_rsk(document: dict) -> str:
    """Write a skill or robot model as canonical RS text (comments are not kept)."""
    writer = _Writer()
    return writer.robot(document) if "robot" in document else writer.skill(document)
