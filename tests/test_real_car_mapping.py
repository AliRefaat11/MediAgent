"""Mapping with the real car: its answers, its slow camera, and when the page may start it."""
import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.main import parse_args
from backend.navigator import contract as c, mapper, planner, real_car
from backend.navigator.explore import Explorer
from backend.navigator.real_car import CarFault, RealCar, RealCarPlan
from backend.navigator.robot_io import Cancelled
from tests.fake_world import OfflineCar, World, make_perceive


class Session:
    """Answers each move with the next scripted result."""

    def __init__(self, *results):
        self.results, self.moves, self.cancel = list(results), [], threading.Event()
        self.io = SimpleNamespace(state={"code": "car-2026-12-30b"})

    def _next(self, *move):
        self.moves.append(move)
        result = self.results.pop(0) if self.results else "done"
        return {"result": result} if result == "no_answer" else {"event": "motion_done", "result": result}

    def forward(self, metres, speed):
        reply = self._next("forward", metres)
        return {"result": c.RESULT_TIMEOUT} if reply["result"] == "no_answer" else reply

    def turn(self, degrees):
        return self._next("turn", degrees)


@pytest.fixture(autouse=True)
def sizes(monkeypatch):
    """apply_measurements changes module values; put them back after each test."""
    monkeypatch.setattr(mapper, "CAMERA", mapper.CAMERA)
    before, sonar, radius = dict(mapper.CAMERA), dict(mapper.SONAR), planner.ROBOT_RADIUS
    yield
    mapper.CAMERA.update(before)
    mapper.SONAR.update(sonar)
    planner.ROBOT_RADIUS = radius


def test_a_stuck_car_backs_out_and_goes_on():
    session = Session("stuck", "done")
    reply = RealCar(session, "http://x").forward(0.5)
    assert reply["result"] == c.RESULT_OBSTACLE and session.moves[1] == ("forward", -0.15)
    reply = RealCar(Session("tilted"), "http://x").forward(0.5)
    assert (reply["result"], reply["reason"]) == (c.RESULT_OBSTACLE, "tilted")


@pytest.mark.parametrize("results,reason", [
    (["stuck", "stuck"], c.CAR_STUCK), (["sensor_fault"], c.CAR_SENSOR_FAULT),
    (["emergency_stop"], c.CAR_STOPPED), (["no_answer"], c.MOTION_TIMEOUT),
    (["connection_lost"], c.MOTION_TIMEOUT)])
def test_a_fault_ends_the_run_with_its_reason(results, reason):
    with pytest.raises(CarFault) as fault:
        RealCar(Session(*results), "http://x").forward(0.5)
    assert fault.value.reason == reason and reason in c.FAILURE_REASONS


def jpeg(size):
    out = io.BytesIO()
    Image.new("RGB", size, "grey").save(out, "JPEG")
    return out.getvalue()


def test_broken_pictures_are_taken_again(monkeypatch):
    monkeypatch.setattr(real_car, "SETTLE_S", 0)
    good = jpeg((640, 480))
    answers = [good[:len(good) // 2], None, good]

    def urlopen(url, timeout):
        assert url == "http://cam/capture"
        data = answers.pop(0) if answers else None
        if data is None:
            raise TimeoutError
        return io.BytesIO(data)

    monkeypatch.setattr(real_car.urllib.request, "urlopen", urlopen)
    session = Session()
    monkeypatch.setattr(session.cancel, "wait", lambda s: False)
    car = RealCar(session, "http://cam")
    assert car.frame().size == (320, 240)
    with pytest.raises(CarFault) as fault:
        car.frame()
    assert fault.value.reason == c.CAMERA_OFFLINE
    session.cancel.wait = lambda s: True               # Stop pressed while waiting for a picture
    with pytest.raises(Cancelled):
        car.frame()


def test_it_does_not_reverse_to_a_dock_it_cannot_see(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    world = World()
    car = OfflineCar(world)
    explorer = Explorer(car, make_perceive(world), out_dir=str(tmp_path), log=lambda s: None, blind_dock=False)
    explorer.run(max_stops=2)
    assert not explorer.go_home()
    assert car.pose()[0] > 0.5


def test_measurements_are_used():
    real_car.apply_measurements({"camera_height_m": 0.2, "reach_m": 0.25, "sonar_forward_m": 0.14})
    assert mapper.CAMERA["height_m"] == 0.2 and mapper.SONAR["forward_m"] == 0.14
    assert planner.ROBOT_RADIUS == pytest.approx(0.27)


def test_plan_checks_the_car_and_the_laptop(monkeypatch):
    plan = RealCarPlan(log=lambda s: None)
    assert plan._wrong_code(Session()) is None
    webots = SimpleNamespace(io=SimpleNamespace(state={"code": c.EXPECTED_CAR_CODE}))
    assert plan._wrong_code(webots)["reason"] == c.CAR_CODE_MISMATCH
    monkeypatch.setattr(real_car.importlib.util, "find_spec", lambda name: None)
    assert "torch" in plan.mapping_blocker()
    monkeypatch.setattr(real_car.importlib.util, "find_spec", lambda name: object())
    assert plan.mapping_blocker() is None


def test_command_line():
    args = parse_args(["--real-car", "--dashboard", "--maps", "m"])
    assert args.mqtt and args.navigator and not args.search
    for bad in (["--real-car", "--webots"], ["--maps", "m"], ["--real-car", "--patient-photos", "p"]):
        with pytest.raises(SystemExit):
            parse_args(bad)
