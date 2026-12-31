import json, os, subprocess, sys, time, threading, uuid, pytest
BUILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build")
import paho.mqtt.client as mqtt
PORT = 18830 + int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])
@pytest.fixture(scope="session", autouse=True)
def broker(tmp_path_factory):
    c = tmp_path_factory.mktemp("m") / "m.conf"; c.write_text(f"listener {PORT} 127.0.0.1\nallow_anonymous true\n")
    p = subprocess.Popen(["mosquitto", "-c", str(c)], stderr=subprocess.DEVNULL); time.sleep(.6); yield; p.terminate()
class Board:
    def __init__(self, flash, bin="dispenser"):
        self.bin = bin; self.flash = flash; self.msgs = []; self.start()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.c.on_message = lambda c, u, m: None if m.topic.endswith("command") else self.msgs.append((m.topic, json.loads(m.payload), m.retain))
        self.c.connect("127.0.0.1", PORT); self.c.subscribe("mediagent/dispenser/#", 1); self.c.loop_start()
        self.online()
    def start(self):
        self.log = open(str(self.flash) + ".log", "a")
        self.p = subprocess.Popen([f"{BUILD}/{self.bin}.bin"], stdin=subprocess.PIPE, stdout=self.log, text=True, bufsize=1,
            env={"FLASH_FILE": str(self.flash), "BROKER_PORT": str(PORT)})
    def out(self): return open(str(self.flash) + ".log").read()
    def pills(self): return sum(int(l.split()[1]) for l in self.out().splitlines() if l.startswith("[world]") and "fall" in l)
    def do(self, *cmds):
        for x in cmds: self.p.stdin.write(x + "\n")
        time.sleep(.05)
    def wait(self, f, t=12):
        e = time.time() + t
        while time.time() < e:
            r = f()
            if r: return r
            time.sleep(.02)
        raise AssertionError("timeout\n" + self.out())
    def online(self):
        n = len(self.msgs); self.wait(lambda: any(t.endswith("state") and m["online"] for t, m, r in self.msgs[n:] if not r))
    def state(self): return [m for t, m, r in self.msgs if t.endswith("/state")][-1]
    def send(self, **k):
        m = {"v": 1, "msg_id": uuid.uuid4().hex, "ts": time.time(), "source": "scheduling_agent", "dose_id": None, **k}
        self.c.publish("mediagent/dispenser/command", json.dumps(m), 1); return m
    def replies(self): return [m for t, m, r in self.msgs if t.endswith("status")]
    def load(self, dose, slot=1, attempt=1, **k):
        n = len(self.replies()); t = time.time(); self.send(action="load", dose_id=dose, slot=slot, attempt=attempt, medication="X", **k)
        self.wait(lambda: len(self.replies()) > n); r = self.replies()[n]; self.took = time.time() - t
        assert r["dose_id"] == dose and r["attempt"] == attempt and r["v"] == 1 and r["source"] == "dispenser"
        return "loaded" if r["loaded"] else r["error"]
    def press(self, s=.15): self.do("button 1"); time.sleep(s); self.do("button 0"); time.sleep(.1)
@pytest.fixture
def b(tmp_path):
    x = Board(tmp_path / "flash"); x.send(action="refill", slot=1, count=10); x.send(action="refill", slot="2", count=10)
    x.wait(lambda: x.state()["slots"] == {"1": 10, "2": 10}); yield x
    x.p.kill(); x.c.loop_stop()

def test_drop(b):
    assert b.load(1) == "loaded"; assert b.took < 5; assert b.pills() == 1
    b.wait(lambda: b.state()["slots"] == {"1": 9, "2": 10} and b.state()["state"] == "IDLE")
    assert b.load(2, slot="2") == "loaded"; assert b.pills() == 2
def test_duplicate_and_repeat(b):
    m = b.send(action="load", dose_id=5, slot=1, attempt=1); b.c.publish("mediagent/dispenser/command", json.dumps(m), 1)
    b.wait(lambda: b.replies()); time.sleep(1); assert len(b.replies()) == 1
    assert b.load(5, attempt=2) == "loaded"; assert b.pills() == 1
def test_retry_while_busy(b):
    b.send(action="load", dose_id=5, slot=1, attempt=1); time.sleep(.4); assert b.load(5, attempt=2) == "loaded"
    assert len(b.replies()) == 1 and b.pills() == 1
def test_other_dose_while_busy(b):
    b.send(action="load", dose_id=5, slot=1, attempt=1); time.sleep(.4); assert b.load(6) == "busy"
def test_no_robot(b):
    b.do("car 0"); assert b.load(1) == "no_robot"; assert b.pills() == 0; assert b.state()["robot_present"] is False
    b.do("car 1"); assert b.load(1, attempt=2) == "loaded"
def test_empty(b):
    b.send(action="refill", slot=1, count=0); assert b.load(1) == "slot_empty"; assert b.pills() == 0
def test_bad_slot(b): assert b.load(1, slot=3) == "bad_slot"
def test_jam_then_ok_worst_time(b):
    b.do("jam 1"); assert b.load(1) == "jam"; print("jam took", b.took); assert b.took < 8
    b.wait(lambda: b.state()["state"] == "ERROR"); assert b.load(1, attempt=2) == "loaded"; assert b.pills() == 1
def test_late_pill_not_doubled(b):
    b.do("late 6500", "jam 1"); assert b.load(1) == "jam"; time.sleep(2.5); assert b.pills() == 1; assert b.state()["slots"]["1"] == 9
    assert b.load(1, attempt=2) == "loaded"; assert b.pills() == 1
    assert b.load(2) == "loaded"
