"""USE_BEAMS = false: turn once, report loaded, count nothing."""
import time, pytest
from test_fw import Board, broker, PORT
@pytest.fixture
def b(tmp_path):
    x = Board(tmp_path / "flash", "manual"); x.do("deadbeam 1"); yield x
    x.p.kill(); x.c.loop_stop()
def test_drop_without_refill(b):
    assert b.load(1) == "loaded"; assert b.pills() == 1; assert b.took < 4; assert "slots" not in b.state()
    assert b.load(2, slot="2") == "loaded"; assert b.pills() == 2
def test_same_dose_never_twice(b):
    assert b.load(1) == "loaded"; assert b.load(1, attempt=2) == "loaded"; assert b.pills() == 1
def test_long_press_is_harmless(b):
    b.press(2.3); assert b.load(1) == "loaded"
def test_no_robot(b):
    b.do("car 0"); assert b.load(1) == "no_robot"; assert b.pills() == 0
def test_car_leaves(b):
    b.send(action="load", dose_id=1, slot=1, attempt=1); time.sleep(.6); b.do("car 0"); b.wait(lambda: b.replies())
    assert b.replies()[0]["error"] == "car_left"; assert b.load(2) == "check_cup"
    b.do("car 1"); assert b.load(2, attempt=2) == "check_cup"; b.press(); assert b.load(2, attempt=3) == "loaded"
def test_power_cut(b):
    b.do("crash 1"); b.send(action="load", dose_id=9, slot=1, attempt=1); assert b.p.wait(5) == 9
    b.wait(lambda: b.state()["state"] == "OFFLINE"); b.start(); b.online()
    assert b.load(9, attempt=2) == "interrupted"; assert b.load(10) == "check_cup"; b.press(); assert b.load(10, attempt=2) == "loaded"
def test_real_backend(b, tmp_path):
    from backend import db, protocol as p
    from backend.config import Config
    from backend.core import Clock, MqttBus
    from backend.runtime import Runtime
    from backend.simulator import RobotSim, offline_message
    clock = Clock(1); con = db.init_db(tmp_path / "t.db"); bus = MqttBus("127.0.0.1", PORT)
    rb = MqttBus("127.0.0.1", PORT, will=(p.ROBOT_STATE, offline_message(p.ROBOT, clock)))
    robot = RobotSim(rb, clock, confirm_prob=1, travel_time=2, return_time=2, seed=1)
    rt = Runtime(con, Config(max_start_delay=15), clock, bus, devices=False)
    d = db.create_dose_now(con, "Aspirin", 1, clock.now()); end = time.time() + 40
    while time.time() < end and db.get_dose(con, d)["status"] not in ("taken", "failed", "missed"):
        rb.pump(); robot.tick(clock.now()); rt.step(clock.now()); time.sleep(.03)
    assert db.get_dose(con, d)["status"] == "taken"; assert b.pills() == 1
    bus.close(); rb.close(); con.close()
