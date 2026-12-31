"""Runs the real car.ino on a simulated board, with Mosquitto."""
import json, math, os, subprocess, sys, threading, time, uuid, pytest
W = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:]); PORT = 18930 + W
os.environ["MEDIAGENT_MQTT_PORT"] = str(PORT)
BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build", "car.bin")
import paho.mqtt.client as mqtt
from car_link import CarLink

@pytest.fixture(scope="session", autouse=True)
def broker(tmp_path_factory):
    c = tmp_path_factory.mktemp("m") / "m.conf"; c.write_text(f"listener {PORT} 127.0.0.1\nallow_anonymous true\n")
    p = subprocess.Popen(["mosquitto", "-c", str(c)], stderr=subprocess.DEVNULL); time.sleep(.6); yield; p.terminate()

class Car:
    def __init__(self, log, setup=(), **env):
        self.log = str(log); self.f = open(self.log, "w"); self.ev = []; self.states = []
        self.p = subprocess.Popen([BIN], stdin=subprocess.PIPE, stdout=self.f, text=True, bufsize=1, env={"BROKER_PORT": str(PORT), **env})
        self.do(*setup)
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2); self.c.on_message = self.got
        self.c.connect("127.0.0.1", PORT); self.c.subscribe("mediagent/robot/#", 1); self.c.loop_start()
        self.wait(lambda: self.states and self.states[-1]["state"] != "OFFLINE" and "[ready]" in self.out())
        self.link = CarLink(); assert self.link.wait_ready(); time.sleep(.6)
    def got(self, c, u, m):
        if m.retain: return
        d = json.loads(m.payload)
        if m.topic.endswith("event"): self.ev.append(d)
        if m.topic.endswith("state"): self.states.append(d)
    def out(self): return open(self.log).read()
    def do(self, *l):
        for x in l: self.p.stdin.write(x + "\n")
    def wait(self, f, t=12):
        e = time.time() + t
        while time.time() < e:
            r = f()
            if r: return r
            time.sleep(.03)
        raise AssertionError("timeout: " + "\n".join(l for l in self.out().splitlines() if "[pose]" not in l)[-1500:])
    def truth(self): time.sleep(.12); return [float(v) for v in [l for l in self.out().splitlines() if l.startswith("[pose]") and len(l.split()) == 4][-1].split()[1:]]
    def cmd(self, action, dose=None, **k): self.c.publish("mediagent/robot/command", json.dumps({"v": 1, "msg_id": uuid.uuid4().hex, "ts": time.time(), "source": "t", "dose_id": dose, "action": action, **k}), 1)
    def names(self): return [e["event"] for e in self.ev]
    def raw(self, **k): self.c.publish("mediagent/robot/motion", json.dumps(k), 1)
    def close(self): self.p.kill(); self.c.loop_stop(); self.link.close()

@pytest.fixture
def make(tmp_path):
    cars = []
    def f(*setup, **env): cars.append(Car(tmp_path / "log", setup, **env)); return cars[-1]
    yield f
    for c in cars: c.close()

def moved(c, a): b = c.truth(); return math.hypot(b[0] - a[0], b[1] - a[1]), math.degrees(b[2] - a[2])

@pytest.mark.parametrize("gain,ups", [("1 1", 0), ("1 0.8", 0), ("0.75 0.9", 0), ("1 0.85", 1)])
def test_forward_straight(make, gain, ups):
    c = make("gain " + gain, "late 0.15", **({"UPSIDE": "1"} if ups else {}))
    for d, v in ((.5, .2), (1.0, .28), (-.4, .15)):
        a = c.truth(); r = c.link.forward(d, v); s, t = moved(c, a); print(d, r["result"], round(s, 3), round(t, 1))
        assert r["result"] == "done" and abs(s - abs(d)) < .05 and abs(t) < 4
    o, t = c.link.pose(), c.truth(); assert math.hypot(o[0] - t[0], o[1] - t[1]) < .08
def test_speed(make):
    c = make("gain 0.8 0.75"); c.link.c.publish("mediagent/robot/motion", json.dumps({"id": "s", "cmd": "forward", "distance_m": 1.2, "speed": .2}), 1)
    time.sleep(2.5); a = c.truth(); t = time.time(); time.sleep(2); s, _ = moved(c, a); v = s / (time.time() - t); print("speed", v); assert abs(v - .2) < .03
def test_turns(make):
    c = make("gain 1 0.85")
    for d in (90, -90, 45, -30, 180, 10):
        a = c.truth(); r = c.link.turn(d); s, t = moved(c, a); print(d, round(t, 1), round(s, 3)); assert r["result"] == "done" and abs(t - d) < 4 and s < .06
