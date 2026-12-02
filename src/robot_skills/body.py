"""Python reference for the RS body adapter interface (include/rs_body.h, ABI version 1).

A robot maker implements ten calls: locate, evaluate, move, grasp, release,
apply, read_wrench, say, halt and status. ``Body`` is the Python form of that
interface, ``CBody`` loads an adapter written in C, Delphi or any language
that exports ``rs_body_v1``, and ``FakeBody`` is a scripted body for tests.
"""

from __future__ import annotations

import ctypes
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import IntEnum

from .motion import Pose, Sample

ABI_VERSION = 1
ENTRY = "rs_body_v1"
EFFECTORS = ("left", "right", "base", "head")


class Result(IntEnum):
    OK = 0
    UNSUPPORTED = 1
    ARGUMENT = 2
    NOT_FOUND = 3
    BUSY = 4
    FAULT = 5


class Tri(IntEnum):
    FALSE = 0
    TRUE = 1
    UNKNOWN = 2

    @staticmethod
    def of(value: bool | None) -> "Tri":
        return Tri.UNKNOWN if value is None else Tri.TRUE if value else Tri.FALSE


class State(IntEnum):
    RUNNING = 0
    SUCCEEDED = 1
    FAILED = 2
    IDLE = 3
    HALTED = 4
    FAULTED = 5


class Event(IntEnum):
    NONE = 0
    LIMIT = 1
    SLIP = 2
    ROBOT_LIMIT = 3
    LOST = 4
    UNREACHABLE = 5
    OTHER = 6


Wrench = tuple[float, float, float, float, float, float]   # fx, fy, fz (N), tx, ty, tz (Nm)


@dataclass(frozen=True)
class Caps:
    """Caps for one action; 0 means no cap from the skill."""
    force: float = 0.0
    torque: float = 0.0
    speed: float = 0.0


@dataclass(frozen=True)
class Status:
    state: State
    event: Event = Event.NONE
    progress: float = 0.0
    reason: str = ""


class BodyError(RuntimeError):
    def __init__(self, call: str, result: int):
        super().__init__(f"{call} returned {Result(result).name if result in Result._value2member_map_ else result}")
        self.call, self.result = call, result


class Body(ABC):
    """The ten body calls. Calls never block; actions return a handle to poll with status."""

    @abstractmethod
    def locate(self, ref: str) -> Pose | None:
        """World pose of an object, part or effector, or None if it is not seen."""

    @abstractmethod
    def evaluate(self, predicate: str, args: tuple[str, ...]) -> Tri: ...

    @abstractmethod
    def move(self, effector: str, frame: str, points: list[Sample], caps: Caps = Caps()) -> int: ...

    @abstractmethod
    def grasp(self, hand: str, ref: str, caps: Caps = Caps()) -> int: ...

    @abstractmethod
    def release(self, hand: str) -> int: ...

    @abstractmethod
    def apply(self, hand: str, frame: str, points: list[tuple[float, Wrench]], caps: Caps = Caps()) -> int: ...

    @abstractmethod
    def read_wrench(self, hand: str) -> Wrench | None: ...

    @abstractmethod
    def say(self, text: str) -> int: ...

    @abstractmethod
    def halt(self, action: int = 0) -> None: ...

    @abstractmethod
    def status(self, action: int = 0) -> Status: ...


# ---------------------------------------------------------------- C binding

class CPose(ctypes.Structure):
    _fields_ = [("position", ctypes.c_double * 3), ("orientation", ctypes.c_double * 4)]


class CWrench(ctypes.Structure):
    _fields_ = [("force", ctypes.c_double * 3), ("torque", ctypes.c_double * 3)]


class CPathPoint(ctypes.Structure):
    _fields_ = [("t", ctypes.c_double), ("position", ctypes.c_double * 3),
                ("orientation", ctypes.c_double * 4), ("grip", ctypes.c_double)]


