"""Tests for capability matching, preflight and the body adapter interface (spec v0.2)."""

import copy
import ctypes
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from robot_skills import read_document
from robot_skills.body import (
    BodyError, CBody, CBodyTable, CCaps, CPathPoint, CPose, CStatusInfo, CWrench, CWrenchPoint,
    Event, FakeBody, Result, State, Status, Tri,
)
from robot_skills.match import (
    Library, MatchError, evaluate_condition, main, match, preflight, robot_capabilities,
)
from robot_skills.motion import Pose, Sample
from robot_skills.validator import CAPABILITIES, VERBS, capability_registry

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "examples" / "skills"
HUMANOID = ROOT / "examples" / "robots" / "generic-humanoid.rsk"
FIXTURES = ROOT / "tests" / "fixtures" / "v0.2"
BODY_CALLS = {"locate", "evaluate", "move", "grasp", "release", "apply", "read-wrench", "say", "halt", "status"}


def load(path):
    return read_document(Path(path).read_text(encoding="utf-8"), Path(path).suffix.lstrip(".").replace("yml", "yaml"))


def robot(*has, **limits):
    document = {"rs": "0.2", "robot": "test-bot", "version": "1.0.0", "has": list(has)}
    if limits:
        document["limits"] = {name.replace("grip", "grip_force") if name == "grip" else name: value
                              for name, value in limits.items()}
    return document


ONE_ARM = robot("ArmMotion", "GripperMotion", "Camera")


class RegistryTests(unittest.TestCase):
    def test_registry_matches_the_validator(self):
        capabilities, verbs = capability_registry()
        self.assertEqual(set(capabilities), CAPABILITIES)
        self.assertEqual(set(verbs), VERBS)

    def test_verbs_name_known_capabilities_and_body_calls(self):
        capabilities, verbs = capability_registry()
        for verb, entry in verbs.items():
            with self.subTest(verb=verb):
                for need in entry["needs"]:
                    self.assertIn(need.split()[0], capabilities)
                self.assertTrue(set(entry["calls"]) <= BODY_CALLS)
        for name, entry in capabilities.items():
            for need in entry.get("needs", []):
                self.assertIn(need.split()[0], capabilities)
            self.assertIn(entry.get("kind_of", "BaseMotion"), capabilities)

    def test_spec_lists_every_body_call(self):
        spec = (ROOT / "spec" / "rs-spec-v0.2.md").read_text(encoding="utf-8")
        header = (ROOT / "include" / "rs_body.h").read_text(encoding="utf-8")
        for call in BODY_CALLS:
            self.assertIn(f"| `{call}` |", spec)
            self.assertIn(f"(*{call.replace('-', '_')})", header)


class InferenceTests(unittest.TestCase):
    def test_counts_are_inferred(self):
        counts = robot_capabilities(load(HUMANOID))
        self.assertEqual(counts["Grasping"], 2)
        self.assertEqual(counts["Bimanual"], 1)
        self.assertEqual(counts["BaseMotion"], 1)

    def test_incomplete_sets_do_not_count(self):
        counts = robot_capabilities(robot("ArmMotion x2", "GripperMotion"))
        self.assertEqual(counts["Grasping"], 1)
        self.assertNotIn("Bimanual", counts)
        self.assertEqual(robot_capabilities(robot("Walking"))["BaseMotion"], 1)


