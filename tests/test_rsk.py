"""Tests for the RS text form, version ranges and the v0.2 data-model rules."""

import copy
import subprocess
import sys
import unittest
from pathlib import Path

from robot_skills import (
    DocumentError,
    RangeError,
    RskError,
    canonical_condition,
    normalize,
    parse_range,
    read_document,
    read_rsk,
    satisfies,
    validate_document,
    validate_file,
    validate_text,
    write_document,
    write_rsk,
)
from robot_skills.rsk import tokenize

ROOT = Path(__file__).resolve().parents[1]
V02 = ROOT / "tests" / "fixtures" / "v0.2"
PAIRS = {
    V02 / "position-cup.rsk": V02 / "position-cup.yaml",
    ROOT / "examples" / "skills" / "unscrew-cap.rsk": V02 / "unscrew-cap.yaml",
    ROOT / "examples" / "skills" / "open-container.rsk": V02 / "open-container.yaml",
    ROOT / "examples" / "robots" / "generic-humanoid.rsk": V02 / "generic-humanoid.yaml",
}
ALL_SOURCES = [
    *PAIRS,
    ROOT / "examples" / "skills" / "open-bottle-with-opener.rsk",
    *(ROOT / "tests" / "fixtures").glob("*.yaml"),
    *V02.glob("*.yaml"),
    ROOT / "examples" / "skills" / "open-bottle-with-opener.yaml",
]
KEY = "ed25519:d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"


def load(path: Path):
    form = "rsk" if path.suffix == ".rsk" else "yaml"
    return read_document(path.read_text(encoding="utf-8"), form)


def skill(body: str, rs: str = "0.2") -> str:
    """A minimal valid skill with extra statements in its body."""
    return f"""rs {rs}
skill demo 1.0.0 {{
  id 0192f3a4-7c1e-7b2a-9d4e-5a1f6c3b8e21
  title "Demo"
  class RS 3.4
  needs ArmMotion
  objects {{
    cup : Cup
  }}
  pre reachable(cup)
  effect reachable(cup)
  success reachable(cup) within 1 s
  abort force > 20 N
{body}
  provenance {{
    author "Test" key {KEY}
    created 2026-12-02
    modified 2026-12-02
    origin written
    licence CC-BY-4.0
  }}
}}
"""


class SourceFormTests(unittest.TestCase):
    def test_text_and_yaml_forms_give_the_same_model(self):
        for rsk, yaml in PAIRS.items():
            with self.subTest(file=rsk.name):
                self.assertEqual(normalize(load(yaml)), load(rsk))

    def test_examples_and_fixtures_are_valid(self):
        for path in PAIRS:
            with self.subTest(file=path.name):
                result = validate_file(path)
                self.assertTrue(result.valid, result.to_dict())

    def test_placeholder_bottle_parses_but_fails_validation(self):
        path = ROOT / "examples" / "skills" / "open-bottle-with-opener.rsk"
        self.assertEqual(load(path)["skill"], "open-bottle-with-opener")
        self.assertFalse(validate_file(path).valid)
        self.assertEqual(
            normalize(load(path.with_suffix(".yaml"))),
            load(path),
        )

    def test_every_source_round_trips_through_text(self):
        for path in ALL_SOURCES:
            with self.subTest(file=path.name):
                model = normalize(load(path))
                text = write_rsk(model)
                self.assertEqual(read_rsk(text), model)
                self.assertEqual(write_rsk(read_rsk(text)), text)

    def test_write_document_rsk_validates_first(self):
        model = load(V02 / "position-cup.rsk")
        self.assertEqual(read_document(write_document(model, "rsk"), "rsk"), model)
        model["plan"] = {"inspect": {"what": "missing"}}
        with self.assertRaises(DocumentError):
            write_document(model, "rsk")

    def test_utf8_bom_and_unicode_strings(self):
        text = "﻿" + skill('  plan say "Grüß dich \\u00e9 \\"hi\\""')
        self.assertEqual(read_rsk(text)["plan"], {"say": 'Grüß dich é "hi"'})


