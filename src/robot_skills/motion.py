"""Reference evaluator for RS motions (spec v0.2, "Motion layer").

Turns a motion declaration and its data blocks into a sampled path in the
motion's frame. This is the reference the golden test files in
``tests/golden/`` were produced with; any other implementation (C, Delphi,
a robot controller) must reproduce those files within the tolerances in the
spec. Pure Python with no dependencies, written for clarity, not speed.

Run ``python -m robot_skills.motion skill.rsk <motion>`` to print a motion as
CSV: t, x, y, z, qw, qx, qy, qz[, grip], or t, fx, fy, fz, tx, ty, tz for a
force profile.
"""

from __future__ import annotations

import base64
import math
import struct
import sys
from dataclasses import dataclass, field

# ---------------------------------------------------------------- constants

ALPHA_Z = 25.0                 # DMP spring gain
BETA_Z = ALPHA_Z / 4.0         # critically damped
ALPHA_X = math.log(100.0)      # phase reaches 0.01 at the end of the duration
STEP = 0.001                   # reference integration step, seconds
SAMPLE_RATE = 100.0            # samples per second in golden files

Quaternion = tuple[float, float, float, float]   # (w, x, y, z), unit length
Vector = tuple[float, float, float]
IDENTITY: Quaternion = (1.0, 0.0, 0.0, 0.0)


class MotionError(ValueError):
    pass


@dataclass
class Pose:
    position: Vector = (0.0, 0.0, 0.0)
    orientation: Quaternion = IDENTITY
    grip: float = 0.0


@dataclass
class Sample:
    t: float
    position: Vector = (0.0, 0.0, 0.0)
    orientation: Quaternion = IDENTITY
    grip: float | None = None
    wrench: tuple[float, ...] | None = None
    spread: tuple[float, ...] | None = field(default=None)

    def row(self) -> list[float]:
        if self.wrench is not None:
            return [self.t, *self.wrench]
        values = [self.t, *self.position, *self.orientation]
        if self.grip is not None:
            values.append(self.grip)
        return values


# --------------------------------------------------------------- quaternions

def q_mul(a: Quaternion, b: Quaternion) -> Quaternion:
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def q_conj(q: Quaternion) -> Quaternion:
    return (q[0], -q[1], -q[2], -q[3])


def q_normalize(q: Quaternion) -> Quaternion:
    n = math.sqrt(sum(c * c for c in q))
    if n == 0:
        raise MotionError("Zero-length quaternion.")
    return tuple(c / n for c in q)  # type: ignore[return-value]


def q_log(q: Quaternion) -> Vector:
    """Half the rotation vector of q: theta * axis for q = (cos theta, sin theta axis)."""
    w, x, y, z = q
    if w < 0:                       # shortest way round
        w, x, y, z = -w, -x, -y, -z
    n = math.sqrt(x * x + y * y + z * z)
    if n < 1e-12:
        return (0.0, 0.0, 0.0)
    angle = math.atan2(n, w)
    return (angle * x / n, angle * y / n, angle * z / n)


def q_exp(r: Vector) -> Quaternion:
    """Inverse of q_log: (cos |r|, sin |r| r/|r|)."""
    n = math.sqrt(sum(c * c for c in r))
    if n < 1e-12:
        return IDENTITY
    s = math.sin(n) / n
    return (math.cos(n), r[0] * s, r[1] * s, r[2] * s)


def q_slerp(a: Quaternion, b: Quaternion, u: float) -> Quaternion:
    if sum(x * y for x, y in zip(a, b)) < 0:
        b = (-b[0], -b[1], -b[2], -b[3])
    delta = q_log(q_mul(b, q_conj(a)))
    return q_normalize(q_mul(q_exp((delta[0] * u, delta[1] * u, delta[2] * u)), a))


def rotation_vector_to_q(r: Vector) -> Quaternion:
    return q_exp((r[0] / 2, r[1] / 2, r[2] / 2))


# ---------------------------------------------------------------- data

def decode(block: dict) -> list[float]:
    """Numbers of a data block, from its list or little-endian base64.

    Listed values are rounded to the block's storage type first, so a list
    and the same numbers in base64 give identical results.
    """
    code, size = {"f16": ("e", 2), "f32": ("f", 4), "i16": ("h", 2)}[block["type"]]
    if "values" in block:
        values = block["values"]
        if block["type"] == "i16":
            values = [int(v) for v in values]
        raw = struct.pack(f"<{len(values)}{code}", *values)
    else:
        raw = base64.b64decode(block["b64"], validate=True)
    if len(raw) != size * block["count"]:
        raise MotionError("Data length does not match its count.")
    return [float(v[0]) for v in struct.iter_unpack("<" + code, raw)]


def seconds(text: str) -> float:
    number, unit = text.split()
    value = float(number)
    return value / 1000.0 if unit == "ms" else value


def _data(motion: dict, key: str, data: dict) -> list[float]:
    ref = motion.get(key)
    if not isinstance(ref, str) or not ref.startswith("@") or ref[1:] not in data:
        raise MotionError(f"Motion field {key} must name a data block with @.")
    return decode(data[ref[1:]])


