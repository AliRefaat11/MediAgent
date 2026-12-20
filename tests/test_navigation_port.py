"""The mapping and delivery code ported from the Webots project, run offline.

Uses the floor plan of the simulated flat (tests/data/flat) with a perfect fake
car and fake vision, so it needs no Webots and no AI models. These tests catch
crashes and big mistakes; Webots runs remain the real measure.
"""
from __future__ import annotations

import math
import time

import numpy as np
import pytest

from backend.navigator import band as band_mod
from backend.navigator import mapper, planner
from backend.navigator.delivery import Delivery
from backend.navigator.explore import Explorer
from backend.navigator.search import load_grid, lookout_points
from tests.fake_world import DATA, FakeVision, OfflineCar, World, make_perceive, odom_to_world


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture(scope="module")
def grid():
    g, name = load_grid(DATA)
    assert name == "delivery_map.npy"
    return g


# ------------------------------------------------------------- map and plans


def test_saved_map_loads_and_has_floor(grid):
    state = grid.state()
    assert (state == 0).sum() * grid.res ** 2 > 20      # the flat is 8 x 6 m
    assert (state == 1).any()


def test_lookout_points_cover_the_flat(grid):
    points, cover = lookout_points(grid, (0.5, 0.0))
    # The Webots runs log the same plan from the dock: "12 look-out points cover 78%".
    assert len(points) == 12
    assert cover == 78


def test_planner_finds_a_path_into_another_room(grid):
    state = grid.plan_state()
    start = grid.cell(0.5, 0.0)
    # the kitchen in the odometry frame (world (-2.2, 1.0) -> x = Y + 2.6, y = -0.6 - X)
    goal, cells = planner.path_to(state, grid.res, start, grid.cell(3.6, 1.6), near_cells=10)
    assert goal is not None and len(cells) > 10


def test_band_guess_lands_near_the_patient(grid):
    locator = band_mod.BandLocator(grid)
    patient = (3.4, 1.4)
    rng = np.random.default_rng(1)
    for spot in [(0.5, 0.0), (1.5, 0.3), (2.5, -0.5), (3.0, 1.8), (1.2, 2.0), (2.2, 2.4)]:
        expected = locator.expected(*spot, len(locator.spots))
        k = int(np.argmin(np.hypot(locator.xy[:, 0] - patient[0], locator.xy[:, 1] - patient[1])))
        for _ in range(4):
            locator.add(float(expected[k] + rng.normal(0, 2)), (*spot, 0.0))
    locator.update()
    bx, by, _sure = locator.best()
    assert math.hypot(bx - patient[0], by - patient[1]) < 1.5


# ------------------------------------------------------------- mapping run


def test_explorer_maps_part_of_the_flat_and_docks(tmp_path, no_sleep):
    np.random.seed(1)
    world = World()
    car = OfflineCar(world)
    explorer = Explorer(car, make_perceive(world), out_dir=str(tmp_path), log=lambda s: None)
    summary = explorer.run(max_stops=2)
    assert summary["stops"] == 2
    assert summary["free_m2"] > 3
    assert (tmp_path / "explored_map.json").exists()
    assert explorer.go_home()
    x, y, _th = car.pose()
    assert math.hypot(x, y) < 0.15


# ------------------------------------------------------------- delivery


def place_patient(world, car, odom_xy, facing_world_deg):
    world.people["patient"] = (*odom_to_world(car, *odom_xy), math.radians(facing_world_deg))


def test_delivery_finds_the_patient_and_comes_back(tmp_path, no_sleep):
    world = World()
    car = OfflineCar(world)
    # living room, facing the room centre (world (-2.4, -0.6) facing about -66 deg)
    world.people["patient"] = (-2.4, -0.6, math.radians(-66))
    world.people["visitor"] = (1.4, 2.4, math.radians(-120))
    lines = []
    delivery = Delivery(car, FakeVision(world, car), lines.append, maps_dir=DATA, out_dir=str(tmp_path))
    result = delivery.find_patient()
    assert result["found"], "\n".join(lines)
    assert result["parked"]
    px, py = world.people["patient"][:2]
    gap = math.hypot(car.true[0] - px, car.true[1] - py)
    assert gap < 1.0, f"parked {gap:.2f} m from the patient"
    result = delivery.go_back()
    assert result["docked"], "\n".join(lines[-20:])
    x, y, _th = car.pose()
    assert math.hypot(x, y) < 0.15