def test_obstacle(make):
    c = make("ob 1.0 0 0.1"); r = c.link.forward(2, .28); print(r); assert r["result"] == "obstacle" and "CRASH" not in c.out(); assert .08 < .9 - .1 - c.truth()[0] < .21
    assert "obstacle" in c.names(); assert c.link.forward(.3)["result"] == "obstacle"
    assert c.link.forward(-.3)["result"] == "done"; c.wait(lambda: "path_clear" in c.names())
    assert c.link.motion(cmd="velocity", v=.2, w=0, duration_s=5)["result"] == "obstacle"
def test_sonar_noise(make):                     # seen on 30 Dec: 0.7 cm and 1.4 cm with nothing there
    c = make("sonarnoise 1", "ob 2.0 0 0.1"); r = c.link.forward(.6); print(r); assert r["result"] == "done"
    r = c.link.forward(2, .28); print(r); assert r["result"] == "obstacle" and "CRASH" not in c.out()
@pytest.mark.parametrize("side", "LR")
def test_wheel_sensor_misses(make, side):       # seen on 29 Dec: L9 R75
    c = make(f"miss{side} 88"); a = c.truth(); r = c.link.forward(1.2, .25); s, t = moved(c, a); print(s, t); assert abs(s - 1.2) < .2 and abs(t) < 5
    assert ("left" if side == "L" else "right") + "_wheel_sensor" in [x["fault"] for x in c.states]
def test_stuck(make):
    c = make(); c.do("hold 1"); t = time.time(); assert c.link.forward(1)["result"] == "stuck"; assert time.time() - t < 3
def test_tilt(make):
    c = make(); c.raw(id="a", cmd="forward", distance_m=2); time.sleep(1); c.do("tilt 14"); c.wait(lambda: any(e.get("result") == "tilted" for e in c.ev), 3)
def test_sensor_faults(make):
    c = make(); c.do("sonarwire 0"); c.wait(lambda: c.states[-1]["fault"] == "sonar"); assert c.link.forward(.5)["result"] == "sensor_fault"; assert c.link.turn(20)["result"] == "done"
    c.do("sonarwire 1", "mpu 0"); c.wait(lambda: c.states[-1]["fault"] == "gyro"); assert c.link.forward(.5)["result"] == "sensor_fault"
def test_connection_lost(make):
    c = make(); c.raw(id="a", cmd="forward", distance_m=3); time.sleep(1.2); c.do("wifi 0"); time.sleep(1); a = c.truth(); time.sleep(1); assert moved(c, a)[0] < .005 and a[0] < 1; assert "connection_lost" in c.out()
    c.do("wifi 1"); n = len(c.states); c.wait(lambda: len(c.states) > n + 1); assert c.link.forward(.2)["result"] == "done"
def test_hang(make):
    c = make(); c.raw(id="a", cmd="forward", distance_m=3); time.sleep(1.5); c.do("hang 900"); c.wait(lambda: any(e.get("result") == "program_hung" for e in c.ev), 4); a = c.truth(); time.sleep(.5); assert moved(c, a)[0] < .005
def test_duplicate_and_replace_and_stop(make):
    c = make(); c.raw(id="x", cmd="forward", distance_m=.3); c.raw(id="x", cmd="forward", distance_m=.3); c.wait(lambda: any(e.get("id") == "x" for e in c.ev)); time.sleep(1.5); assert abs(c.truth()[0] - .3) < .05
    c.raw(id="y", cmd="forward", distance_m=2); time.sleep(.6); c.raw(id="z", cmd="turn", angle_deg=30); c.wait(lambda: [e["result"] for e in c.ev if e.get("id") in "yz"] == ["replaced", "done"])
    c.raw(id="q", cmd="forward", distance_m=2); time.sleep(.6); c.raw(id="s", cmd="stop"); c.wait(lambda: any(e.get("id") == "q" and e["result"] == "stopped" for e in c.ev), 2)
    assert c.link.motion(cmd="dance")["result"] == "bad_command"
def test_delivery_states(make):
    c = make(); s = lambda: c.states[-1]["state"]
    c.cmd("deliver", 7); c.wait(lambda: s() == "DELIVERING" and c.states[-1]["dose_id"] == 7); c.link.motion(cmd="report", event="arrived"); c.wait(lambda: s() == "WAITING_CONFIRM")
    c.cmd("alert", 7, on=True, text="Take Panadol"); c.wait(lambda: "Take Panadol" in c.out())
    c.do("cup 0"); time.sleep(1); assert "confirmed" not in c.names(); e = c.wait(lambda: [e for e in c.ev if e["event"] == "confirmed"])[0]; assert e["dose_id"] == 7 and e["v"] == 1 and e["source"] == "robot"
    c.cmd("return", 7); c.wait(lambda: s() == "RETURNING"); c.link.motion(cmd="report", event="docked"); c.wait(lambda: s() == "IDLE" and c.states[-1]["dose_id"] is None)
