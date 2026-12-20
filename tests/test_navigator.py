"""Navigator skeleton: the Delivery Agent drives a thin car through the navigator.

The runtime runs on a manual clock, but navigation jobs run on worker threads
that wait in real time for the car's replies, so the loop below also sleeps a
little on every step.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

import pytest

from backend import db
from backend import protocol as p
from backend.config import Config
from backend.navigator import Navigator, SkeletonPlan
from backend.navigator import contract as c
from backend.navigator.robot_io import RobotIO
from backend.runtime import Runtime


class ManualClock:
    def __init__(self, start):
        self.t = start
        self.speed = 1

    def now(self):
        return self.t


class NavHarness:
    STEP = 0.25

    def __init__(self, tmp_path, *, plan=None, motion_timeout=5.0, config=None):
        noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        self.clock = ManualClock(noon)
        self.connection = db.init_db(tmp_path / "nav.db")
        self.config = config or Config(load_timeout=3, reminder_interval=4, confirm_timeout=40,
                                       max_start_delay=8, critical_repeat_interval=20)
        self.plan = plan or SkeletonPlan()

        def factory(ctx):
            return Navigator(ctx, plan=self.plan,
                             robot=RobotIO(ctx.bus, ctx.clock, motion_timeout=motion_timeout))

        self.runtime = Runtime(self.connection, self.config, self.clock, navigator=factory, seed=1)
        self.car = self.runtime.robot
        self.log = []
        for topic in [*p.TOPICS, *c.TOPICS]:
            self.runtime.bus.subscribe(topic, lambda m, t=topic: self.log.append((t, m)))
        self.step()

    def step(self):
        self.runtime.step(self.clock.t)

    def advance_until(self, until, sim_limit=600, wall_limit=20.0):
        wall_end = time.monotonic() + wall_limit
        end = self.clock.t + sim_limit
        while self.clock.t < end and time.monotonic() < wall_end:
            self.clock.t += self.STEP
            self.step()
            if until():
                return True
            time.sleep(0.002)
        return False

    def dose(self):
        return db.create_dose_now(self.connection, "Test medicine", 1, self.clock.now())

    def status(self, dose_id):
        return db.get_dose(self.connection, dose_id)["status"]

    def messages(self, topic, **match):
        return [m for t, m in self.log if t == topic and all(m.get(k) == v for k, v in match.items())]

    def failure_reasons(self, dose_id):
        return [m["reason"] for m in self.messages(p.FAILURE, dose_id=dose_id)]

    def sim(self, action, **extra):
        self.runtime.bus.publish(p.SIM_CONTROL, p.envelope(
            "test", self.clock.now(), {"device": "robot", "action": action, **extra}))
        self.step()

    def delivery_mode(self):
        return self.runtime.agents[1].mode

    def close(self):
        self.runtime.navigator.stop()
        self.runtime.navigator.join(2)
        self.connection.close()


@pytest.fixture
def make(tmp_path):
    made = []

    def factory(**kwargs):
        folder = tmp_path / f"n{len(made)}"
        folder.mkdir()
        harness = NavHarness(folder, **kwargs)
        made.append(harness)
        return harness

    yield factory
    for harness in made:
        harness.close()


def moves(h, cmd=None):
    return [m for m in h.car.received if cmd is None or m["cmd"] == cmd]


# ---------------------------------------------------------------- happy path


def test_full_delivery_through_the_navigator(make):
    h = make()
    dose_id = h.dose()
    assert h.advance_until(lambda: h.messages(p.ARRIVED, dose_id=dose_id))
    assert h.car.calls == 1
    assert [m["cmd"] for m in moves(h)][:3] == ["forward", "turn", "forward"]
    assert moves(h, "camera_tilt")

    h.sim("press_button")   # the cup is emptied
    assert h.advance_until(lambda: h.delivery_mode() == "IDLE" and h.car.state == "IDLE")
    assert h.status(dose_id) == "taken"
    assert h.messages(p.DOSE_DONE, dose_id=dose_id)[0]["method"] == c.CONFIRM_WEIGHT
    assert h.messages(c.NAVIGATOR_EVENT, event=c.NAV_DOCKED)
    assert abs(h.car.x) < 1e-6 and abs(h.car.y) < 1e-6
    for message in moves(h):
        assert c.check_motion(message) == []


def test_every_navigator_message_uses_the_envelope(make):
    h = make()
    h.dose()
    assert h.advance_until(lambda: h.messages(p.ARRIVED))
    sent = [m for t, m in h.log if t in (c.ROBOT_MOTION, c.ROBOT_ALERT, c.NAVIGATOR_EVENT)]
    assert sent
    assert all(p.is_valid(m) and m["source"] == "navigator" for m in sent)


# ---------------------------------------------------------------- failures


def test_patient_not_found_fails_the_dose_and_comes_home(make):
    h = make(plan=SkeletonPlan(found=False))
    dose_id = h.dose()
    assert h.advance_until(lambda: h.failure_reasons(dose_id))
    assert h.failure_reasons(dose_id) == [c.PATIENT_NOT_FOUND]
    assert h.advance_until(lambda: h.delivery_mode() == "IDLE" and h.car.state == "IDLE")
    assert h.status(dose_id) == "failed"
    assert h.messages(c.NAVIGATOR_EVENT, event=c.NAV_DOCKED)


def test_obstacle_fails_with_path_blocked_and_backs_home(make):
    h = make(plan=SkeletonPlan(route=(("forward", 0.5), ("turn", 90.0), ("forward", 1.0))))
    dose_id = h.dose()
    # Block the second forward leg: wait until the turn has been sent.
    assert h.advance_until(lambda: moves(h, "turn"))
    h.sim("block")
    assert h.advance_until(lambda: h.failure_reasons(dose_id))
    assert h.failure_reasons(dose_id) == [p.PATH_BLOCKED]
    h.sim("unblock")
    assert h.advance_until(lambda: h.delivery_mode() == "IDLE")
    assert abs(h.car.x) < 1e-6 and abs(h.car.y) < 1e-6


def test_silent_car_gives_motion_timeout_and_is_left_stopped(make):
    h = make(motion_timeout=0.3)
    dose_id = h.dose()
    assert h.advance_until(lambda: h.delivery_mode() == "EN_ROUTE")
    h.sim("mute")
    assert h.advance_until(lambda: h.failure_reasons(dose_id))
    assert h.failure_reasons(dose_id) == [c.MOTION_TIMEOUT]
    # Getting home times out too: the car is told to stop where it is.
    assert h.advance_until(lambda: h.delivery_mode() == "IDLE")
    assert h.messages(p.ROBOT_COMMAND, action=p.CMD_STOP, reason=c.MOTION_TIMEOUT)
    assert moves(h, "stop")


def test_search_timeout_cancels_the_search(make):
    long_route = tuple(("forward", 1.0) for _ in range(20))
    h = make(plan=SkeletonPlan(route=long_route), config=Config(
        load_timeout=3, reminder_interval=4, confirm_timeout=40, max_start_delay=8,
        critical_repeat_interval=20, search_timeout=15, delivery_timeout=5))
    dose_id = h.dose()
    assert h.advance_until(lambda: h.failure_reasons(dose_id))
    # The navigator gets search_timeout (15 s), not the old delivery_timeout (5 s).
    started = h.messages(p.DELIVERY_STARTED, dose_id=dose_id)[0]["ts"]
    failed = h.messages(p.FAILURE, dose_id=dose_id)[0]["ts"]
    assert failed - started >= 15
    assert h.failure_reasons(dose_id) == [p.DELIVERY_TIMEOUT]
    assert h.advance_until(lambda: h.delivery_mode() == "IDLE")
    assert not h.messages(c.NAVIGATOR_EVENT, event=c.NAV_ARRIVED)


def test_emergency_stop_cancels_the_job(make):
    h = make(plan=SkeletonPlan(route=tuple(("forward", 1.0) for _ in range(10))))
    dose_id = h.dose()
    assert h.advance_until(lambda: len(moves(h, "forward")) >= 2)
    h.runtime.bus.publish(p.ROBOT_EVENT, p.envelope(
        "robot", h.clock.now(), {"event": p.EV_EMERGENCY_STOP}, dose_id))
    assert h.advance_until(lambda: h.delivery_mode() == "IDLE")
    h.runtime.navigator.join(2)
    assert h.runtime.navigator.busy is None
    sent = len(moves(h, "forward"))
    h.advance_until(lambda: False, sim_limit=20, wall_limit=0.5)
    assert len(moves(h, "forward")) == sent   # no more driving after the stop


# ---------------------------------------------------------------- pieces


def test_robot_io_refuses_bad_commands(make):
    h = make()
    with pytest.raises(ValueError):
        h.runtime.navigator.robot.send_motion("camera_tilt", angle_deg=80)


def test_without_navigator_nothing_changes(tmp_path):
    noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    clock = ManualClock(noon)
    connection = db.init_db(tmp_path / "plain.db")
    runtime = Runtime(connection, Config(), clock, seed=1)
    try:
        assert runtime.navigator is None
        assert runtime.agents[1].navigator is None
        assert type(runtime.robot).__name__ == "RobotSim"
        assert threading.active_count() >= 1
    finally:
        connection.close()