def test_double_never_retried(b):
    b.do("double 1"); assert b.load(1) == "double_drop"; assert b.load(1, attempt=2) == "double_drop"; assert b.pills() == 2
    assert b.load(2) == "check_cup"; b.press(); assert b.load(2, attempt=2) == "loaded"
    assert b.state()["slots"]["1"] in (7, 8)
def test_sensor_faults(b):
    b.do("deadbeam 1"); b.wait(lambda: b.state().get("last_error") == "stray_pill"); b.press(); assert b.load(1) == "sensor_fault"; b.do("deadbeam 0", "sun 1"); assert b.load(1, attempt=2) == "sensor_fault"
    assert b.pills() == 0; b.do("sun 0"); assert b.load(1, attempt=3) == "loaded"
def test_stray_locks(b):
    b.do("stray 1"); b.wait(lambda: b.state().get("last_error") == "stray_pill"); assert b.load(1) == "check_cup"
    b.press(); assert b.load(1, attempt=2) == "loaded"
def test_car_leaves(b):
    b.send(action="load", dose_id=1, slot=1, attempt=1); time.sleep(.9); b.do("car 0"); b.wait(lambda: b.replies())
    assert b.replies()[0]["error"] == "car_left"; b.do("car 1"); assert b.load(1, attempt=2) == "car_left"; assert b.pills() == 1
def test_power_cut(b):
    b.do("crash 1"); b.send(action="load", dose_id=9, slot=1, attempt=1); assert b.p.wait(5) == 9
    b.wait(lambda: b.state()["state"] == "OFFLINE"); b.start(); b.online()
    assert b.state()["slots"] == {"1": 10, "2": 10}
    assert b.load(9, attempt=2) == "interrupted"; assert b.load(10) == "check_cup"; assert b.pills() == 0
    b.press(); assert b.load(10, attempt=2) == "loaded"
def test_wifi_lost_during_drop(b):
    b.send(action="load", dose_id=1, slot=1, attempt=1); time.sleep(.5); b.do("wifi 0"); time.sleep(5); assert not b.replies()
    b.do("wifi 1"); b.wait(lambda: b.replies()); assert b.replies()[0]["loaded"]; assert b.load(1, attempt=2) == "loaded"; assert b.pills() == 1
def test_refill_button(b):
    b.press(2.3); b.press(); b.press(2.3); b.wait(lambda: b.state()["slots"] == {"1": 10, "2": 15})
def test_serial(b):
    b.do("key 105"); b.wait(lambda: "Tube 1: 10 pills, tube 2: 10 | car parked | beams clear" in b.out())
def test_bad_input(b):
    for x in (b"{", b"[]", b'{"v":1}', b'{"v":1,"msg_id":"a","action":"load","slot":1}'): b.c.publish("mediagent/dispenser/command", x, 1)
    assert b.load(3) == "loaded"

@pytest.mark.parametrize("scenario,status,pills", [("ok", "taken", 1), ("jam", "taken", 1), ("double", "failed", 2), ("nocar", "failed", 0)])
def test_real_backend(b, tmp_path, scenario, status, pills):
    from backend import db, protocol as p
    from backend.config import Config
    from backend.core import Clock, MqttBus
    from backend.runtime import Runtime
    from backend.simulator import RobotSim, offline_message
    clock = Clock(1); con = db.init_db(tmp_path / "t.db"); bus = MqttBus("127.0.0.1", PORT)
    rb = MqttBus("127.0.0.1", PORT, will=(p.ROBOT_STATE, offline_message(p.ROBOT, clock)))
    robot = RobotSim(rb, clock, confirm_prob=1, travel_time=2, return_time=2, seed=1)
    rt = Runtime(con, Config(max_start_delay=15), clock, bus, devices=False)
    if scenario == "jam": b.do("jam 1")
    if scenario == "double": b.do("double 1")
    if scenario == "nocar": b.do("car 0")
    d = db.create_dose_now(con, "Aspirin", 1, clock.now()); end = time.time() + 45
    fails = []; bus.subscribe(p.FAILURE, lambda m: fails.append(m["reason"]))
    while time.time() < end and db.get_dose(con, d)["status"] not in ("taken", "failed", "missed"):
        rb.pump(); robot.tick(clock.now()); rt.step(clock.now()); time.sleep(.03)
    print(fails, [(m["attempt"], m.get("error")) for m in b.replies()])
    assert db.get_dose(con, d)["status"] == status; assert b.pills() == pills
    bus.close(); rb.close(); con.close()

def test_dead_beam_after_jam_is_not_a_pill(b):
    b.do("jam 1"); assert b.load(1) == "jam"; b.do("deadbeam 1"); time.sleep(.5); assert b.load(1, attempt=2) == "check_cup"
def test_bench_sketch(tmp_path):
    p = subprocess.Popen([f"{BUILD}/dispenser_test.bin"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env={"FLASH_FILE": "/dev/null"})
    p.stdin.write("".join(f"key {ord(c)}\n" for c in "u+dsrvtp")); p.stdin.flush(); time.sleep(45); p.kill(); o = p.stdout.read(); print(o[-900:])
    assert "NOTCH_UP_US[2]   = {2520, 500}" in o and "distance 10.0 cm | car PARKED | switch OFF" in o and "Drop 10 done" in o and o.count("pill(s) fall") == 12  # d, p and ten from t