def _times(duration: float) -> list[tuple[int, float]]:
    """(step index, time) of each sample, at SAMPLE_RATE, ending exactly at duration."""
    steps = round(duration / STEP)
    every = round(1.0 / SAMPLE_RATE / STEP)
    marks = list(range(0, steps + 1, every))
    if marks[-1] != steps:
        marks.append(steps)
    return [(m, m * STEP) for m in marks]


# ---------------------------------------------------------------- DMP

def dmp_basis(count: int) -> tuple[list[float], list[float]]:
    """Centres c_i (in phase) and widths h_i of the DMP basis functions."""
    if count == 1:
        return [1.0], [1.0]
    centres = [math.exp(-ALPHA_X * i / (count - 1)) for i in range(count)]
    widths = [1.0 / (centres[i + 1] - centres[i]) ** 2 for i in range(count - 1)]
    widths.append(widths[-1])
    return centres, widths


def _forcing(x: float, weights: list[float], centres, widths) -> float:
    psi = [math.exp(-h * (x - c) ** 2) for c, h in zip(centres, widths)]
    total = sum(psi)
    if total < 1e-10:
        return 0.0
    return x * sum(p * w for p, w in zip(psi, weights)) / total


def evaluate_dmp(motion: dict, data: dict, start: Pose, goal: Pose) -> list[Sample]:
    dims, basis = motion["dims"], motion["basis"]
    weights = _data(motion, "weights", data)
    if len(weights) != dims * basis:
        raise MotionError("DMP weight count must equal dims multiplied by basis.")
    rows = [weights[d * basis:(d + 1) * basis] for d in range(dims)]
    centres, widths = dmp_basis(basis)
    tau = seconds(motion["duration"])
    # State: position y, scaled velocity z, orientation q, scaled angular velocity eta, phase x.
    y = list(start.position) + ([start.grip] if dims == 7 else [])
    g = list(goal.position) + ([goal.grip] if dims == 7 else [])
    linear = [0, 1, 2] + ([6] if dims == 7 else [])
    z = [0.0] * len(y)
    q, q_goal = start.orientation, goal.orientation
    eta = [0.0, 0.0, 0.0]
    x = 1.0
    samples = []
    times = dict(_times(tau))
    last = max(times)
    for step in range(last + 1):
        if step in times:
            samples.append(Sample(
                times[step], (y[0], y[1], y[2]), q,
                y[3] if dims == 7 else None,
            ))
        if step == last:
            break
        forcing = [_forcing(x, rows[d], centres, widths) for d in range(dims)]
        # Position (and grip): tau z' = az (bz (g - y) - z) + f ; tau y' = z
        dz = [(ALPHA_Z * (BETA_Z * (g[i] - y[i]) - z[i]) + forcing[d]) / tau for i, d in enumerate(linear)]
        dy = [z[i] / tau for i in range(len(y))]
        # Orientation (Ude et al. 2014): tau eta' = az (bz 2 log(g * conj(q)) - eta) + f ; tau q' = 1/2 eta * q
        error = q_log(q_mul(q_goal, q_conj(q)))
        deta = [(ALPHA_Z * (BETA_Z * 2.0 * error[i] - eta[i]) + forcing[3 + i]) / tau for i in range(3)]
        half = STEP / (2.0 * tau)
        q = q_normalize(q_mul(q_exp((half * eta[0], half * eta[1], half * eta[2])), q))
        y = [y[i] + dy[i] * STEP for i in range(len(y))]
        z = [z[i] + dz[i] * STEP for i in range(len(z))]
        eta = [eta[i] + deta[i] * STEP for i in range(3)]
        x = x + (-ALPHA_X * x / tau) * STEP
    return samples


# ---------------------------------------------------------------- ProMP

def promp_basis(count: int, phase: float) -> list[float]:
    """Normalized Gaussian basis values at a phase between 0 and 1."""
    if count == 1:
        return [1.0]
    spacing = 1.0 / (count - 1)
    values = [math.exp(-((phase - i * spacing) ** 2) / (2.0 * spacing ** 2)) for i in range(count)]
    total = sum(values)
    return [v / total for v in values]


def evaluate_promp(motion: dict, data: dict) -> list[Sample]:
    dims, basis = motion["dims"], motion["basis"]
    mean = _data(motion, "mean", data)
    spread = _data(motion, "spread", data)
    if len(mean) != dims * basis or len(spread) != dims * basis:
        raise MotionError("ProMP mean and spread counts must equal dims multiplied by basis.")
    if any(s < 0 for s in spread):
        raise MotionError("ProMP spread values must not be negative.")
    duration = seconds(motion["duration"])
    samples = []
    for _, t in _times(duration):
        phi = promp_basis(basis, t / duration)
        value = [sum(p * mean[d * basis + i] for i, p in enumerate(phi)) for d in range(dims)]
        sd = [math.sqrt(sum((p * spread[d * basis + i]) ** 2 for i, p in enumerate(phi))) for d in range(dims)]
        samples.append(Sample(
            t, (value[0], value[1], value[2]),
            rotation_vector_to_q((value[3], value[4], value[5])),
            value[6] if dims == 7 else None, spread=tuple(sd),
        ))
    return samples