class CatalogueMatchTests(unittest.TestCase):
    def test_examples_on_the_humanoid(self):
        humanoid = load(HUMANOID)
        self.assertEqual(match(load(SKILLS / "unscrew-cap.rsk"), humanoid).status, "match")
        self.assertEqual(match(load(FIXTURES / "position-cup.yaml"), humanoid).status, "match")

    def test_missing_counts_are_named(self):
        report = match(load(SKILLS / "unscrew-cap.rsk"), ONE_ARM)
        self.assertEqual(report.status, "no-match")
        messages = [issue.message for issue in report.missing]
        self.assertIn("The skill needs ArmMotion x2; the robot has x1.", messages)
        self.assertIn("The skill needs ForceSensing; the robot does not have it.", messages)
        self.assertEqual(len(messages), len(set(messages)))

    def test_plan_implies_needs_the_skill_did_not_declare(self):
        report = match(load(FIXTURES / "position-cup.yaml"), ONE_ARM)
        self.assertEqual(report.status, "no-match")
        self.assertEqual([(i.code, i.path) for i in report.missing],
                         [("capability.missing", "/plan/sequence/0/position")])

    def test_hands_count(self):
        skill = load(FIXTURES / "position-cup.yaml")
        skill["needs"] = ["Grasping"]
        skill["plan"] = {"sequence": [{"hold": {"what": "cup", "with": "left"}},
                                      {"hold": {"what": "shelf", "with": "right"}}]}
        report = match(skill, robot("ArmMotion x2", "GripperMotion", "Camera"))
        self.assertEqual([i.message for i in report.missing],
                         ["Using the left and right hands needs GripperMotion x2; the robot has x1."])

    def test_limits(self):
        skill = load(FIXTURES / "position-cup.yaml")
        skill["limits"] = {"payload": ">= 2 kg", "reach": ">= 600 mm"}
        report = match(skill, robot("Grasping", "Camera", "ForceSensing", payload="1.5 kg", reach="0.7 m"))
        self.assertEqual([(i.code, i.path) for i in report.missing], [("limit.short", "/limits/payload")])
        report = match(skill, robot("Grasping", "Camera", "ForceSensing"))
        self.assertEqual(report.status, "unchecked")
        self.assertEqual({i.code for i in report.unchecked}, {"limit.unstated"})

    def test_chooser_without_a_library_is_unchecked(self):
        report = match(load(SKILLS / "open-container.rsk"), load(HUMANOID))
        self.assertEqual(report.status, "unchecked")
        self.assertEqual(set(report.dependencies), {"open-crown-cap", "unscrew-cap", "pull-ring-tab", "open-tin-can"})
        self.assertFalse(report.usable)

    def test_chooser_with_a_library_reports_each_branch(self):
        report = match(load(SKILLS / "open-container.rsk"), load(HUMANOID), Library(SKILLS))
        self.assertEqual(report.status, "partial")
        self.assertTrue(report.usable)
        self.assertIn("(1 of 4 alternatives usable)", report.summary())
        statuses = {b.label: b.status for b in report.branches}
        self.assertEqual(statuses["when is(box.closure, ScrewCap)"], 0)
        self.assertEqual(statuses["when is(box.closure, CrownCap)"], 1)
        self.assertEqual(report.dependencies["unscrew-cap"].status, "match")

    def test_a_branch_that_cannot_run_on_a_simpler_robot(self):
        report = match(load(SKILLS / "open-container.rsk"), ONE_ARM, Library(SKILLS))
        branch = next(b for b in report.branches if b.label == "when is(box.closure, ScrewCap)")
        self.assertEqual(branch.status, 2)
        self.assertEqual(branch.issues[0].code, "dependency.no-match")
        self.assertIn("ArmMotion x2", branch.issues[0].message)
        self.assertEqual(report.status, "unchecked")    # the other three are still unknown

    def test_fallback_and_else(self):
        skill = load(FIXTURES / "position-cup.yaml")
        skill["plan"] = {"fallback": [{"walk": {"what": "shelf"}}, {"say": "I cannot reach the shelf."}]}
        report = match(skill, ONE_ARM)
        self.assertEqual(report.status, "no-match")      # no BaseMotion and no Speaker
        report = match(skill, robot("ArmMotion", "GripperMotion", "Camera", "Speaker"))
        self.assertEqual(report.status, "partial")
        self.assertEqual([b.label for b in report.branches], ["option 1", "option 2"])

    def test_dependency_versions_and_cycles(self):
        a = load(FIXTURES / "position-cup.yaml")
        b = copy.deepcopy(a)
        b["skill"], b["id"] = "helper", "0192f3a4-7c1e-7b2a-9d4e-5a1f6c3b8e22"
        a["uses"] = {"helper": {"id": b["id"], "version": "^1.0"}}
        a["plan"] = {"use": {"skill": "helper", "target": "cup"}}
        b["uses"] = {"position-cup": {"id": a["id"], "version": "^1.0"}}
        b["plan"] = {"use": {"skill": "position-cup", "target": "cup"}}
        docs = {a["id"]: a, b["id"]: b}
        humanoid = load(HUMANOID)
        report = match(a, humanoid, lambda skill_id, version: docs.get(skill_id))
        self.assertEqual(report.status, "no-match")
        self.assertEqual(report.dependencies["helper"].missing[0].code, "dependency.cycle")
        b["version"] = "2.0.0"
        b["plan"] = {"check": "on(cup, shelf)"}
        report = match(a, humanoid, lambda skill_id, version: docs.get(skill_id))
        self.assertEqual(report.unchecked[0].code, "dependency.unresolved")

    def test_invalid_documents_are_refused(self):
        with self.assertRaises(MatchError):
            match(load(SKILLS / "open-bottle-with-opener.yaml"), load(HUMANOID))
        with self.assertRaises(MatchError):
            match(load(HUMANOID), load(HUMANOID))

    def test_command_line(self):
        self.assertEqual(main([str(HUMANOID), str(SKILLS / "unscrew-cap.rsk")]), 0)
        process = subprocess.run(
            [sys.executable, "-m", "robot_skills.match", str(HUMANOID), str(SKILLS / "open-container.rsk"),
             "--library", str(SKILLS), "--json"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)["results"][0]
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["dependencies"]["unscrew-cap"]["status"], "match")


