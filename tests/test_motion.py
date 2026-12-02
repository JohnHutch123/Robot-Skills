"""Tests for the reference motion evaluator and the golden motion files."""

import base64
import copy
import json
import math
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from robot_skills import read_document, validate_document
from robot_skills.motion import (
    MotionError,
    Pose,
    decode,
    dmp_basis,
    evaluate,
    promp_basis,
    q_exp,
    q_log,
    q_mul,
    q_normalize,
    q_slerp,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"
FIXTURE = ROOT / "tests" / "fixtures" / "v0.2" / "position-cup.yaml"


def pose(entry):
    return None if entry is None else Pose(tuple(entry["position"]), tuple(entry["orientation"]), entry["grip"])


def angle_between(a, b):
    return 2 * math.acos(min(1.0, abs(sum(x * y for x, y in zip(a, b)))))


class GoldenFileTests(unittest.TestCase):
    """Other implementations must pass the same comparison, with the spec's tolerances."""

    def test_reference_reproduces_every_golden_file(self):
        files = sorted(GOLDEN.glob("*.json"))
        self.assertEqual(len(files), 5)
        for path in files:
            with self.subTest(file=path.name):
                golden = json.loads(path.read_text(encoding="utf-8"))
                samples = evaluate(golden["motion"], golden["data"], pose(golden.get("start")), pose(golden.get("goal")))
                self.assertEqual(len(samples), len(golden["samples"]))
                for sample, expected in zip(samples, golden["samples"]):
                    row = sample.row()
                    self.assertEqual(len(row), len(golden["columns"]))
                    for value, want in zip(row, expected):
                        self.assertAlmostEqual(value, want, delta=1e-8)
                if "spread" in golden:
                    for sample, expected in zip(samples, golden["spread"]):
                        for value, want in zip(sample.spread, expected):
                            self.assertAlmostEqual(value, want, delta=1e-8)

    def test_samples_are_at_100_hz_and_end_at_the_duration(self):
        golden = json.loads((GOLDEN / "dmp-7d-grip.json").read_text(encoding="utf-8"))
        times = [row[0] for row in golden["samples"]]
        self.assertEqual(times[0], 0.0)
        self.assertAlmostEqual(times[-1], 0.8)
        self.assertTrue(all(abs(b - a - 0.01) < 1e-9 for a, b in zip(times, times[1:])))


class DmpTests(unittest.TestCase):
    MOTION = {"kind": "dmp", "frame": "x", "dims": 6, "basis": 8, "duration": "1 s", "weights": "@w"}

    def run_dmp(self, weights, start, goal=None):
        data = {"w": {"type": "f32", "count": len(weights), "values": weights}}
        return evaluate(self.MOTION, data, start, goal or Pose())

    def test_zero_weights_settle_on_the_goal(self):
        start = Pose((0.3, -0.2, 0.1), q_normalize((0.7, 0.5, 0.3, -0.4)))
        end = self.run_dmp([0.0] * 48, start)[-1]
        self.assertLess(math.dist(end.position, (0, 0, 0)), 0.001)
        self.assertLess(angle_between(end.orientation, (1, 0, 0, 0)), 0.01)

    def test_start_is_the_first_sample_and_orientation_stays_unit(self):
        start = Pose((0.1, 0.0, 0.0), q_normalize((0.9, 0.1, 0.2, 0.3)))
        samples = self.run_dmp([100.0 * math.sin(i) for i in range(48)], start)
        self.assertEqual(samples[0].position, start.position)
        for sample in samples:
            self.assertAlmostEqual(sum(c * c for c in sample.orientation), 1.0, places=9)

    def test_basis_centres_fall_in_phase(self):
        centres, widths = dmp_basis(5)
        self.assertEqual(centres[0], 1.0)
        self.assertAlmostEqual(centres[-1], 0.01)
        self.assertTrue(all(a > b for a, b in zip(centres, centres[1:])))
        self.assertEqual(widths[-1], widths[-2])
        self.assertEqual(dmp_basis(1), ([1.0], [1.0]))


class OtherKindTests(unittest.TestCase):
    def test_promp_basis_is_normalized(self):
        for phase in (0.0, 0.37, 1.0):
            self.assertAlmostEqual(sum(promp_basis(6, phase)), 1.0)

    def test_constant_promp_gives_a_constant_path(self):
        motion = {"kind": "promp", "frame": "x", "dims": 6, "basis": 4, "duration": "1 s", "mean": "@m", "spread": "@s"}
        data = {"m": {"type": "f32", "count": 24, "values": [0.25] * 4 + [0.0] * 20},
                "s": {"type": "f32", "count": 24, "values": [0.0] * 24}}
        for sample in evaluate(motion, data):
            self.assertAlmostEqual(sample.position[0], 0.25)
            self.assertEqual(sample.spread, (0.0,) * 6)

    def test_spline_passes_through_its_waypoints(self):
        golden = json.loads((GOLDEN / "spline.json").read_text(encoding="utf-8"))
        points = golden["data"]["p"]["values"]
        rows = {round(row[0], 6): row for row in golden["samples"]}
        for k in range(3):
            point = points[9 * k:9 * k + 9]
            row = rows[round(point[0], 6)]
            for got, want in zip(row[1:], point[1:]):
                self.assertAlmostEqual(abs(got), abs(want), places=5)

    def test_force_profile_is_piecewise_linear(self):
        golden = json.loads((GOLDEN / "force.json").read_text(encoding="utf-8"))
        rows = {round(row[0], 6): row for row in golden["samples"]}
        self.assertAlmostEqual(rows[0.1][3], -10.0, places=5)
        self.assertAlmostEqual(rows[0.5][3], -20.0, places=5)
        self.assertAlmostEqual(rows[0.5][6], 0.25, places=5)

    def test_bad_spline_and_force_data(self):
        motion = {"kind": "force", "frame": "x", "duration": "1 s", "points": "@p"}
        for values, message in (
            ([0.0] * 7, "at least two points"),
            ([0.5] + [0.0] * 6 + [1.0] + [0.0] * 6, "time 0"),
            ([0.0] * 7 + [0.0] * 7, "increase"),
            ([0.0] * 7 + [0.9] + [0.0] * 6, "duration"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(MotionError, message):
                    evaluate(motion, {"p": {"type": "f32", "count": len(values), "values": values}})
        spline = {"kind": "spline", "frame": "x", "dims": 6, "duration": "1 s", "points": "@p"}
        values = [0, 0, 0, 0, 2, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        with self.assertRaisesRegex(MotionError, "unit quaternions"):
            evaluate(spline, {"p": {"type": "f32", "count": 16, "values": values}})


class QuaternionAndDataTests(unittest.TestCase):
    def test_log_and_exp_are_inverse(self):
        q = q_normalize((0.6, 0.2, -0.5, 0.3))
        back = q_exp(q_log(q))
        for a, b in zip(q, back):
            self.assertAlmostEqual(a, b)

    def test_slerp_takes_the_short_way(self):
        a = (1.0, 0.0, 0.0, 0.0)
        b = (-math.cos(0.1), 0.0, 0.0, -math.sin(0.1))   # same rotation as (cos, 0, 0, sin) of 0.2 rad
        half = q_slerp(a, b, 0.5)
        self.assertAlmostEqual(angle_between(half, q_exp((0.0, 0.0, 0.05))), 0.0, places=6)
        self.assertAlmostEqual(angle_between(q_mul(half, half), q_exp((0.0, 0.0, 0.1))), 0.0, places=6)

    def test_list_and_base64_decode_the_same(self):
        values = [0.1, -2.5, 1e-3]
        for kind, code in (("f16", "e"), ("f32", "f")):
            raw = struct.pack(f"<3{code}", *values)
            from_list = decode({"type": kind, "count": 3, "values": values})
            from_b64 = decode({"type": kind, "count": 3, "b64": base64.b64encode(raw).decode()})
            self.assertEqual(from_list, from_b64)


class ValidatorMotionTests(unittest.TestCase):
    def setUp(self):
        self.document = read_document(FIXTURE.read_text(encoding="utf-8"))
        del self.document["ext"]

    def codes(self):
        result = validate_document(self.document)
        return result.valid, {item.code for item in result.diagnostics}

    def add_motion(self, motion, data):
        self.document["motions"]["extra"] = motion
        self.document["data"].update(data)

    def test_every_kind_validates(self):
        for path in sorted(GOLDEN.glob("*.json")):
            with self.subTest(file=path.name):
                self.setUp()
                golden = json.loads(path.read_text(encoding="utf-8"))
                motion = dict(golden["motion"], frame="shelf")
                self.add_motion(motion, golden["data"])
                self.assertEqual(self.codes(), (True, set()))

    def test_spline_points_need_f32(self):
        golden = json.loads((GOLDEN / "spline.json").read_text(encoding="utf-8"))
        data = copy.deepcopy(golden["data"])
        data["p"]["type"] = "f16"
        self.add_motion(dict(golden["motion"], frame="shelf"), data)
        self.assertIn("motion.precision", self.codes()[1])

    def test_bad_points_are_reported(self):
        golden = json.loads((GOLDEN / "force.json").read_text(encoding="utf-8"))
        data = copy.deepcopy(golden["data"])
        data["p"]["values"][0] = 0.1
        self.add_motion(dict(golden["motion"], frame="shelf"), data)
        valid, codes = self.codes()
        self.assertFalse(valid)
        self.assertIn("motion.data", codes)

    def test_promp_counts(self):
        golden = json.loads((GOLDEN / "promp.json").read_text(encoding="utf-8"))
        self.add_motion(dict(golden["motion"], frame="shelf", basis=4), golden["data"])
        self.assertIn("motion.shape", self.codes()[1])

    def test_command_line_sampling(self):
        process = subprocess.run(
            [sys.executable, "-m", "robot_skills.motion", str(ROOT / "tests" / "fixtures" / "v0.2" / "position-cup.rsk"), "approach"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        lines = process.stdout.strip().splitlines()
        self.assertEqual(len(lines), 101)
        self.assertEqual(len(lines[0].split(",")), 8)


if __name__ == "__main__":
    unittest.main()
