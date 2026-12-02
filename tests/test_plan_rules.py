"""Tests for spec v0.2 plan rules, the predicate registry and object types."""

import copy
import re
import unittest
from pathlib import Path

from robot_skills import read_document, read_rsk, validate_document, write_rsk
from robot_skills.validator import BUILTIN_FAILURES, type_ancestors, vocabulary

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "v0.2" / "position-cup.yaml"
SPEC = ROOT / "spec" / "rs-spec-v0.2.md"


class RegistryTests(unittest.TestCase):
    def test_type_tree_is_rooted_and_parts_are_known(self):
        types = vocabulary()[1]
        for name, entry in types.items():
            with self.subTest(type=name):
                self.assertRegex(name, r"^[A-Z][A-Za-z0-9]*$")
                chain = type_ancestors(name)
                self.assertEqual(chain[-1], "Object", "every type must lead up to Object")
                self.assertEqual(len(chain), len(set(chain)))
                self.assertIn("meaning", entry)
                for part, part_type in entry.get("parts", {}).items():
                    self.assertRegex(part, r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
                    self.assertIn(part_type, types)
                if "wikidata" in entry:
                    self.assertRegex(entry["wikidata"], r"^Q[1-9][0-9]*$")
        self.assertNotIn("parent", types["Object"])
        self.assertIn("frame", types["Object"])

    def test_ancestors(self):
        self.assertEqual(type_ancestors("ScrewCap"), ["ScrewCap", "Closure", "Object"])
        self.assertEqual(type_ancestors("Spaceship"), [])

    def test_predicates_are_well_formed(self):
        for name, entry in vocabulary()[0].items():
            with self.subTest(predicate=name):
                self.assertRegex(name, r"^[a-z][a-z]*(?:-[a-z]+)*$")
                self.assertTrue(entry["args"])
                self.assertTrue(set(entry["args"]) <= {"object", "type", "hand"})
                self.assertIn("meaning", entry)
                self.assertIn("ground_truth", entry)

    def test_spec_lists_every_predicate_and_builtin_reason(self):
        spec = SPEC.read_text(encoding="utf-8")
        for name in vocabulary()[0]:
            self.assertIn(f"| `{name}(", spec)
        for reason in BUILTIN_FAILURES:
            self.assertIn(f"| `{reason}` |", spec)


class ConditionAndTypeTests(unittest.TestCase):
    def setUp(self):
        self.document = read_document(FIXTURE.read_text(encoding="utf-8"))
        del self.document["ext"]

    def codes(self):
        result = validate_document(self.document)
        return result.valid, {item.code for item in result.diagnostics}

    def test_new_predicates_are_accepted(self):
        self.document["success"]["when"] = (
            "near(cup, shelf) and touching(cup, shelf) and hand-empty(left) "
            "and contains(cup, Liquid) and not empty(cup) and stable(cup) and visible(cup.rim)"
        )
        self.assertEqual(self.codes(), (True, set()))

    def test_predicate_argument_kinds(self):
        for text in ("hand-empty(cup)", "contains(cup, liquid)", "near(cup)", "stable(cup, shelf)"):
            with self.subTest(text=text):
                self.document["success"]["when"] = text
                valid, codes = self.codes()
                self.assertFalse(valid)
                self.assertIn("condition.syntax", codes)

    def test_unknown_types_warn(self):
        self.document["objects"]["cup"]["type"] = "Chalice"
        self.assertEqual(self.codes(), (True, {"type.unknown"}))
        self.setUp()
        self.document["objects"]["cup"]["parts"]["rim"] = "Brim"
        self.assertEqual(self.codes(), (True, {"type.unknown"}))
        self.setUp()
        self.document["pre"] = ["is(cup, Spaceship)"]
        result = validate_document(self.document)
        self.assertTrue(result.valid)
        self.assertEqual([(item.code, item.path) for item in result.diagnostics], [("type.unknown", "/pre/0")])


class TimeLimitTests(unittest.TestCase):
    def setUp(self):
        self.document = read_document(FIXTURE.read_text(encoding="utf-8"))
        del self.document["ext"]

    def test_within_on_actions_and_calls(self):
        self.document["plan"]["sequence"][0]["position"]["within"] = "2 s"
        self.assertTrue(validate_document(self.document).valid)
        self.document["plan"]["sequence"][0]["position"]["within"] = "2 m"
        self.assertFalse(validate_document(self.document).valid)

    def test_within_in_text_form(self):
        text = write_rsk(self.document).replace(
            "  plan sequence {\n",
            "  uses {\n    grasp-object 0192f3a4-9a2b-7c3d-8e4f-5a6b7c8d9e01 ^1.0\n  }\n  plan sequence {\n"
            "    use grasp-object (target: cup, hand: right) within 3 s\n"
            "      on fail(timeout): hold cup with right within 500 ms\n",
        )
        model = read_rsk(text)
        steps = model["plan"]["sequence"]
        self.assertEqual(steps[0]["use"]["within"], "3 s")
        self.assertEqual(steps[0]["use"]["on_fail"][0]["do"]["hold"]["within"], "500 ms")
        self.assertEqual(read_rsk(write_rsk(model)), model)
        self.assertTrue(validate_document(model).valid)


class ParallelHandTests(unittest.TestCase):
    def setUp(self):
        self.document = read_document(FIXTURE.read_text(encoding="utf-8"))
        del self.document["ext"]

    def run_parallel(self, *branches):
        self.document["plan"] = {"parallel": list(branches)}
        return validate_document(self.document)

    def test_two_hands_in_parallel_is_fine(self):
        result = self.run_parallel(
            {"hold": {"what": "cup", "with": "left"}},
            {"hold": {"what": "shelf", "with": "right"}},
        )
        self.assertTrue(result.valid, result.to_dict())

    def test_shared_hand_is_an_error(self):
        result = self.run_parallel(
            {"hold": {"what": "cup", "with": "left"}},
            {"sequence": [{"check": "reachable(shelf)"}, {"hold": {"what": "shelf", "with": "left"}}]},
        )
        self.assertFalse(result.valid)
        self.assertEqual([item.path for item in result.diagnostics if item.code == "parallel.resource"],
                         ["/plan/parallel/1"])

    def test_hands_in_calls_count(self):
        self.document["rs"] = "0.2"
        self.document["uses"] = {"grasp-object": {"id": "0192f3a4-9a2b-7c3d-8e4f-5a6b7c8d9e01", "version": "^1.0"}}
        result = self.run_parallel(
            {"use": {"skill": "grasp-object", "target": "cup", "hand": "right"}},
            {"hold": {"what": "shelf", "with": "right"}},
        )
        self.assertIn("parallel.resource", {item.code for item in result.diagnostics})


if __name__ == "__main__":
    unittest.main()