class ConditionTests(unittest.TestCase):
    def body(self, **facts):
        return FakeBody(facts={tuple(k.split("_")): v for k, v in facts.items()})

    def test_kleene_logic(self):
        body = self.body(upright_cup=Tri.TRUE, capped_cup=Tri.FALSE)
        cases = {
            "upright(cup)": Tri.TRUE,
            "not capped(cup)": Tri.TRUE,
            "visible(cup)": Tri.UNKNOWN,
            "not visible(cup)": Tri.UNKNOWN,
            "upright(cup) or visible(cup)": Tri.TRUE,
            "capped(cup) and visible(cup)": Tri.FALSE,
            "upright(cup) and visible(cup)": Tri.UNKNOWN,
            "not (capped(cup) or visible(cup))": Tri.UNKNOWN,
            "not not upright(cup)": Tri.TRUE,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(evaluate_condition(text, body), expected)
        self.assertIn(("evaluate", "upright", "cup"), body.log)

    def test_force_uses_the_largest_hand_reading(self):
        body = FakeBody(wrenches={"left": (3.0, 4.0, 0.0, 0.0, 0.0, 0.0), "right": (0.0, 0.0, 1.0, 0.0, 0.0, 2.0)})
        self.assertEqual(evaluate_condition("force > 4.9 N", body), Tri.TRUE)
        self.assertEqual(evaluate_condition("force > 5 N", body), Tri.FALSE)
        self.assertEqual(evaluate_condition("torque >= 2 Nm", body), Tri.TRUE)
        self.assertEqual(evaluate_condition("force > 5 N", FakeBody()), Tri.UNKNOWN)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.skill = load(FIXTURES / "position-cup.yaml")
        self.body = FakeBody(
            poses={"cup": Pose(), "shelf": Pose((0.4, 0.0, 0.9))},
            facts={("reachable", "cup"): Tri.TRUE, ("reachable", "shelf"): Tri.TRUE},
            wrenches={"left": (0.0,) * 6},
        )

    def test_ready(self):
        result = preflight(self.skill, self.body)
        self.assertTrue(result.ready, result.to_dict())
        self.assertIsNone(result.reason)

    def test_unseen_objects_and_unknown_preconditions(self):
        del self.body.poses["shelf"]
        del self.body.facts[("reachable", "shelf")]
        result = preflight(self.skill, self.body)
        self.assertFalse(result.ready)
        self.assertEqual(result.reason, "precondition")
        self.assertEqual([(p.code, p.path) for p in result.problems],
                         [("object.unseen", "/objects/shelf"), ("pre.unknown", "/pre/1")])

    def test_abort_already_true(self):
        self.body.wrenches["left"] = (0.0, 0.0, 25.0, 0.0, 0.0, 0.0)
        result = preflight(self.skill, self.body)
        self.assertEqual(result.reason, "aborted")

    def test_body_state_and_hands(self):
        self.body.state = State.FAULTED
        self.skill["plan"] = {"hold": {"what": "cup", "with": "left"}}
        codes = [p.code for p in preflight(self.skill, self.body).problems]
        self.assertEqual(codes, ["body.state", "body.effector"])


class FakeBodyTests(unittest.TestCase):
    def test_actions_and_failures(self):
        body = FakeBody(fail={"grasp": Event.SLIP})
        handle = body.move("left", "cup", [Sample(0.0), Sample(0.01)])
        self.assertEqual(body.status(handle).state, State.SUCCEEDED)
        handle = body.grasp("left", "cup")
        self.assertEqual(body.status(handle), Status(State.FAILED, Event.SLIP, 0.0))
        with self.assertRaises(BodyError):
            body.move("tail", "cup", [])
        body.state = State.FAULTED
        with self.assertRaises(BodyError):
            body.release("left")


@unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
class CAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.library = cls.folder / "stub_body.so"
        subprocess.run(
            ["cc", "-std=c99", "-Wall", "-Wextra", "-pedantic", "-Werror", "-shared", "-fPIC",
             "-I", str(ROOT / "include"), str(ROOT / "tests" / "body" / "stub_body.c"), "-o", str(cls.library)],
            check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder)

    def c_layout(self):
        library = ctypes.CDLL(str(self.library))
        return list((ctypes.c_size_t * 12).in_dll(library, "rs_layout_sizes"))

    def test_ctypes_layout_matches_c(self):
        expected = [
            ctypes.sizeof(CPose), ctypes.sizeof(CWrench), ctypes.sizeof(CPathPoint), ctypes.sizeof(CWrenchPoint),
            ctypes.sizeof(CCaps), ctypes.sizeof(CStatusInfo), ctypes.sizeof(CBodyTable),
            CStatusInfo.progress.offset, CStatusInfo.reason.offset,
            CBodyTable.context.offset, CBodyTable.locate.offset, CBodyTable.status.offset,
        ]
        self.assertEqual(self.c_layout(), expected)

    @unittest.skipUnless(shutil.which("fpc"), "needs Free Pascal to check the Delphi unit")
    def test_delphi_layout_matches_c(self):
        out = self.folder / "pascal"
        out.mkdir(exist_ok=True)
        subprocess.run(
            ["fpc", "-Mdelphi", "-vw", f"-Fu{ROOT / 'bindings' / 'delphi'}", f"-FE{out}", f"-FU{out}",
             str(ROOT / "tests" / "body" / "layout.dpr")], check=True, capture_output=True)
        printed = subprocess.run([str(out / "layout")], check=True, capture_output=True, text=True).stdout
        self.assertEqual([int(line) for line in printed.split()], self.c_layout())

    def test_calls_through_ctypes(self):
        body = CBody(str(self.library))
        self.assertEqual(body.locate("bottle").position, (0.5, 0.0, 0.0))
        self.assertIsNone(body.locate("cup"))
        self.assertEqual(body.evaluate("upright", ("bottle",)), Tri.TRUE)
        self.assertEqual(body.evaluate("upright", ("cup",)), Tri.UNKNOWN)
        handle = body.move("left", "bottle", [Sample(0.0), Sample(0.01, grip=0.04)])
        self.assertEqual(body.status(handle).state, State.SUCCEEDED)
        with self.assertRaises(BodyError) as raised:
            body.move("base", "bottle", [Sample(0.0)])
        self.assertEqual(raised.exception.result, Result.NOT_FOUND)
        handle = body.say("Opening the bottle.")
        self.assertEqual(body.status(handle).reason, "Opening the bottle.")
        self.assertEqual(body.read_wrench("left")[2], -3.0)
        self.assertIsNone(body.read_wrench("right"))
        self.assertEqual(body.status(0).state, State.IDLE)
        body.halt()
        handle = body.apply("right", "bottle", [(0.0, (0.0, 0.0, -5.0, 0.0, 0.0, 0.0))])
        self.assertGreater(handle, 0)
        self.assertGreater(body.grasp("right", "bottle"), 0)
        self.assertGreater(body.release("right"), 0)

    def test_preflight_through_ctypes(self):
        skill = load(FIXTURES / "position-cup.yaml")
        skill["objects"] = {"bottle": {"type": "Bottle"}}
        skill["pre"] = ["upright(bottle)"]
        skill["effect"] = ["upright(bottle)"]
        skill["success"]["when"] = "upright(bottle)"
        skill["abort"] = "force > 20 N"
        skill["plan"] = {"hold": {"what": "bottle", "with": "left"}}
        del skill["motions"], skill["data"]
        result = preflight(skill, CBody(str(self.library)))
        self.assertTrue(result.ready, result.to_dict())


if __name__ == "__main__":
    unittest.main()
