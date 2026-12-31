"""The backend with the messages the real ESP32 car and dispenser send."""
from __future__ import annotations

import pytest

from backend import protocol as p
from backend.navigator import contract as c
from backend.navigator.plan import DeliveryPlan
from tests.test_navigator import NavHarness


@pytest.fixture
def h(tmp_path):
    harness = NavHarness(tmp_path)
    yield harness
    harness.runtime.navigator.stop()
    harness.connection.close()


def commands(h, cmd):
    return [m for t, m in h.log if t == c.ROBOT_MOTION and m["cmd"] == cmd]


def reasons(h, dose_id):
    return [m["reason"] for t, m in h.log if t == p.FAILURE and m["dose_id"] == dose_id]


def test_real_car_is_told_it_arrived_and_docked(h):
    h.car.code = "car-2026-12-30b"
    dose = h.dose()
    assert h.advance_until(lambda: any(t == p.ARRIVED for t, _ in h.log))
    h.runtime.control_queue.put("confirm")
    assert h.advance_until(lambda: len(commands(h, "report")) == 2)
    assert [m["event"] for m in commands(h, "report")] == ["arrived", "docked"]
    assert commands(h, "call_patient") and not [t for t, _ in h.log if t == c.ROBOT_ALERT]
    assert h.status(dose) == "taken"


def test_webots_car_gets_no_real_car_commands(h):
    h.dose()
    assert h.advance_until(lambda: any(t == p.ARRIVED for t, _ in h.log))
    assert not commands(h, "report") and not commands(h, "call_patient")


def test_lifted_cup_is_only_the_backup(h):
    dose = h.dose()
    assert h.advance_until(lambda: any(t == p.ARRIVED for t, _ in h.log))
    h.runtime.bus.publish(p.ROBOT_EVENT, p.envelope(
        "robot", h.clock.now(), {"event": "confirmed", "method": "cup"}, dose))
    h.advance_until(lambda: False, sim_limit=5)
    assert h.status(dose) == "active"
    assert h.advance_until(lambda: h.status(dose) != "active")     # the deadline passes
    assert h.status(dose) == "taken"


@pytest.mark.parametrize("error, orders", [("double_drop", 1), ("check_cup", 1), ("no_robot", 3)])
def test_dispenser_errors(h, error, orders):
    """Errors a person must look at are not asked again and keep their name."""
    h.runtime.dispenser.powered = False          # this test answers instead of the simulator
    sent = []

    def answer(m):
        sent.append(m)
        h.runtime.bus.publish(p.DISPENSER_STATUS, p.envelope(
            "dispenser", h.clock.now(),
            {"loaded": False, "error": error, "attempt": m["attempt"], "slot": m["slot"]}, m["dose_id"]))

    h.runtime.bus.subscribe(p.DISPENSER_COMMAND, answer)
    dose = h.dose()
    assert h.advance_until(lambda: reasons(h, dose))
    assert len(sent) == orders
    assert reasons(h, dose) == [error if orders == 1 else "load_failed"]


def test_search_refuses_the_real_car():
    class Session:
        class io:
            state = {"code": "car-2026-12-30b"}

    said = []
    assert DeliveryPlan(log=said.append)._wrong_code(Session)["reason"] == c.CAR_CODE_MISMATCH
    assert "--real-car" in said[0]