class LineRuleTests(unittest.TestCase):
    def kinds(self, text):
        return [token.text or token.kind for token in tokenize(text)]

    def test_line_break_ends_a_statement(self):
        self.assertEqual(self.kinds("a b\nc d"), ["a", "b", "nl", "c", "d", "eof"])

    def test_deeper_indent_continues(self):
        self.assertEqual(self.kinds("a b\n   c\nd"), ["a", "b", "c", "nl", "d", "eof"])

    def test_trailing_comma_and_open_brackets_continue(self):
        self.assertEqual(self.kinds("a,\nb"), ["a", ",", "b", "eof"])
        self.assertEqual(self.kinds("f(a,\nb)\nc"), ["f", "(", "a", ",", "b", ")", "nl", "c", "eof"])

    def test_braces_start_new_statements(self):
        self.assertEqual(self.kinds("x {\n    a\n    b\n}\ny"),
                         ["x", "{", "a", "nl", "b", "nl", "}", "nl", "y", "eof"])

    def test_comments_and_blank_lines_are_ignored(self):
        self.assertEqual(self.kinds("a  # note\n\n  # more\nb"), ["a", "nl", "b", "eof"])

    def test_colon_inside_a_word_and_as_a_separator(self):
        self.assertEqual(self.kinds("object:bottle motion: approach a : B"),
                         ["object:bottle", "motion", ":", "approach", "a", ":", "B", "eof"])

    def test_tag_continuation_line(self):
        text = skill("  tags object:cup\n       domain:kitchen\n  plan check reachable(cup)")
        self.assertEqual(read_rsk(text)["tags"], ["object:cup", "domain:kitchen"])


class SyntaxErrorTests(unittest.TestCase):
    def assertSyntax(self, text, fragment, line=None):
        with self.assertRaises(RskError) as caught:
            read_rsk(text)
        self.assertIn(fragment, str(caught.exception))
        if line is not None:
            self.assertEqual(caught.exception.line, line)
        result = validate_text(text, "rsk")
        self.assertEqual(result.diagnostics[0].code, "input.syntax")
        self.assertIsNotNone(result.diagnostics[0].line)

    def test_errors_have_positions(self):
        self.assertSyntax("skill a 1.0.0 {}", "first line must be 'rs")
        self.assertSyntax("rs 0.2\nthing x 1.0.0 {}", "Expected 'skill' or 'robot'", 2)
        self.assertSyntax(skill("  colour red\n  plan check reachable(cup)"), "Unknown section 'colour'", 14)
        self.assertSyntax(skill('  plan say "unterminated'), "Unterminated string")
        self.assertSyntax(skill("  plan wait 2 hours"), "Unknown unit 'hours'")
        self.assertSyntax(skill("  plan check reachable(cup)\n  plan check reachable(cup)"), "appears more than once")
        self.assertSyntax(skill("  plan sequence {\n    check reachable(cup)\n"), "")
        self.assertSyntax(skill("  plan jump cup"), "Expected a plan step")
        self.assertSyntax(skill("  plan hold cup speed 1"), "Unknown action option 'speed'")
        self.assertSyntax(skill("  plan hold cup force >= 2 N"), "force <= value")
        self.assertSyntax(skill("  plan sequence {\n  }"), "at least one step")
        self.assertSyntax(skill("  plan select {\n    else: check reachable(cup)\n  }"), "at least one 'when'")
        self.assertSyntax(skill("  uses {\n    a 0192f3a4-7c1e-7b2a-9d4e-5a1f6c3b8e22 latest\n  }\n  plan check reachable(cup)"), "Invalid range term")
        self.assertSyntax("rs 0.2\nrobot r 1.0.0 {\n  has Camera\n}\nrobot s 1.0.0 {\n  has Camera\n}", "Only one skill or robot")
        self.assertSyntax(skill("  plan hold cup $"), "Unexpected character")

    def test_deep_nesting_is_limited(self):
        plan = "  plan " + "sequence {\n" * 70 + "check reachable(cup)\n" + "}\n" * 70
        self.assertSyntax(skill(plan), "Nesting exceeds")