class CWrenchPoint(ctypes.Structure):
    _fields_ = [("t", ctypes.c_double), ("wrench", CWrench)]


class CCaps(ctypes.Structure):
    _fields_ = [("force", ctypes.c_double), ("torque", ctypes.c_double), ("speed", ctypes.c_double)]


class CStatusInfo(ctypes.Structure):
    _fields_ = [("state", ctypes.c_int32), ("event", ctypes.c_int32),
                ("progress", ctypes.c_double), ("reason", ctypes.c_char * 64)]


_ctx, _str, _res, _handle = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32)
_FN = ctypes.CFUNCTYPE


class CBodyTable(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
        ("context", ctypes.c_void_p),
        ("locate", _FN(_res, _ctx, _str, ctypes.POINTER(CPose))),
        ("evaluate", _FN(_res, _ctx, _str, ctypes.POINTER(_str), ctypes.c_int32, ctypes.POINTER(ctypes.c_int32))),
        ("move", _FN(_res, _ctx, _str, _str, ctypes.POINTER(CPathPoint), ctypes.c_int32, ctypes.POINTER(CCaps), _handle)),
        ("grasp", _FN(_res, _ctx, _str, _str, ctypes.POINTER(CCaps), _handle)),
        ("release", _FN(_res, _ctx, _str, _handle)),
        ("apply", _FN(_res, _ctx, _str, _str, ctypes.POINTER(CWrenchPoint), ctypes.c_int32, ctypes.POINTER(CCaps), _handle)),
        ("read_wrench", _FN(_res, _ctx, _str, ctypes.POINTER(CWrench))),
        ("say", _FN(_res, _ctx, _str, _handle)),
        ("halt", _FN(_res, _ctx, ctypes.c_uint32)),
        ("status", _FN(_res, _ctx, ctypes.c_uint32, ctypes.POINTER(CStatusInfo))),
    ]


def _caps(caps: Caps) -> CCaps:
    return CCaps(caps.force, caps.torque, caps.speed)


class CBody(Body):
    """A body adapter in a shared library that exports rs_body_v1."""

    def __init__(self, path: str):
        self.library = ctypes.CDLL(path)
        entry = getattr(self.library, ENTRY)
        entry.restype = ctypes.POINTER(CBodyTable)
        entry.argtypes = []
        pointer = entry()
        if not pointer:
            raise BodyError(ENTRY, Result.FAULT)
        self.table = pointer.contents
        if self.table.abi_version != ABI_VERSION:
            raise BodyError(f"{ENTRY} ABI version {self.table.abi_version}", Result.UNSUPPORTED)

    def _call(self, name: str, *args) -> None:
        result = getattr(self.table, name)(self.table.context, *args)
        if result != Result.OK:
            raise BodyError(name, result)

    def _action(self, name: str, *args) -> int:
        handle = ctypes.c_uint32(0)
        self._call(name, *args, ctypes.byref(handle))
        return handle.value

    def locate(self, ref):
        pose = CPose()
        result = self.table.locate(self.table.context, ref.encode(), ctypes.byref(pose))
        if result == Result.NOT_FOUND:
            return None
        if result != Result.OK:
            raise BodyError("locate", result)
        return Pose(tuple(pose.position), tuple(pose.orientation))

    def evaluate(self, predicate, args):
        values = (ctypes.c_char_p * len(args))(*(arg.encode() for arg in args))
        answer = ctypes.c_int32(Tri.UNKNOWN)
        self._call("evaluate", predicate.encode(), values, len(args), ctypes.byref(answer))
        return Tri(answer.value)

    def move(self, effector, frame, points, caps=Caps()):
        array = (CPathPoint * len(points))(*(
            CPathPoint(p.t, p.position, p.orientation, -1.0 if p.grip is None else p.grip) for p in points))
        return self._action("move", effector.encode(), frame.encode(), array, len(points), ctypes.byref(_caps(caps)))

    def grasp(self, hand, ref, caps=Caps()):
        return self._action("grasp", hand.encode(), ref.encode(), ctypes.byref(_caps(caps)))

    def release(self, hand):
        return self._action("release", hand.encode())

    def apply(self, hand, frame, points, caps=Caps()):
        array = (CWrenchPoint * len(points))(*(CWrenchPoint(t, CWrench(w[:3], w[3:])) for t, w in points))
        return self._action("apply", hand.encode(), frame.encode(), array, len(points), ctypes.byref(_caps(caps)))

    def read_wrench(self, hand):
        wrench = CWrench()
        result = self.table.read_wrench(self.table.context, hand.encode(), ctypes.byref(wrench))
        if result in (Result.NOT_FOUND, Result.UNSUPPORTED):
            return None
        if result != Result.OK:
            raise BodyError("read_wrench", result)
        return tuple(wrench.force) + tuple(wrench.torque)

    def say(self, text):
        return self._action("say", text.encode())

    def halt(self, action=0):
        self._call("halt", action)

    def status(self, action=0):
        info = CStatusInfo()
        self._call("status", action, ctypes.byref(info))
        return Status(State(info.state), Event(info.event), info.progress, info.reason.decode(errors="replace"))


