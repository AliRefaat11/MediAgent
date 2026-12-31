"""Navigator: the Delivery Agent's hands.

The Delivery Agent decides *what* happens (deliver, come back, stop). The
navigator decides *how* the car gets there, by sending low-level moves through
``RobotIO``, and reports the outcome on ``navigator/event``:

* ``arrived``: parked next to the patient
* ``not_found``: the search ended without finding the patient
* ``docked``: back on the dock
* ``mapped``: a mapping run finished (no dose)
* ``failed`` with a ``reason``: the job could not carry on

Each job runs on its own worker thread, so the single-threaded runtime loop
never blocks while the car drives. Starting a new job cancels the old one.

The navigation itself comes from a *plan*. ``SkeletonPlan`` is a stand-in that
drives a fixed route; the real mapping and face search will replace it.
"""
from __future__ import annotations

import threading
import traceback

from backend.core import Endpoint
from backend.protocol import PATH_BLOCKED
from backend.navigator import contract as c
from backend.navigator.robot_io import NAVIGATOR, Cancelled, RobotIO, RobotSession


class SkeletonPlan:
    """A fixed route instead of a real search.

    ``find_patient`` drives out of the dock along ``route`` (a list of
    ``("forward", metres)`` / ``("turn", degrees)`` steps), looks up and calls
    the patient. ``go_home`` drives the moves it made backwards and resets the
    odometry on the dock.
    """

    DEFAULT_ROUTE = (("forward", 0.5), ("turn", 90.0), ("forward", 1.0))

    def __init__(self, route=DEFAULT_ROUTE, *, found=True):
        self.route = tuple(route)
        self.found = found
        self.moves: list[tuple[str, float]] = []   # what was driven since the dock
        self._lock = threading.Lock()

    def find_patient(self, robot: RobotSession) -> dict:
        for kind, amount in self.route:
            reply = robot.forward(amount) if kind == "forward" else robot.turn(amount)
            failure = self._record(kind, amount, reply)
            if failure:
                return failure
        robot.tilt(35)
        robot.call_patient()
        robot.tilt(0)
        if not self.found:
            return {"event": c.NAV_NOT_FOUND}
        return {"event": c.NAV_ARRIVED}

    def go_home(self, robot: RobotSession) -> dict:
        with self._lock:
            moves, self.moves = list(self.moves), []
        for kind, amount in reversed(moves):
            reply = robot.forward(-amount) if kind == "forward" else robot.turn(-amount)
            if reply.get("result") == c.RESULT_TIMEOUT:
                return {"event": c.NAV_FAILED, "reason": c.MOTION_TIMEOUT}
        robot.reset_odom()
        return {"event": c.NAV_DOCKED}

    def _record(self, kind, asked, reply):
        result = reply.get("result")
        if kind == "forward":
            done = float(reply.get("travelled_m", asked if result == c.RESULT_DONE else 0.0))
            done = done if asked >= 0 else -abs(done)
        else:
            done = float(reply.get("turned_deg", asked if result == c.RESULT_DONE else 0.0))
        if done:
            with self._lock:
                self.moves.append((kind, done))
        if result == c.RESULT_OBSTACLE:
            return {"event": c.NAV_FAILED, "reason": PATH_BLOCKED}
        if result == c.RESULT_TIMEOUT:
            return {"event": c.NAV_FAILED, "reason": c.MOTION_TIMEOUT}
        return None


class Navigator:
    def __init__(self, ctx, *, plan=None, robot: RobotIO | None = None):
        self.out = Endpoint(ctx.bus, ctx.clock, NAVIGATOR)
        self.robot = robot or RobotIO(ctx.bus, ctx.clock)
        self.plan = plan or SkeletonPlan()
        self._lock = threading.Lock()
        self._job = None          # (name, dose_id, cancel event, thread)

    # ---------------------------------------------- called by the Delivery Agent

    def deliver(self, dose_id):
        self._start("deliver", dose_id, self.plan.find_patient)

    def return_to_dock(self, dose_id):
        self._start("return", dose_id, self.plan.go_home)

    def map_home(self):
        """Stage 1: map the flat (only plans that can, such as ``DeliveryPlan``)."""
        self._start("map", None, self.plan.map_home)

    def stop(self):
        """Cancel the current job and tell the car to stop where it is."""
        with self._lock:
            job, self._job = self._job, None
        if job is not None:
            job[2].set()
        self.robot.send_motion("stop")

    @property
    def busy(self) -> str | None:
        with self._lock:
            job = self._job
        return job[0] if job and job[3].is_alive() else None

    def join(self, timeout=None):
        """Wait for the current job to end (used by tests and on shutdown)."""
        with self._lock:
            job = self._job
        if job is not None:
            job[3].join(timeout)

    # -------------------------------------------------------------- jobs

    def _start(self, name, dose_id, work):
        cancel = threading.Event()
        thread = threading.Thread(target=self._run, args=(name, dose_id, work, cancel),
                                  name=f"navigator-{name}", daemon=True)
        with self._lock:
            old, self._job = self._job, (name, dose_id, cancel, thread)
        if old is not None:
            old[2].set()
        self.robot.dose_id = dose_id
        thread.start()

    def _run(self, name, dose_id, work, cancel):
        try:
            outcome = work(RobotSession(self.robot, cancel))
        except Cancelled:
            return
        except Exception:  # report it rather than leave the dose hanging
            traceback.print_exc()
            outcome = {"event": c.NAV_FAILED, "reason": c.NAVIGATOR_ERROR}
        if cancel.is_set():
            return
        if outcome.get("event") in c.REPORT_EVENTS:
            self.robot.report(outcome["event"])
        self.out.send(c.NAVIGATOR_EVENT, {"job": name, **outcome}, dose_id)