def test_estop(make):
    c = make(); c.raw(id="a", cmd="forward", distance_m=3); time.sleep(.8); c.cmd("stop"); c.wait(lambda: c.states[-1]["state"] == "EMERGENCY_STOP"); assert c.link.forward(.3)["result"] == "emergency_stop"
    c.cmd("release"); c.wait(lambda: c.states[-1]["state"] == "IDLE"); assert c.link.forward(.2)["result"] == "done"
def test_misc(make):
    c = make(); assert c.link.set_odom(1, 2, .5)["result"] == "done"; time.sleep(.3); o = c.link.pose(); assert abs(o[0] - 1) < .01 and abs(o[2] - .5) < .01
    assert c.link.tilt(35)["result"] == "done"; assert c.link.motion(cmd="goto", x=5, y=2)["result"] == "too_far"; assert abs(c.link.fresh_sonar_ahead(time.time()) - 4) < .01
    c.do("key 108"); c.wait(lambda: "turn #1: done" in c.out())
def test_band(make):
    c = make(); got = []; c.c.message_callback_add("mediagent/robot/band", lambda _c, _u, m: got.append(json.loads(m.payload)))
    time.sleep(1.2); assert not got and c.states[-1]["band_dbm"] is None                 # no band: silent
    c.do("band -55 1 6"); time.sleep(3.2); assert 5 <= len(got) <= 7, got                # every 0.5 s
    assert all(abs(g["raw_dbm"] + 55) <= 6 and g["rssi"] == g["raw_dbm"] + 45 - 59 for g in got), got
    c.wait(lambda: c.states[-1]["band_dbm"] is not None); r, pose = c.link.band.get(timeout=2); assert -76 < r < -62 and len(pose) == 3
    assert c.link.forward(.5)["result"] == "done"                                        # driving is not disturbed
    for other in ("band -55 2 6", "band -55 1 5", "band 0 1 6"):                         # other id, next-door channel, off
        c.do(other); time.sleep(.8); n = len(got); time.sleep(1.2); assert len(got) == n, other
    c.wait(lambda: c.states[-1]["band_dbm"] is None, 5)
def test_goto_free(make):
    c = make("gain 1 0.85")
    for x, y in ((1.2, 0), (1.2, 1.2), (0, 0)):
        r = c.link.motion(cmd="goto", x=x, y=y, timeout=30); t = c.truth(); print(r["result"], t); assert r["result"] == "done" and math.hypot(t[0] - x, t[1] - y) < .24
def test_real_backend(make, tmp_path):
    """A whole dose with the backend and its navigator: load, drive the fixed route, the patient
    takes the cup and confirms, back to the dock."""
    from backend import db, protocol as p
    from backend.config import Config
    from backend.core import Clock, MqttBus
    from backend.navigator import Navigator, SkeletonPlan
    from backend.runtime import Runtime
    from backend.simulator import DispenserSim, offline_message
    c = make()
    clock, con = Clock(1), db.init_db(tmp_path / "t.db")
    bus = MqttBus("127.0.0.1", PORT)
    b2 = MqttBus("127.0.0.1", PORT, will=(p.DISPENSER_STATE, offline_message(p.DISPENSER, clock)))
    dispenser = DispenserSim(b2, clock, 0, seed=1)
    plan = SkeletonPlan((("forward", 0.4), ("turn", 90.0), ("forward", 0.3)))
    rt = Runtime(con, Config(max_start_delay=15), clock, bus, devices=False,
                 navigator=lambda ctx: Navigator(ctx, plan=plan))
    arrived = []
    bus.subscribe(p.ARRIVED, arrived.append)
    dose = db.create_dose_now(con, "Aspirin", 1, clock.now())
    state = lambda: c.states[-1]["state"]
    seen, lifted, end = [], None, time.time() + 60
    while time.time() < end and not ("RETURNING" in seen and state() == "IDLE"):
        b2.pump(); dispenser.tick(clock.now()); rt.step(clock.now()); time.sleep(.03)
        if state() not in seen[-1:]: seen.append(state())
        if "Take Aspirin" in c.out() and lifted is None: c.do("cup 0")
        if lifted is None and "confirmed" in c.names(): lifted = time.time()
        if lifted and seen[-1] == "WAITING_CONFIRM" and time.time() - lifted > 1:
            assert db.get_dose(con, dose)["status"] == "active"     # lifting the cup is not enough
            rt.control_queue.put("confirm")                         # the slide on the patient page
            lifted = float("inf")
    x, y, _ = c.truth()
    print(seen, x, y)
    assert seen[-4:] == ["DELIVERING", "WAITING_CONFIRM", "RETURNING", "IDLE"] and lifted
    assert db.get_dose(con, dose)["status"] == "taken" and len(arrived) == 1
    assert math.hypot(x, y) < .1
    bus.close(); b2.close(); con.close()
