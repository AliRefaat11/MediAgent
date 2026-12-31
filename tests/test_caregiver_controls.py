"""The caregiver page's controls: stop and release, mapping, the home map, pill counts, the camera."""
import http.server
import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from backend import db
from backend.config import Config
from backend.core import Clock, LocalBus
from backend.navigator import Navigator, SkeletonPlan
from backend.navigator.contract import NAV_MAPPED, ROBOT_MOTION
from backend.navigator.home_map import HomeMap, MapChanged, NoMap
from backend.protocol import DISPENSER_COMMAND, ROBOT_COMMAND, SLOT_EMPTY
from backend.runtime import Runtime
from dashboard.app import create_app

FLAT = Path(__file__).parent / "data" / "flat" / "delivery_map.npy"
WAIT = 5


class FakeClock(Clock):
    t = 1_800_000_000.0

    def now(self):
        return self.t


class MappingPlan(SkeletonPlan):
    def __init__(self):
        super().__init__()
        self.finish = threading.Event()

    def map_home(self, session):
        while not self.finish.wait(0.01):
            pass
        return {"event": NAV_MAPPED, "docked": True}


class ControlsTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.plan = MappingPlan()
        self.addCleanup(self.plan.finish.set)
        self.clock = FakeClock()
        self.connection = db.init_db(self.dir / "t.db")
        self.addCleanup(self.connection.close)      # Windows cannot delete an open file
        self.sent = []
        self.runtime = Runtime(self.connection, Config(), self.clock, LocalBus(), seed=1,
                               navigator=lambda ctx: Navigator(ctx, plan=self.plan))
        for topic in (ROBOT_COMMAND, DISPENSER_COMMAND, ROBOT_MOTION):
            self.runtime.bus.subscribe(topic, lambda m, topic=topic: self.sent.append((topic, m)))
        self.steps(5)
        app = create_app(self.runtime.get_snapshot, self.runtime.control_queue, self.dir / "t.db",
                         maps_dir=self.dir / "maps")
        self.app = app
        self.client = app.test_client()
        self.client.get("/caregiver")

    def steps(self, n):
        for _ in range(n):
            self.clock.t += 0.5
            self.runtime.step(self.clock.t)

    def ask(self, method, path, **kw):
        """Send a request while the runtime loop runs."""
        reply = []
        thread = threading.Thread(target=lambda: reply.append(getattr(self.client, method)(path, **kw)))
        thread.start()
        end = time.time() + WAIT
        while thread.is_alive() and time.time() < end:
            self.steps(1)
            time.sleep(0.005)
        thread.join(WAIT)
        return reply[0]

    def commands(self, topic):
        return [m.get("action") or m.get("cmd") for t, m in self.sent if t == topic]

    def test_stop_holds_the_car_until_it_is_released(self):
        self.assertEqual(self.ask("post", "/robot/stop").status_code, 200)
        self.steps(1)
        self.assertIn("stop", self.commands(ROBOT_COMMAND))
        self.assertIn("stop", self.commands(ROBOT_MOTION))
        self.assertTrue(self.runtime.get_snapshot()["robot_held"])
        self.assertEqual(self.runtime.scheduler._robot_status(self.clock.t), "stopped")
        self.assertEqual(self.ask("post", "/mapping/start").status_code, 409)
        self.assertEqual(self.ask("post", "/robot/release").status_code, 200)
        self.steps(1)
        self.assertIn("release", self.commands(ROBOT_COMMAND))
        self.assertEqual(self.runtime.scheduler._robot_status(self.clock.t), "ready")

    def test_mapping_starts_and_reports_the_end(self):
        self.assertEqual(self.ask("post", "/mapping/start").status_code, 202)
        self.steps(20)
        self.assertEqual(self.runtime.get_snapshot()["mapping"]["state"], "running")
        self.assertEqual(self.runtime.scheduler._robot_status(self.clock.t), "busy")
        self.assertEqual(self.ask("post", "/mapping/start").status_code, 409)
        self.plan.finish.set()
        self.runtime.navigator.join(WAIT)
        self.steps(2)
        mapping = self.runtime.get_snapshot()["mapping"]
        self.assertEqual((mapping["state"], mapping["docked"], mapping["blocker"]), ("done", True, None))

    def test_stop_ends_mapping(self):
        self.ask("post", "/mapping/start")
        self.ask("post", "/robot/stop")
        self.plan.finish.set()
        self.steps(20)
        self.assertEqual(self.runtime.get_snapshot()["mapping"]["state"], "stopped")

    def test_mapping_says_why_it_cannot_start(self):
        self.runtime.navigator.plan = SkeletonPlan()
        reply = self.ask("post", "/mapping/start")
        self.assertEqual(reply.status_code, 409)
        self.assertIn("--webots", reply.get_json()["errors"]["mapping"])

    def test_pill_count_is_saved_and_goes_down_with_each_dose(self):
        for bad in ("", "-1", "2.5", 100, None, True):
            self.assertEqual(self.ask("put", "/slots/1/count", json={"count": bad}).status_code, 400, bad)
        self.assertEqual(self.ask("put", "/slots/3/count", json={"count": 5}).status_code, 400)
        self.assertEqual(self.ask("put", "/slots/2/count", json={"count": "5"}).status_code, 200)
        self.steps(1)
        self.assertIn((2, 5), [(m.get("slot"), m.get("count")) for _, m in self.sent])
        dose = db.create_dose_now(self.connection, "A", 2, self.clock.t)
        self.steps(60)
        self.assertTrue(db.has_event(self.connection, dose, "dose_loaded"))
        counts = {s["slot"]: s["count"] for s in self.runtime.get_snapshot()["slots"]}
        self.assertEqual(counts, {1: None, 2: 4})

    def test_a_count_of_zero_stops_the_dose_when_the_dispenser_cannot_count(self):
        db.set_pill_count(self.connection, 1, 0, self.clock.t)
        self.runtime.scheduler.dispenser.update({"state": "IDLE"}, self.clock.t)
        self.assertEqual(self.runtime.scheduler._blocker(self.clock.t, {"slot": 1}), SLOT_EMPTY)
        self.assertIsNone(self.runtime.scheduler._blocker(self.clock.t, {"slot": 2}))

    def test_rooms_can_be_named(self):
        self.assertFalse(self.client.get("/map").get_json()["exists"])
        self.assertEqual(self.client.get("/map/picture").status_code, 404)
        (self.dir / "maps").mkdir()
        shutil.copy(FLAT, self.dir / "maps" / "delivery_map.npy")
        info = self.client.get("/map").get_json()
        self.assertTrue(info["exists"])
        self.assertGreater(len(info["rooms"]), 1)
        self.assertEqual(self.client.get("/map/picture").data[:4], b"\x89PNG")
        first, second = info["rooms"][:2]
        saved = self.client.put("/map/rooms", json={
            "stamp": info["stamp"], "rooms": [{"id": first["id"], "name": "  Grandma's   room "}]})
        self.assertEqual(saved.status_code, 200)
        rooms = {r["id"]: r for r in self.client.get("/map").get_json()["rooms"]}
        self.assertEqual((rooms[first["id"]]["name"], rooms[first["id"]]["confirmed"]), ("Grandma's room", True))
        self.assertFalse(rooms[second["id"]]["confirmed"])
        for bad in ({}, {"rooms": [{"id": 1}]}, {"rooms": [{"id": 1, "name": 5}]}):
            self.assertEqual(self.client.put("/map/rooms", json=bad).status_code, 400)
        old = self.client.put("/map/rooms", json={"stamp": "old", "rooms": []})
        self.assertEqual(old.status_code, 409)

    def test_names_carry_over_to_a_new_map_as_a_guess(self):
        maps = self.dir / "maps"
        maps.mkdir()
        shutil.copy(FLAT, maps / "delivery_map.npy")
        home = HomeMap(maps)
        info = home.info()
        home.rename(info["stamp"], {info["rooms"][0]["id"]: "Bedroom"})
        shutil.copy(FLAT, maps / "explored_plan.npy")
        os.utime(maps / "explored_plan.npy", (time.time() + 60,) * 2)
        room = home.info()["rooms"][0]
        self.assertEqual((room["name"], room["confirmed"]), ("Bedroom", False))
        with self.assertRaises(MapChanged):
            home.rename(info["stamp"], {})
        with self.assertRaises(NoMap):
            HomeMap(self.dir / "nothing").info()

    def test_the_map_can_be_corrected(self):
        (self.dir / "maps").mkdir()
        shutil.copy(FLAT, self.dir / "maps" / "delivery_map.npy")
        info = self.client.get("/map").get_json()

        def edit(code=200, **change):
            reply = self.client.post("/map/edits", json={"stamp": info["stamp"], **change})
            self.assertEqual(reply.status_code, code, reply.get_json())
            return reply.get_json()

        big = max(info["rooms"], key=lambda r: r["area_m2"])
        self.client.put("/map/rooms", json={"stamp": info["stamp"], "rooms": [{"id": big["id"], "name": "Kitchen"}]})
        # a level line through the big room, drawn a little crooked and short of the walls
        y = big["top_pct"] + 5
        halves = edit(action="split", points=[[47, y], [75, y + 1]])
        self.assertEqual(len(halves["rooms"]), len(info["rooms"]) + 1)
        parts = [r for r in halves["rooms"] if r["id"] == big["id"] or r["id"] not in [o["id"] for o in info["rooms"]]]
        self.assertAlmostEqual(sum(r["area_m2"] for r in parts), big["area_m2"], delta=0.2)
        self.assertEqual(sorted(r["name"] for r in parts), ["", "Kitchen"])
        self.assertNotEqual(halves["version"], info["version"])
        old = self.client.get("/map/picture").data
        self.assertTrue(edit(action="straight", on=True)["straight"])
        self.assertNotEqual(self.client.get("/map/picture").data, old)

        spots = [[r["left_pct"], r["top_pct"]] for r in parts]
        joined = edit(action="join", points=spots)
        self.assertEqual((len(joined["rooms"]), joined["edits"]), (len(info["rooms"]), 2))
        self.assertIn("Kitchen", [r["name"] for r in joined["rooms"]])
        self.assertEqual(len(edit(action="undo")["rooms"]), len(halves["rooms"]))
        back = edit(action="reset")
        self.assertEqual([r["area_m2"] for r in back["rooms"]], [r["area_m2"] for r in info["rooms"]])

        for bad in ({"action": "split", "points": [[47, y], [48, y]]}, {"action": "split", "points": [[0, 0], [9, 0]]},
                    {"action": "split", "points": [[1, 2]]}, {"action": "join", "points": [spots[0], spots[0]]},
                    {"action": "join", "points": [["x", 1], [2, 3]]}, {"action": "paint"}, {}):
            edit(400, **bad)
        self.assertEqual(self.client.post("/map/edits", json={"stamp": "old", "action": "undo"}).status_code, 409)

    def test_only_the_caregiver_sees_the_home(self):
        patient = self.app.test_client()
        patient.get("/patient")
        for method, path in (("get", "/map"), ("get", "/map/picture"), ("get", "/camera/picture"),
                             ("put", "/map/rooms"), ("post", "/map/edits"), ("post", "/robot/release"), ("post", "/mapping/start"),
                             ("put", "/slots/1/count")):
            self.assertEqual(getattr(patient, method)(path).status_code, 403, path)

    def test_camera_picture(self):
        class Camera(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/capture" else 404)
                self.end_headers()
                self.wfile.write(b"\xff\xd8jpeg")

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Camera)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with unittest.mock.patch.dict(os.environ, MEDIAGENT_CAMERA_URL=f"http://127.0.0.1:{server.server_port}/"):
            reply = self.client.get("/camera/picture")
            self.assertEqual((reply.status_code, reply.mimetype, reply.data[:2]), (200, "image/jpeg", b"\xff\xd8"))
            server.shutdown()
            server.server_close()
            self.assertEqual(self.client.get("/camera/picture").status_code, 502)

    def test_newest_mapping_picture(self):
        with tempfile.TemporaryDirectory() as folder:
            home = HomeMap(folder)
            self.assertIsNone(home.newest_frame())
            os.mkdir(os.path.join(folder, "frames"))
            for age, name in ((60, "000"), (30, "001"), (0, "002")):     # 002 is still being written
                path = os.path.join(folder, "frames", f"{name}.jpg")
                with open(path, "wb") as f:
                    f.write(name.encode())
                os.utime(path, (time.time() - age,) * 2)
            self.assertEqual(home.newest_frame(), b"001")
            self.assertIsNone(home.newest_frame(since=time.time() - 10))   # all from an earlier run


if __name__ == "__main__":
    unittest.main()