class CanonicalFormTests(unittest.TestCase):
    def test_conditions(self):
        for raw, expected in (
            ("on( cup ,shelf )", "on(cup, shelf)"),
            ("not   capped (bottle)", "not capped(bottle)"),
            ("force>80 N or not upright(bottle)", "force > 80 N or not upright(bottle)"),
            ("not (a(x) or b(y)) and c(z)", "not (a(x) or b(y)) and c(z)"),
            ("(a(x))", "(a(x))"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(canonical_condition(raw), expected)

    def test_normalize_does_not_mutate(self):
        model = load(V02 / "unscrew-cap.yaml")
        model["pre"][0] = "capped( bottle )"
        before = copy.deepcopy(model)
        self.assertEqual(normalize(model)["pre"][0], "capped(bottle)")
        self.assertEqual(model, before)


class VersionRangeTests(unittest.TestCase):
    def test_terms(self):
        self.assertEqual(parse_range(">=1.0 <2.0"), [(">=", (1, 0, 0)), ("<", (2, 0, 0))])
        self.assertEqual(parse_range("1.2.3"), [("=", (1, 2, 3))])
        self.assertEqual(parse_range("^1.2"), [(">=", (1, 2, 0)), ("<", (2, 0, 0))])
        self.assertEqual(parse_range("^0.3"), [(">=", (0, 3, 0)), ("<", (0, 4, 0))])
        self.assertEqual(parse_range("^0.0.3"), [(">=", (0, 0, 3)), ("<", (0, 0, 4))])

    def test_invalid_ranges(self):
        for text in ("", "latest", "^1", ">=01.0", ">=1.0 || <2.0", "~1.2", "1.x", ">= 1.0"):
            with self.subTest(text=text):
                with self.assertRaises(RangeError):
                    parse_range(text)

    def test_satisfies(self):
        self.assertTrue(satisfies("1.4.2", "^1.2"))
        self.assertFalse(satisfies("2.0.0", "^1.2"))
        self.assertTrue(satisfies("1.0.0", ">=1.0 <2.0"))
        self.assertFalse(satisfies("0.9.9", ">=1.0"))
        self.assertTrue(satisfies("0.3.9", "^0.3"))
        self.assertFalse(satisfies("0.4.0", "^0.3"))
        self.assertFalse(satisfies("1.5.0-beta", "^1.2"))
        self.assertTrue(satisfies("1.5.0+build.7", "^1.2"))
        with self.assertRaises(RangeError):
            satisfies("1.5", "^1.2")


class Version02RuleTests(unittest.TestCase):
    USES = "  uses {\n    grasp-object 0192f3a4-9a2b-7c3d-8e4f-5a6b7c8d9e01 ^1.0\n  }\n"

    def codes(self, text):
        result = validate_text(text, "rsk")
        return result.valid, {item.code for item in result.diagnostics}

    def test_calls_use_the_uses_table(self):
        valid, codes = self.codes(skill(self.USES + "  plan use grasp-object (target: cup, hand: left)"))
        self.assertTrue(valid)
        self.assertEqual(codes, {"dependency.unresolved"})

    def test_undeclared_and_inline_dependencies(self):
        valid, codes = self.codes(skill("  plan use grasp-object (target: cup)"))
        self.assertFalse(valid)
        self.assertIn("dependency.undeclared", codes)
        valid, codes = self.codes(skill(self.USES + "  plan use grasp-object >=1.0 (target: cup)"))
        self.assertIn("dependency.inline", codes)

    def test_unused_and_self_dependencies(self):
        valid, codes = self.codes(skill(self.USES + "  plan check reachable(cup)"))
        self.assertTrue(valid)
        self.assertEqual(codes, {"dependency.unused"})
        text = skill("  uses {\n    demo 0192f3a4-7c1e-7b2a-9d4e-5a1f6c3b8e21 ^1.0\n  }\n  plan use demo")
        self.assertIn("dependency.self", self.codes(text)[1])

    def test_rs_01_rules_still_apply_to_01_sources(self):
        valid, codes = self.codes(skill("  plan use grasp-object (target: cup)", rs="0.1"))
        self.assertIn("dependency.range", codes)
        valid, codes = self.codes(skill(self.USES + "  plan use grasp-object ^1.0 (target: cup)", rs="0.1"))
        self.assertIn("dependency.uses", codes)

    def test_required_extensions_are_refused(self):
        valid, codes = self.codes(skill('  requires-ext acme\n  plan check reachable(cup)\n  ext acme { mode: "soft" }'))
        self.assertFalse(valid)
        self.assertIn("extension.unsupported", codes)
        valid, codes = self.codes(skill("  requires-ext acme\n  plan check reachable(cup)"))
        self.assertIn("extension.missing", codes)

    def test_optional_extensions_round_trip(self):
        model = load(V02 / "position-cup.rsk")
        self.assertEqual(model["ext"], {"acme": {"grip-mode": "soft", "levels": [1, 2.5], "tuned": True}})


class RobotProfileTests(unittest.TestCase):
    BASE = "rs 0.2\nrobot r 1.0.0 {{\n{body}\n}}\n"

    def check(self, body):
        return validate_text(self.BASE.format(body=body), "rsk")

    def test_example_profile(self):
        model = load(ROOT / "examples" / "robots" / "generic-humanoid.rsk")
        self.assertEqual(model["has"][2], "ArmMotion x2")
        self.assertEqual(model["limits"], {"payload": "3.0 kg", "reach": "0.7 m", "grip_force": "60 N"})

    def test_profile_errors(self):
        for body, code in (
            ("  has Teleportation", "capability.unknown"),
            ("  has Camera, Camera x2", "capability.duplicate"),
            ("  has Camera\n  limits payload 3 m", "quantity.unit"),
            ("  has Camera\n  actions hold, juggle", "robot.action"),
            ("  limits payload 3 kg", "schema.required"),
        ):
            with self.subTest(body=body):
                result = self.check(body)
                self.assertFalse(result.valid)
                self.assertIn(code, {item.code for item in result.diagnostics})
        result = validate_text("rs 0.2\nrobot r 1.0 {\n  has Camera\n}", "rsk")
        self.assertIn("robot.version", {item.code for item in result.diagnostics})
        self.assertTrue(validate_text("rs 0.1\nrobot r 1.0 {\n  has Camera\n}", "rsk").valid)


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "robot_skills", *map(str, args)],
            capture_output=True, text=True, cwd=ROOT,
        )

    def test_validates_text_form(self):
        process = self.run_cli(ROOT / "examples" / "skills" / "unscrew-cap.rsk")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertIn("VALID", process.stdout)

    def test_emit_converts_between_forms(self):
        process = self.run_cli("--emit", "rsk", V02 / "unscrew-cap.yaml")
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(read_rsk(process.stdout), load(ROOT / "examples" / "skills" / "unscrew-cap.rsk"))
        process = self.run_cli("--emit", "json", ROOT / "examples" / "skills" / "open-bottle-with-opener.rsk")
        self.assertEqual(process.returncode, 1)
        self.assertIn("schema.pattern", process.stderr)
        process = self.run_cli("--emit", "yaml", "--json", V02 / "unscrew-cap.yaml")
        self.assertEqual(process.returncode, 2)


class SpecExampleTests(unittest.TestCase):
    def test_spec_text_examples_parse(self):
        import re
        spec = (ROOT / "spec" / "rs-spec-v0.2.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```text\n(rs 0\.2\n.*?)```", spec, re.S)
        self.assertGreaterEqual(len(blocks), 2)
        for block in blocks:
            read_rsk(block)


if __name__ == "__main__":
    unittest.main()