def test_caregiver_stop_and_release(make, tmp_path):
    """Stop on the caregiver page halts the driving car; it stays stopped until Release."""
    from backend import db
    from backend.config import Config
    from backend.core import Clock, MqttBus
    from backend.navigator import Navigator, SkeletonPlan
    from backend.runtime import Runtime
    c = make()
    clock, con, bus = Clock(1), db.init_db(tmp_path / "t.db"), MqttBus("127.0.0.1", PORT)
    rt = Runtime(con, Config(), clock, bus, devices=False,
                 navigator=lambda ctx: Navigator(ctx, plan=SkeletonPlan((("forward", 2.0),))))
    state = lambda: c.states[-1]["state"]
    def run(until, limit=10):
        end = time.time() + limit
        while time.time() < end and not until(): rt.step(clock.now()); time.sleep(.03)
        assert until()
    run(lambda: rt.get_snapshot()["robot_state"] == "IDLE")
    rt.navigator.deliver(None)
    run(lambda: c.truth()[0] > .2)
    rt.control_queue.put({"type": "robot_stop"})
    run(lambda: state() == "EMERGENCY_STOP" and rt.get_snapshot()["robot_state"] == "EMERGENCY_STOP")
    x = c.truth()[0]; time.sleep(1); assert abs(c.truth()[0] - x) < .02 and x < 1.5
    rt.control_queue.put({"type": "robot_release"})
    run(lambda: state() == "IDLE" and not rt.get_snapshot()["robot_held"])
    bus.close(); con.close()

def test_maps_a_room(make, tmp_path):
    """The whole mapping run with the real car's program: the car stands in a 3 x 3 m room, looks
    around by turning itself, drives on, and does not reverse to a dock it never saw."""
    import http.server, io
    import numpy as np
    from PIL import Image
    from backend import db
    from backend.config import Config
    from backend.core import Clock, MqttBus
    from backend.navigator import Navigator, RealCarPlan, real_car
    from backend.runtime import Runtime
    from tests.fake_world import make_perceive
    c = make("box 1.5")

    class Room:                                                 # what the camera would see
        meta = {"furniture": []}
        def ray(self, x, y, a, maxr=6.0):
            dx, dy = math.cos(a), math.sin(a)
            return min([(math.copysign(1.5, d) - p) / d for p, d in ((x, dx), (y, dy)) if abs(d) > 1e-6] + [maxr])

    class Vision:
        def __init__(self): self.see = make_perceive(Room())
        def depth(self, img): return self.see(c.truth())[0]
        def objects(self, img, conf=.3): return []

    class Camera(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            b = io.BytesIO(); Image.fromarray(np.random.randint(0, 255, (240, 320, 3), np.uint8)).save(b, "JPEG")
            data = b.getvalue()
            if np.random.rand() < .1: data = data[:len(data) // 2]                # the real one sends broken ones too
            self.send_response(200); self.end_headers(); self.wfile.write(data)
        def log_message(self, *a): pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Camera)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    clock, con, bus = Clock(1), db.init_db(tmp_path / "t.db"), MqttBus("127.0.0.1", PORT)
    plan = RealCarPlan(maps_dir=str(tmp_path / "maps"), make_vision=Vision, map_stops=2,
                       make_car=lambda s: real_car.RealCar(s, f"http://127.0.0.1:{server.server_port}"))
    rt = Runtime(con, Config(), clock, bus, devices=False, navigator=lambda ctx: Navigator(ctx, plan=plan))
    mapping = lambda: rt.get_snapshot()["mapping"]
    def run(until, limit):
        end = time.time() + limit
        while time.time() < end and not until(): rt.step(clock.now()); time.sleep(.01)
        assert until(), mapping()
    run(lambda: rt.get_snapshot()["robot_state"] == "IDLE" and rt.navigator.robot.is_real_car and mapping()["blocker"] is None, 10)
    rt.control_queue.put({"type": "map_start"})
    run(lambda: mapping()["state"] == "running", 5)
    run(lambda: mapping()["state"] != "running", 200)
    assert (mapping()["state"], mapping()["docked"]) == ("done", False), mapping()
    grid = np.load(tmp_path / "maps" / "explored_grid.npy")
    rows, cols = np.nonzero(grid == 1); mid = grid.shape[0] / 2
    walls = np.maximum(abs((rows + .5 - mid) * .05), abs((cols + .5 - mid) * .05))
    free = (grid == 0).sum() * .05 ** 2
    print("free m2", free, "walls median", np.median(walls), "[world] CRASH" in c.out())
    assert free > 5 and 1.35 < np.median(walls) < 1.65 and "CRASH" not in c.out()
    server.shutdown(); bus.close(); con.close()