# ---------------------------------------------------------------- scripted body

@dataclass
class FakeBody(Body):
    """A scripted body for tests: poses, predicate answers and wrenches are set by the test.

    Every action succeeds at once unless its call name is in ``fail``, which
    maps it to the event it fails with. Calls are recorded in ``log``.
    """

    poses: dict[str, Pose] = field(default_factory=dict)
    facts: dict[tuple[str, ...], Tri] = field(default_factory=dict)
    wrenches: dict[str, Wrench] = field(default_factory=dict)
    capabilities: set[str] = field(default_factory=lambda: {"left", "right", "head", "speaker"})
    fail: dict[str, Event] = field(default_factory=dict)
    state: State = State.IDLE
    log: list[tuple] = field(default_factory=list)
    _actions: dict[int, Status] = field(default_factory=dict)

    def _start(self, call: str, *args) -> int:
        self.log.append((call, *args))
        if self.state == State.FAULTED:
            raise BodyError(call, Result.FAULT)
        handle = len(self._actions) + 1
        event = self.fail.get(call)
        self._actions[handle] = Status(State.FAILED, event, 0.0) if event else Status(State.SUCCEEDED, progress=1.0)
        return handle

    def locate(self, ref):
        self.log.append(("locate", ref))
        return self.poses.get(ref)

    def evaluate(self, predicate, args):
        self.log.append(("evaluate", predicate, *args))
        return self.facts.get((predicate, *args), Tri.UNKNOWN)

    def move(self, effector, frame, points, caps=Caps()):
        if effector not in self.capabilities:
            raise BodyError("move", Result.NOT_FOUND)
        return self._start("move", effector, frame, len(points))

    def grasp(self, hand, ref, caps=Caps()):
        return self._start("grasp", hand, ref)

    def release(self, hand):
        return self._start("release", hand)

    def apply(self, hand, frame, points, caps=Caps()):
        return self._start("apply", hand, frame, len(points))

    def read_wrench(self, hand):
        self.log.append(("read_wrench", hand))
        return self.wrenches.get(hand)

    def say(self, text):
        if "speaker" not in self.capabilities:
            raise BodyError("say", Result.UNSUPPORTED)
        return self._start("say", text)

    def halt(self, action=0):
        self.log.append(("halt", action))
        for handle in ([action] if action else list(self._actions)):
            if self._actions.get(handle, Status(State.IDLE)).state == State.RUNNING:
                self._actions[handle] = Status(State.HALTED)

    def status(self, action=0):
        if action == 0:
            return Status(self.state)
        if action not in self._actions:
            raise BodyError("status", Result.NOT_FOUND)
        return self._actions[action]
