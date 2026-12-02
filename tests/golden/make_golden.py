"""Write the golden motion files from the reference evaluator.

Run from the repository root: python tests/golden/make_golden.py
Only regenerate when the spec's motion equations deliberately change; other
implementations are checked against these files.
"""

import json
import math
from pathlib import Path

from robot_skills.motion import STEP, SAMPLE_RATE, Pose, evaluate, q_normalize

HERE = Path(__file__).resolve().parent

CASES = {
    "dmp-6d": {
        "description": "6-dimension DMP, 10 basis functions per dimension, from an offset and tilted start to the frame origin.",
        "motion": {"kind": "dmp", "frame": "target", "dims": 6, "basis": 10, "duration": "1 s", "weights": "@w"},
        "data": {"w": {"type": "f32", "count": 60, "values": [round(150 * math.sin(0.7 * i), 3) for i in range(60)]}},
        "start": {"position": [0.12, -0.05, 0.20], "orientation": list(q_normalize((0.95, 0.20, -0.10, 0.20))), "grip": 0.0},
        "goal": {"position": [0.0, 0.0, 0.0], "orientation": [1.0, 0.0, 0.0, 0.0], "grip": 0.0},
    },
    "dmp-7d-grip": {
        "description": "7-dimension DMP with gripper opening, 5 basis functions, to a goal away from the origin.",
        "motion": {"kind": "dmp", "frame": "target", "dims": 7, "basis": 5, "duration": "800 ms", "weights": "@w"},
        "data": {"w": {"type": "f32", "count": 35, "values": [round(80 * math.cos(1.3 * i), 3) for i in range(35)]}},
        "start": {"position": [0.0, 0.0, 0.10], "orientation": [1.0, 0.0, 0.0, 0.0], "grip": 0.08},
        "goal": {"position": [0.02, 0.0, 0.0], "orientation": list(q_normalize((0.0, 0.0, 0.0, 1.0))), "grip": 0.01},
    },
    "promp": {
        "description": "6-dimension ProMP, 5 basis functions; mean path and its spread.",
        "motion": {"kind": "promp", "frame": "target", "dims": 6, "basis": 5, "duration": "1.5 s", "mean": "@m", "spread": "@s"},
        "data": {
            "m": {"type": "f32", "count": 30, "values": [round(0.1 * math.sin(0.4 * i), 4) for i in range(30)]},
            "s": {"type": "f32", "count": 30, "values": [round(0.005 + 0.001 * (i % 5), 4) for i in range(30)]},
        },
    },
    "spline": {
        "description": "7-dimension spline through three timed waypoints with a quarter turn about z.",
        "motion": {"kind": "spline", "frame": "target", "dims": 7, "duration": "2 s", "points": "@p"},
        "data": {"p": {"type": "f32", "count": 27, "values": [
            0.0, 0.10, 0.00, 0.20, 1.0, 0.0, 0.0, 0.0, 0.08,
            0.75, 0.05, 0.05, 0.10, 0.9238795, 0.0, 0.0, 0.3826834, 0.06,
            2.0, 0.00, 0.00, 0.00, 0.7071068, 0.0, 0.0, 0.7071068, 0.02,
        ]}},
    },
    "force": {
        "description": "Force profile: press down to 20 N, hold, release.",
        "motion": {"kind": "force", "frame": "target", "duration": "1 s", "points": "@p"},
        "data": {"p": {"type": "f32", "count": 28, "values": [
            0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
            0.2, 0.0, 0.0, -20.0, 0.0, 0.0, 0.0,
            0.8, 0.0, 0.0, -20.0, 0.0, 0.0, 0.5,
            1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        ]}},
    },
}


def pose(entry):
    if entry is None:
        return None
    return Pose(tuple(entry["position"]), tuple(entry["orientation"]), entry["grip"])


def columns(motion):
    if motion["kind"] == "force":
        return ["t", "fx", "fy", "fz", "tx", "ty", "tz"]
    names = ["t", "x", "y", "z", "qw", "qx", "qy", "qz"]
    return names + (["grip"] if motion["dims"] == 7 else [])


def build(case):
    samples = evaluate(case["motion"], case["data"], pose(case.get("start")), pose(case.get("goal")))
    result = dict(case)
    result["integration_step"] = STEP
    result["sample_rate"] = SAMPLE_RATE
    result["columns"] = columns(case["motion"])
    result["samples"] = [[round(v, 9) for v in s.row()] for s in samples]
    if case["motion"]["kind"] == "promp":
        result["spread_columns"] = ["x", "y", "z", "rx", "ry", "rz"]
        result["spread"] = [[round(v, 9) for v in s.spread] for s in samples]
    return result


def dump(result):
    """JSON with one sample row per line, so the files diff and read well."""
    rows = {key: result.pop(key) for key in ("samples", "spread") if key in result}
    text = json.dumps(result, indent=1)[:-2]
    for key, values in rows.items():
        lines = ",\n".join("  " + json.dumps(row) for row in values)
        text += f',\n "{key}": [\n{lines}\n ]'
    return text + "\n}\n"


if __name__ == "__main__":
    for name, case in CASES.items():
        path = HERE / f"{name}.json"
        path.write_text(dump(build(case)), encoding="utf-8")
        print("wrote", path.name)