def test_delivery_does_not_pick_the_visitor(tmp_path, no_sleep):
    world = World()
    car = OfflineCar(world)
    world.people["visitor"] = (-2.4, -0.6, math.radians(-66))   # where the patient was above
    lines = []
    delivery = Delivery(car, FakeVision(world, car), lines.append, maps_dir=DATA,
                        out_dir=str(tmp_path), use_band=False)
    result = delivery.find_patient()
    assert not result["found"]
    assert any("not the patient" in line for line in lines)
    assert delivery.go_back()["docked"]


def test_missing_map_says_so(tmp_path):
    with pytest.raises(FileNotFoundError, match="mapping"):
        load_grid(tmp_path)


def test_mapper_grid_round_trip():
    g = mapper.Grid()
    g.add_ray(0.0, 0.0, 0.0, 1.0, 1.0)
    assert g.state()[g.cell(1.0, 0.0)] in (-1, 1)
    assert g.state()[g.cell(0.5, 0.0)] == 0


# ------------------------------------------------------------- the navigator plan


class _Session:
    """Stands in for a RobotSession: only what DeliveryPlan touches itself."""

    def __init__(self, code=None):
        self.io = type("IO", (), {"state": {"code": code} if code else None})()
        self.resets = 0

    def reset_odom(self):
        self.resets += 1


def _plan(world, tmp_path, **kw):
    from backend.navigator.plan import DeliveryPlan

    cars = []

    def make_car(session):
        cars.append(OfflineCar(world))
        return cars[0]

    plan = DeliveryPlan(make_car=make_car, make_vision=lambda: FakeVision(world, cars[0]),
                        maps_dir=DATA, out_dir=str(tmp_path), log=lambda line: None, **kw)
    return plan, cars


def test_plan_arrives_then_docks(tmp_path, no_sleep):
    from backend.navigator import contract as c

    world = World()
    world.people["patient"] = (-2.4, -0.6, math.radians(-66))
    plan, cars = _plan(world, tmp_path)
    out = plan.find_patient(_Session())
    assert out["event"] == c.NAV_ARRIVED and out["parked"]
    home = _Session()
    out = plan.go_home(home)
    assert out["event"] == c.NAV_DOCKED
    assert home.resets == 1
    assert len(cars) == 1                      # one car and one map for both jobs


def test_plan_reports_not_found(tmp_path, no_sleep):
    from backend.navigator import contract as c

    plan, _ = _plan(World(), tmp_path, use_band=False)
    assert plan.find_patient(_Session())["event"] == c.NAV_NOT_FOUND


def test_plan_refuses_a_car_with_other_code(tmp_path):
    from backend.navigator import contract as c

    plan, cars = _plan(World(), tmp_path)
    out = plan.find_patient(_Session(code="2025-01-01a"))
    assert out == {"event": c.NAV_FAILED, "reason": c.CAR_CODE_MISMATCH}
    assert not cars                            # never moved


def test_plan_needs_a_photo_of_the_patient(tmp_path):
    from backend.navigator import contract as c
    from backend.navigator.plan import DeliveryPlan

    class NoFaces:
        def enroll(self, images):
            return 0

    photos = tmp_path / "photos"
    photos.mkdir()
    cars = []
    plan = DeliveryPlan(make_car=lambda s: cars.append(OfflineCar(World())) or cars[-1],
                        make_vision=NoFaces, maps_dir=DATA, out_dir=str(tmp_path),
                        patient_photos=[str(photos)], log=lambda line: None)
    session = _Session()
    assert plan.find_patient(session) == {"event": c.NAV_FAILED, "reason": c.NO_PATIENT_PHOTO}
    assert session.resets == 0                 # never left the dock