# ---------------------------------------------------------------- splines

def _rows(values: list[float], stride: int, duration: float, kind: str) -> list[list[float]]:
    if len(values) % stride or len(values) < 2 * stride:
        raise MotionError(f"A {kind} needs at least two points of {stride} numbers each.")
    rows = [values[i:i + stride] for i in range(0, len(values), stride)]
    if rows[0][0] != 0.0:
        raise MotionError(f"A {kind}'s first point must be at time 0.")
    if any(b[0] <= a[0] for a, b in zip(rows, rows[1:])):
        raise MotionError(f"A {kind}'s point times must increase.")
    if abs(rows[-1][0] - duration) > 1e-6:
        raise MotionError(f"A {kind}'s last point must be at its duration.")
    return rows


def _segment(rows, t: float) -> int:
    for k in range(len(rows) - 1):
        if t <= rows[k + 1][0]:
            return k
    return len(rows) - 2


def evaluate_spline(motion: dict, data: dict) -> list[Sample]:
    dims = motion["dims"]
    stride = 9 if dims == 7 else 8
    duration = seconds(motion["duration"])
    rows = _rows(_data(motion, "points", data), stride, duration, "spline")
    linear = [1, 2, 3] + ([8] if dims == 7 else [])
    for row in rows:
        quaternion = row[4:8]
        if abs(math.sqrt(sum(c * c for c in quaternion)) - 1.0) > 1e-3:
            raise MotionError("Spline orientations must be unit quaternions.")
    count = len(rows)

    def tangent(k: int, column: int) -> float:
        if k == 0 or k == count - 1:
            return 0.0
        return (rows[k + 1][column] - rows[k - 1][column]) / (rows[k + 1][0] - rows[k - 1][0])

    samples = []
    for _, t in _times(duration):
        k = _segment(rows, t)
        t0, t1 = rows[k][0], rows[k + 1][0]
        h = t1 - t0
        u = min(max((t - t0) / h, 0.0), 1.0)
        h00, h10 = 2 * u ** 3 - 3 * u ** 2 + 1, u ** 3 - 2 * u ** 2 + u
        h01, h11 = -2 * u ** 3 + 3 * u ** 2, u ** 3 - u ** 2
        value = [
            h00 * rows[k][c] + h10 * h * tangent(k, c) + h01 * rows[k + 1][c] + h11 * h * tangent(k + 1, c)
            for c in linear
        ]
        q = q_slerp(q_normalize(tuple(rows[k][4:8])), q_normalize(tuple(rows[k + 1][4:8])), u)
        samples.append(Sample(t, (value[0], value[1], value[2]), q, value[3] if dims == 7 else None))
    return samples


def evaluate_force(motion: dict, data: dict) -> list[Sample]:
    duration = seconds(motion["duration"])
    rows = _rows(_data(motion, "points", data), 7, duration, "force profile")
    samples = []
    for _, t in _times(duration):
        k = _segment(rows, t)
        t0, t1 = rows[k][0], rows[k + 1][0]
        u = min(max((t - t0) / (t1 - t0), 0.0), 1.0)
        wrench = tuple(rows[k][c] + u * (rows[k + 1][c] - rows[k][c]) for c in range(1, 7))
        samples.append(Sample(t, wrench=wrench))
    return samples


# ---------------------------------------------------------------- API

def evaluate(motion: dict, data: dict, start: Pose | None = None, goal: Pose | None = None) -> list[Sample]:
    """Sample a motion at SAMPLE_RATE in its frame.

    ``data`` maps data-block names to blocks as in the skill model. ``start``
    and ``goal`` are used by DMPs only; the goal defaults to the frame's origin.
    """
    kind = motion["kind"]
    if kind == "dmp":
        return evaluate_dmp(motion, data, start or Pose(), goal or Pose())
    if kind == "promp":
        return evaluate_promp(motion, data)
    if kind == "spline":
        return evaluate_spline(motion, data)
    if kind == "force":
        return evaluate_force(motion, data)
    raise MotionError(f"Unknown motion kind: {kind}")


def main(argv=None) -> int:
    from .validator import FORMATS_BY_SUFFIX, read_document
    from pathlib import Path

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m robot_skills.motion <skill file> <motion name>", file=sys.stderr)
        return 2
    path = Path(args[0])
    document = read_document(path.read_text(encoding="utf-8-sig"), FORMATS_BY_SUFFIX[path.suffix.lower()])
    motion = document.get("motions", {}).get(args[1])
    if motion is None:
        print(f"No motion named {args[1]!r}.", file=sys.stderr)
        return 1
    for sample in evaluate(motion, document.get("data", {})):
        print(",".join(f"{value:.6f}" for value in sample.row()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