def test_photo_files_takes_files_and_folders(tmp_path):
    from backend.navigator.plan import photo_files

    (tmp_path / "a.jpg").write_bytes(b"x")
    (tmp_path / "b.PNG").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("x")
    one = tmp_path / "one.jpeg"
    one.write_bytes(b"x")
    found = photo_files([str(tmp_path), str(one), str(tmp_path / "missing.jpg")])
    assert sorted(map(lambda f: f.rsplit("\\", 1)[-1].rsplit("/", 1)[-1], found)) == \
        ["a.jpg", "b.PNG", "one.jpeg", "one.jpeg"]


def test_plan_learns_the_face_again_when_the_photos_change(tmp_path):
    from backend.navigator.plan import DeliveryPlan

    class CountingVision:
        def __init__(self):
            self.calls = []

        def enroll(self, images):
            self.calls.append(len(images))
            return len(images)

    from PIL import Image

    photos = tmp_path / "photos"
    photos.mkdir()
    Image.new("RGB", (8, 8)).save(photos / "a.jpg")
    vision = CountingVision()
    plan = DeliveryPlan(make_vision=lambda: vision, patient_photos=[str(photos)], log=lambda line: None)
    assert plan._vision(need_patient=True) is vision
    assert plan._vision(need_patient=True) is vision
    assert vision.calls == [1]                 # same photos: not learnt again
    Image.new("RGB", (8, 8)).save(photos / "b.jpg")
    plan._vision(need_patient=True)
    assert vision.calls == [1, 2]


def test_plan_reads_the_dashboard_photos_main_first(tmp_path, monkeypatch):
    import sqlite3

    from backend.navigator import plan as plan_mod

    uploads = tmp_path / "dashboard" / "static" / "uploads" / "patients"
    uploads.mkdir(parents=True)
    for name in ("old.jpg", "main.jpg"):
        (uploads / name).write_bytes(b"x")
    db_path = tmp_path / "m.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE patient_photos (id INTEGER PRIMARY KEY, patient_id INT, url TEXT, "
                     "is_primary INT, uploaded_at REAL)")
        conn.executemany("INSERT INTO patient_photos (patient_id, url, is_primary, uploaded_at) VALUES (1, ?, ?, 0)",
                         [("/static/uploads/patients/old.jpg", 0), ("/static/uploads/patients/main.jpg", 1),
                          ("/static/uploads/patients/deleted.jpg", 0)])
    monkeypatch.setattr(plan_mod, "ROOT", str(tmp_path))
    files = plan_mod.dashboard_photo_files(str(db_path))
    assert [f.replace("\\", "/").rsplit("/", 1)[-1] for f in files] == ["main.jpg", "old.jpg"]
    assert plan_mod.dashboard_photo_files(str(tmp_path / "none.db")) == []


def test_final_approach_turns_to_a_face_just_seen_without_looking_round():
    from backend.navigator.approach import ApproachMixin

    class Car:
        def __init__(self):
            self.turns = []

        def pose(self):
            return (1.0, 1.0, 0.0)

        def forward(self, d, speed):
            return {"result": "done"}

    class Ex:
        def face(self, heading):
            pass

        def drain_sonar(self):
            pass

    class Stub(ApproachMixin):
        def __init__(self):
            self.car, self.ex, self.lines, self.looked_round = Car(), Ex(), [], 0

        def log(self, line):
            self.lines.append(line)

        def aim_at_person(self, tx, ty):
            self.looked_round += 1
            return True

    s = Stub()
    fresh = {"xy": (2.0, 1.0), "similarity": 0.6, "car": (1.05, 1.0, 0.0)}
    assert s.approach(fresh, final_only=True)
    assert s.looked_round == 0
    old = {"xy": (2.0, 1.0), "similarity": 0.6, "car": (3.0, 3.0, 0.0)}   # seen from elsewhere
    assert s.approach(old, final_only=True)
    assert s.looked_round == 1
