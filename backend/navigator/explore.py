"""Stage 1: explore the flat once, build the map, name the rooms, save everything.

Ported from the Webots project (stage1/explore.py). The car is a ``navigator.car.Car``
(or anything with the same methods); the sonar scan-matching localiser stays out
because it was switched off in the simulation (it gave false jumps).

At every stop the car turns 360 degrees in 8 steps of 45 degrees and stops for each
picture. Each picture gives depth (map) and furniture (room names). Then it drives an A*
path to the nearest frontier (the edge of what it has seen) and repeats until there is
no frontier left. The sonar keeps protecting the car on its own the whole time.

Output in maps/: explored_map.png (white free, black occupied, grey unknown),
explored_rooms.png (coloured rooms, path, furniture votes), explored_map.json.
"""
import json
import math
import os
import time

import numpy as np
from PIL import Image, ImageDraw

from backend.navigator import contract, dock, heading, mapper, planner
from backend.navigator import rooms as roomseg

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

ROOM_HINTS = {"bed": "bedroom", "refrigerator": "kitchen", "oven": "kitchen", "dining table": "kitchen",
              "couch": "living_room", "potted plant": "living_room", "toilet": "bathroom", "sink": "bathroom"}
TILT_UP_DEG = 35          # second picture at every heading, looking up at furniture and faces
                          # (map pictures are taken pitched down, see mapper.CAMERA["pitch_deg"])
CAR_CODE = contract.EXPECTED_CAR_CODE   # the car code this needs (low camera on a tilt servo, set_odom)
MAX_LEG_M = 1.0           # drive at most this far before re-checking the plan
SPEED = 0.15
SONAR_KEEP_M = 0.25        # stop this far short of what the sonar sees ahead


def wrap(a):
    return math.atan2(math.sin(a), math.cos(a))


def shift_pose(pose, corr, pivot):
    """Move a pose by a correction (turn about pivot, then shift)."""
    x, y, th = pose
    dx, dy, dth = corr
    px, py = pivot
    c, s = math.cos(dth), math.sin(dth)
    return (c * (x - px) - s * (y - py) + px + dx, s * (x - px) + c * (y - py) + py + dy, th + dth)


class Explorer:
    def __init__(self, car, perceive, depth_kind="relative", log=print, out_dir=None, detect=None,
                 dock_world=None, blind_dock=True):
        self.car, self.perceive, self.depth_kind, self.log = car, perceive, depth_kind, log
        self.detect = detect      # objects only (for the tilted picture); None = no tilted pictures
        self.dock_world = dock_world   # simulation only: dock pose {"x", "y", "heading_deg"} for scoring
        self.blind_dock = blind_dock   # may reverse into the dock without having seen its markers
        self.level_cols = None    # column ranges of the last level picture
        self.grid = mapper.Grid()
        self.buffering = False      # during a 360 scan, hold readings until the position is checked
        self.buf_views, self.buf_sonar = [], []
        self.loc_log = []
        self.dock_fixes = []
        self.scan_marker_fix = None
        self.votes = []           # (room, x, y)
        self.path = []            # car poses
        self.visited = []         # grid cells where we scanned
        self.out_dir = out_dir or os.path.join(DATA, "maps")
        self.depth_checks = []
        self.frames_log = []
        self.sonar_log = []

    # ------------------------------------------------------------ sensing
    def drain_sonar(self):
        while not self.car.sonar.empty():
            a, m, pose = self.car.sonar.get()
            if self.buffering:
                self.buf_sonar.append((tuple(pose), a, m))
            else:
                self.grid.add_sonar(pose, a, m)
            self.sonar_log.append([round(a, 3), round(m, 3), [round(v, 3) for v in pose]])

    def look(self):
        """Take one level picture where we stand and add it to the map."""
        self.level_cols = None
        t_still = time.time()
        time.sleep(0.3)                                   # let the picture settle
        pose = self.car.pose()
        img = self.car.frame()
        sonar = self.car.fresh_sonar_ahead(t_still) if hasattr(self.car, "fresh_sonar_ahead") else self.car.sonar_ahead
        depth, objects = self.perceive(img)
        w, h = mapper.CAMERA["width"], mapper.CAMERA["height"]
        depth = mapper.resize_depth(depth, w, h)
        z, info = mapper.to_metres(depth, self.depth_kind, sonar)
        if z is None:
            self.log(f"   depth could not be scaled (floor fit a={info.get('a')}, b={info.get('b')}, "
                     f"floor pixels {info.get('floor_pixels')}, sonar {sonar}); picture skipped")
            self.record(img, depth, pose, sonar, objects, info)      # keep it so replay can study why
            return
        if "depth_ahead_m" in info:
            self.depth_checks.append((info["sonar_m"], info["depth_ahead_m"], info.get("sonar_scale", 1.0)))
        self.record(img, depth, pose, sonar, objects, info)
        self.level_cols = mapper.column_ranges(z)
        if self.buffering:
            self.check_markers(img, pose)
            self.buf_views.append((tuple(pose), self.level_cols, info.get("walls_trusted", True)))
        else:
            self.grid.add_frame(pose, self.level_cols, walls=info.get("walls_trusted", True))
        fx, fy, cx, cy = mapper.intrinsics()
        for o in objects:
            room = ROOM_HINTS.get(o["label"])
            if not room:
                continue
            x1, y1, x2, y2 = o["box"]
            u = (x1 + x2) / 2
            patch = z[int(y1 + 0.5 * (y2 - y1)):int(y2) + 1, int(x1):int(x2) + 1]
            patch = patch[np.isfinite(patch)]
            if patch.size == 0:
                continue
            dist = float(np.median(patch)) + 0.2          # to the middle of the object
            if dist > mapper.MAX_RANGE:
                continue
            bearing = pose[2] - math.atan2(u - cx, fx)
            camx = pose[0] + mapper.CAMERA["forward_m"] * math.cos(pose[2])
            camy = pose[1] + mapper.CAMERA["forward_m"] * math.sin(pose[2])
            self.votes.append((room, camx + dist * math.cos(bearing), camy + dist * math.sin(bearing)))

    def look_up(self):
        """Tilt the camera up, find furniture, and place each find with the level picture's depth
        in the same column (same heading), or else with the first wall on the map in that direction."""
        if not self.detect or not hasattr(self.car, "tilt"):
            return
        r = self.car.tilt(TILT_UP_DEG)
        if r.get("result") != "done":
            self.log(f"   camera tilt result {r.get('result')}")
            return
        time.sleep(0.3)
        pose = self.car.pose()
        img = self.car.frame()
        objects = self.detect(img)
        self.car.tilt(-mapper.CAMERA["pitch_deg"])           # back down for the next map picture
        self.record(img, None, pose, None, objects, {"tilt_deg": TILT_UP_DEG})
        fx, fy, cx, cy = mapper.intrinsics()
        for o in objects:
            room = ROOM_HINTS.get(o["label"])
            if not room:
                continue
            x1, y1, x2, y2 = o["box"]
            u = int(min(max((x1 + x2) / 2, 0), mapper.CAMERA["width"] - 1))
            bearing = pose[2] - math.atan2(u - cx, fx)
            camx = pose[0] + mapper.CAMERA["forward_m"] * math.cos(pose[2])
            camy = pose[1] + mapper.CAMERA["forward_m"] * math.sin(pose[2])
            hit = None
            if self.level_cols:
                hit = self.level_cols[u][1]
            if hit is None:
                hit = self.grid.first_wall(camx, camy, bearing, mapper.MAX_RANGE)
            if hit is None:
                continue
            dist = hit + 0.2                                    # to the middle of the object
            self.votes.append((room, camx + dist * math.cos(bearing), camy + dist * math.sin(bearing)))

    def record(self, img, depth, pose, sonar, objects, info):
        """Keep every picture so the map can be rebuilt and tuned later (stage1/replay.py)."""
        try:
            d = os.path.join(self.out_dir, "frames")
            os.makedirs(d, exist_ok=True)
            n = len(self.frames_log)
            if hasattr(img, "save"):
                img.save(os.path.join(d, f"{n:03d}.jpg"), quality=90)
            if depth is not None:
                np.save(os.path.join(d, f"{n:03d}_depth.npy"), depth.astype(np.float16))
            self.frames_log.append({"n": n, "pose": [float(v) for v in pose], "sonar": sonar,
                                    "truth": getattr(self.car, "truth", None),
                                    "objects": objects, "info": info})
            with open(os.path.join(d, "frames.json"), "w") as f:
                json.dump(self.frames_log, f, default=str)
            with open(os.path.join(d, "sonar.json"), "w") as f:
                json.dump(self.sonar_log, f)
            with open(os.path.join(d, "position_fixes.json"), "w") as f:
                json.dump(self.loc_log, f)
        except Exception as e:                  # recording must never stop the run
            self.log(f"   (could not record picture: {e})")

    def scan360(self):
        self.buffering, self.buf_views, self.buf_sonar = True, [], []
        self.scan_marker_fix = None
        try:
            for i in range(8):
                self.look()
                self.look_up()
                self.drain_sonar()
                r = self.car.turn(45)
                if r.get("result") not in ("done",):
                    self.log(f"   turn result {r.get('result')}")
            self.drain_sonar()
        finally:
            self.buffering = False
        corr, pivot = self.marker_fix_during_scan()
        if not corr:
            corr, pivot = self.square_up()
        fix = (lambda p: shift_pose(p, corr, pivot)) if corr else (lambda p: p)
        for pose, cols, walls in self.buf_views:
            self.grid.add_frame(fix(pose), cols, walls=walls)
        for pose, a, m in self.buf_sonar:
            self.grid.add_sonar(fix(pose), a, m)
        self.visited.append(self.grid.cell(*self.car.pose()[:2]))

    def check_markers(self, img, pose):
        """While scanning near the dock: if this picture shows both dock markers, remember the fix.
        Passing the dock now and then resets the slow odometry drift for free."""
        x, y, th = pose
        dist = math.hypot(x, y)
        if not (0.4 < dist < 2.2) or not hasattr(self.car, "set_odom"):
            return
        if abs(wrap(math.atan2(-y, dock.MARKER_XY[0] - x) - th)) > math.radians(35):
            return                                           # dock not in this picture
        try:
            hit = dock.find(img, mapper.CAMERA, odom_heading=th)
        except Exception:
            return
        if hit is None or hit[3].get("markers") != 2 or hit[3].get("range_m", 9) > 1.8:
            return
        mx, my, mth, info = hit
        if math.hypot(mx - x, my - y) > 1.0 or abs(wrap(mth - th)) > math.radians(20):
            return                                           # too big to believe
        self.scan_marker_fix = (pose, (mx, my, mth), info)

    def marker_fix_during_scan(self):
        if not self.scan_marker_fix:
            return None, None
        (px, py, pth), (mx, my, mth), info = self.scan_marker_fix
        dth = wrap(mth - pth)
        corr, pivot = (mx - px, my - py, dth), (px, py)
        x, y, th = shift_pose(self.car.pose(), corr, pivot)
        self.car.set_odom(x, y, th)
        time.sleep(0.3)
        self.dock_fixes.append({"during_scan": True, "moved_m": round(math.hypot(mx - px, my - py), 3),
                                "turned_deg": round(math.degrees(dth), 1), **info})
        self.log(f"   passed the dock: markers seen {info['range_m']} m away, position corrected by "
                 f"{100 * math.hypot(mx - px, my - py):.0f} cm and {math.degrees(dth):.1f} deg")
        return corr, pivot

    def square_up(self):
        """Gyro drift check: turn the heading so the walls just seen sit square (see heading.py)."""
        if not self.buf_views or not hasattr(self.car, "set_odom"):
            return None, None
        est, info = heading.estimate([(pose, cols) for pose, cols, _w in self.buf_views])
        self.loc_log.append({"stop": len(self.visited) + 1, "kind": "heading", "applied": est is not None,
                             **info})
        if est is None:
            return None, None
        dth = heading.GAIN * est
        pivot = self.car.pose()[:2]
        x, y, th = self.car.pose()
        self.car.set_odom(x, y, th + dth)
        time.sleep(0.3)
        self.log(f"   heading corrected by {math.degrees(dth):+.1f} deg (walls sat {info['peak_deg']} deg off square)")
        return (0.0, 0.0, dth), pivot

    # ------------------------------------------------------------ moving
    def drive_to(self, cell):
        x, y = self.grid.xy(*cell)
        px, py, th = self.car.pose()
        turn = math.degrees(wrap(math.atan2(y - py, x - px) - th))
        if abs(turn) > 3:
            self.car.turn(turn)
        px, py, th = self.car.pose()
        dist = math.hypot(x - px, y - py)
        # never drive further than the sonar sees clear: pushing into a wall makes the wheels
        # slip, and slipping wheels ruin the odometry (and with it the whole map)
        if hasattr(self.car, "fresh_sonar_ahead"):
            ahead = self.car.fresh_sonar_ahead(time.time())
            if ahead is not None and ahead < 3.9 and dist > ahead - SONAR_KEEP_M:
                self.log(f"   sonar sees something {ahead:.2f} m ahead: leg cut from {dist:.2f} m")
                dist = ahead - SONAR_KEEP_M
                if dist < 0.1:
                    self.grid.mark_blocked(self.car.pose(), ahead)
                    return False
        sx0, sy0, sth0 = self.car.pose()
        before = self.slip_snapshot()
        r = self.car.forward(dist, SPEED)
        self.drain_sonar()
        self.slip_check(before, (sx0, sy0, sth0))
        self.path.append(self.car.pose())
        if r.get("reason") != "tilted":                 # never keep a way open under a bed
            self.grid.add_trail(sx0, sy0, *self.car.pose()[:2])
        if r.get("result") == "obstacle" and float(r.get("ahead_m", 0.2)) > 0.5 and r.get("reason") != "tilted":
            # nothing ahead: the scanner's side positions saw a door frame or table leg within
            # 12 cm. Do NOT mark a wall ahead (that used to put a fake wall up to 4 m away and
            # closed doorways for good); back off a little and let the planner pick a new line.
            left, right = float(r.get("left_m", 4.0)), float(r.get("right_m", 4.0))
            away = -30 if left < right else 30                   # turn away from the near side
            # remember where it was (a chair or table leg is too thin for the camera map), so the
            # planner keeps clear of it from now on
            near, side = (left, 1.0) if left < right else (right, -1.0)
            if near < 0.5:
                x, y, th = self.car.pose()
                sx, sy = x + mapper.SONAR["forward_m"] * math.cos(th), y + mapper.SONAR["forward_m"] * math.sin(th)
                a = th + side * 0.79
                self.grid.mark_spot(sx + near * math.cos(a), sy + near * math.sin(a))
            self.log(f"   brushed something on the {'left' if left < right else 'right'} (door frame?): "
                     f"stepping 8 cm sideways (back, turn {away} deg, forward) and replanning")
            self.car.forward(-0.15, SPEED)
            self.car.turn(away)
            self.car.forward(0.15, SPEED)
            self.drain_sonar()
            return False
        if r.get("result") == "obstacle":
            self.grid.mark_blocked(self.car.pose(), float(r.get("ahead_m", 0.2)))
            if r.get("reason") == "tilted":
                # the camera stick caught furniture the sonar went under: back out first
                self.log(f"   car tipped {r.get('tilt_deg')} deg (stuck under furniture): backing out")
                self.car.forward(-0.15, SPEED)
                self.drain_sonar()
            self.log(f"   stopped by an obstacle {r.get('ahead_m')} m ahead; replanning")
            return False
        return r.get("result") == "done"

    # ------------------------------------------------------------ main loop
    def run(self, max_stops=30, max_minutes=40, undock_m=0.5):
        t0 = time.time()
        self.path.append(self.car.pose())
        if undock_m:
            # the dock sits under the dispenser, whose legs hide most of the room: drive out first
            self.log(f"leaving the dock: forward {undock_m} m")
            r = self.car.forward(undock_m, SPEED)
            self.drain_sonar()
            self.grid.add_trail(0.0, 0.0, *self.car.pose()[:2])
            self.path.append(self.car.pose())
            if r.get("result") != "done":
                self.log(f"   undock result {r.get('result')}")
        for stop in range(1, max_stops + 1):
            self.log(f"stop {stop}: scanning 360 degrees at {self.fmt(self.car.pose())}")
            self.scan360()
            self.save()
            if time.time() - t0 > max_minutes * 60:
                self.log("time limit reached")
                break
            state = self.grid.plan_state()
            here = self.grid.cell(*self.car.pose()[:2])
            goal, cells = planner.choose_goal(state, self.grid.res, here, self.visited)
            if goal is None:
                # every edge is seen, but a room seen only through its doorway was never entered
                goal, cells = planner.choose_unvisited(state, self.grid.res, here, self.visited)
                if goal is None:
                    self.log("no frontier left and every part of the flat visited: done")
                    break
                gx, gy = self.grid.xy(*goal)
                self.log(f"   no frontier left; going to scan an area not visited yet at ({gx:.2f}, {gy:.2f})")
            _, ok = planner.traversable(state, self.grid.res)
            # straight legs may only cut across roomy floor, so they do not clip door frames
            roomy = planner.comfortable(state, self.grid.res)
            for c in cells:
                roomy[c] = True
            legs = planner.simplify(cells, roomy, int(MAX_LEG_M / self.grid.res))
            gx, gy = self.grid.xy(*goal)
            self.log(f"   next frontier at ({gx:.2f}, {gy:.2f}), {len(legs)} legs")
            for leg in legs:
                if not self.drive_to(leg):
                    break
        self.save(final=True)
        return self.summary()

    # ------------------------------------------------------------ wheel slip
    def slip_snapshot(self):
        """Sonar distance ahead and a tiny grey picture, taken while standing still."""
        if not hasattr(self.car, "fresh_sonar_ahead"):
            return None
        t = time.time()
        try:
            img = self.car.frame()
            small = np.asarray(img.convert("L").resize((80, 60)), np.float32) if hasattr(img, "convert") else None
        except Exception:
            small = None
        return {"sonar": self.car.fresh_sonar_ahead(t), "img": small}

    def slip_check(self, before, start):
        """Wheels can spin against a chair leg or door frame while the car does not move; the
        wheel counters then say it drove on. Check with the sonar (did the wall ahead come closer
        by as much as we drove?) and the camera (did the picture change at all?)."""
        if not before:
            return
        x, y, th = self.car.pose()
        moved = math.hypot(x - start[0], y - start[1])
        if moved < 0.2:
            return
        after = self.slip_snapshot()
        if before["img"] is None or after["img"] is None:
            return                                            # no camera: cannot be sure, leave it
        change = float(np.mean(np.abs(after["img"] - before["img"])))
        real = None
        if change < 2.0:                                      # picture did not change: car stood still
            real = 0.0
        s0, s1 = before["sonar"], after["sonar"]
        if real is None and change < 5.0 and s0 is not None and s1 is not None and s0 < 3.0 and s1 < 3.0 \
                and abs(wrap(th - start[2])) < 0.1 and s0 - s1 < 0.4 * moved:
            real = max(s0 - s1, 0.0)                          # little change and the wall ahead hardly came closer
        self.loc_log.append({"kind": "slip_check", "moved": round(moved, 3), "change": round(change, 2),
                             "sonar": [s0, s1], "slip": real is not None,
                             "truth": getattr(self.car, "truth", None)})
        if real is None:
            return
        k = real / moved
        nx, ny = start[0] + k * (x - start[0]), start[1] + k * (y - start[1])
        self.log(f"   wheels slipped: counted {moved:.2f} m but moved about {real:.2f} m; position put back")
        self.car.set_odom(nx, ny, th)
        time.sleep(0.3)

    # ------------------------------------------------------------ back to the dock
    def face(self, heading):
        d = math.degrees(wrap(heading - self.car.pose()[2]))
        if abs(d) > 2:
            self.car.turn(d)

    def go_to(self, x, y, tries=8):
        """Drive along the map to (x, y) in the odometry frame. True when within 15 cm."""
        for _ in range(tries):
            px, py, _th = self.car.pose()
            if math.hypot(x - px, y - py) < 0.15:
                return True
            state = self.grid.plan_state()
            goal, cells = planner.path_to(state, self.grid.res, self.grid.cell(px, py), self.grid.cell(x, y),
                                           near_cells=10)
            if goal is None:
                self.log("   no path on the map")
                return False
            roomy = planner.comfortable(state, self.grid.res)
            for c in cells:
                roomy[c] = True
            for leg in planner.simplify(cells, roomy, int(MAX_LEG_M / self.grid.res)):
                if not self.drive_to(leg):
                    break
        px, py, _th = self.car.pose()
        return math.hypot(x - px, y - py) < 0.15

    def fix_from_markers(self):
        """Look at the dock markers; if seen, replace the odometry with the true position."""
        time.sleep(0.4)
        img = self.car.frame()
        if not isinstance(img, Image.Image) or not hasattr(self.car, "set_odom"):
            return False
        before = self.car.pose()
        try:
            hit = dock.find(img, mapper.CAMERA, odom_heading=before[2])
        except Exception as e:                                   # e.g. OpenCV missing
            self.log(f"   could not look for the dock markers: {e}")
            return False
        if hit is None:
            self.log("   dock markers not seen")
            return False
        x, y, th, info = hit
        self.car.set_odom(x, y, th)
        time.sleep(0.4)
        moved = math.hypot(x - before[0], y - before[1])
        self.log(f"   dock markers seen ({info['markers']} of 2, {info['range_m']} m away): position corrected by "
                 f"{100 * moved:.0f} cm and {math.degrees(wrap(th - before[2])):.1f} deg")
        self.dock_fixes.append({"moved_m": round(moved, 3), "turned_deg": round(math.degrees(wrap(th - before[2])), 1),
                                **info})
        return True

    def true_offset(self):
        """Simulation only: how far the car's own estimate is from the truth (cm, deg)."""
        t = getattr(self.car, "truth", None)
        dk = self.dock_world
        if not t or not dk:
            return None
        h = math.radians(dk["heading_deg"])
        dx, dy = t["car"]["x"] - dk["x"], t["car"]["y"] - dk["y"]
        tx, ty = dx * math.cos(-h) - dy * math.sin(-h), dx * math.sin(-h) + dy * math.cos(-h)
        th = math.radians(t["car"]["heading_deg"]) - h
        px, py, pth = self.car.pose()
        return round(100 * math.hypot(px - tx, py - ty), 1), round(math.degrees(wrap(pth - th)), 1)

    def go_home(self):
        """Drive back, correct the position from the dock markers, and reverse into the dock."""
        self.log(f"going back to the dock (car thinks it is at {self.fmt(self.car.pose())}; "
                 f"true error {self.true_offset()} cm/deg)")
        # 1) get to the spot in front of the dock and check the position on the markers. If the
        #    markers show the car was somewhere else (run 20: 69 cm off, seen through a doorway),
        #    drive to the spot again with the corrected position and look again.
        placed = reached = seen = False
        for attempt in range(3):
            if not self.go_to(dock.APPROACH_M, 0.0):
                self.log("   could not reach the spot in front of the dock: looking for the markers from here")
                px, py, _th = self.car.pose()
                self.face(math.atan2(-py, dock.MARKER_XY[0] - px))
                if self.fix_from_markers():
                    continue                                 # try again with the corrected position
                return False
            self.face(math.pi)                                   # look at the dock
            reached = True
            if self.fix_from_markers():
                seen = True
                self.log(f"   after the marker fix: true error {self.true_offset()} cm/deg")
                px, py, _th = self.car.pose()
                if math.hypot(dock.APPROACH_M - px, py) < 0.15:
                    placed = True
                    break
                self.log(f"   markers show the car is {100 * math.hypot(dock.APPROACH_M - px, py):.0f} cm "
                         f"from the spot: driving there again")
        if not placed and reached and not seen:
            # the car may be well off where it thinks: turn round looking for the markers
            self.log("   dock markers not seen: turning round to look for them")
            for _ in range(8):
                self.car.turn(45)
                if self.fix_from_markers():
                    seen = True
                    break
            if seen:
                for attempt in range(2):
                    if self.go_to(dock.APPROACH_M, 0.0):
                        self.face(math.pi)
                        self.fix_from_markers()
                    px, py, _th = self.car.pose()
                    if math.hypot(dock.APPROACH_M - px, py) < 0.15:
                        placed = True
                        break
            elif not self.blind_dock:
                self.log("   dock markers never seen: staying in front of the dock")
                return False
            else:
                self.log("   dock markers never seen: going in on odometry alone")
                placed = True
        if not placed:
            self.log("   could not line up in front of the dock: NOT reversing in")
            return False
        # 2) closer, look again, line up exactly on the dock's centre line
        near = dock.APPROACH_M - 0.3
        for _ in range(3):
            self.go_to(near, 0.0, tries=3)
            self.face(math.pi)
            self.fix_from_markers()                              # closer = more exact
            px, py, _th = self.car.pose()
            if math.hypot(near - px, py) <= 0.04:
                break
            self.drive_to(self.grid.cell(near, 0.0))
            px, py, _th = self.car.pose()
            if math.hypot(near - px, py) <= 0.06:
                break
        px, py, _th = self.car.pose()
        if math.hypot(near - px, py) > 0.10:
            self.log(f"   still {100 * math.hypot(near - px, py):.0f} cm off the dock line: NOT reversing in")
            return False
        self.face(0.0)                                           # back towards the dock
        x_now = self.car.pose()[0]
        r = self.car.forward(-x_now, SPEED)
        self.drain_sonar()
        err = self.true_offset()
        self.log(f"   reversed {x_now:.2f} m into the dock ({r.get('result')}); car thinks {self.fmt(self.car.pose())}; "
                 f"true error {err} cm/deg")
        self.dock_result = {"fixes": self.dock_fixes, "true_error_cm_deg": err, "pose": list(self.car.pose())}
        return True

    @staticmethod
    def fmt(p):
        return f"x {p[0]:.2f} y {p[1]:.2f} heading {math.degrees(p[2]):.0f}"

    # ------------------------------------------------------------ results
    def rooms(self):
        labels, ids = roomseg.segment(self.grid.state(), self.grid.res)
        named = roomseg.name_rooms(labels, ids, self.votes, self.grid)
        return labels, named

    def save(self, final=False):
        os.makedirs(self.out_dir, exist_ok=True)
        self.grid.save_png(os.path.join(self.out_dir, "explored_map.png"))
        if not final:
            return
        labels, named = self.rooms()
        info = {"grid": self.grid.to_dict(),
                # names are only SUGGESTIONS: the caregiver confirms or changes each one in the app
                "rooms": [{"id": int(i), "name": nm, "suggested_name": nm, "confirmed": False, "votes": dict(cnt), "box_m": roomseg.room_box(labels, i, self.grid),
                           "area_m2": round(float((labels == i).sum()) * self.grid.res ** 2, 2)}
                          for i, (nm, cnt) in named.items()],
                "path": [[round(p[0], 3), round(p[1], 3), round(math.degrees(p[2]), 1)] for p in self.path],
                "votes": [[v[0], round(v[1], 2), round(v[2], 2)] for v in self.votes],
                "depth_vs_sonar": self.depth_checks[-50:]}
        with open(os.path.join(self.out_dir, "explored_map.json"), "w") as f:
            json.dump(info, f, indent=1)
        np.save(os.path.join(self.out_dir, "explored_grid.npy"), self.grid.state())
        np.save(os.path.join(self.out_dir, "explored_plan.npy"), self.grid.plan_state())   # + where it drove
        np.save(os.path.join(self.out_dir, "explored_labels.npy"), labels)
        self.draw(labels, named)

    def draw(self, labels, named):
        s = self.grid.state()
        rgb = np.full(s.shape + (3,), 160, np.uint8)
        rgb[s == 0] = 255
        palette = {"living_room": (255, 214, 153), "kitchen": (170, 220, 170), "bedroom": (170, 190, 240),
                   "bathroom": (200, 170, 230), "unknown": (225, 225, 225)}
        for i, (nm, _c) in named.items():
            rgb[labels == i] = palette.get(nm, (230, 230, 200))
        rgb[s == 1] = 20
        # crop to what was seen
        rs, cs = np.nonzero(s != -1)
        r0, r1, c0, c1 = max(rs.min() - 5, 0), rs.max() + 6, max(cs.min() - 5, 0), cs.max() + 6
        img = Image.fromarray(rgb[r0:r1, c0:c1][::-1]).resize(((c1 - c0) * 4, (r1 - r0) * 4), Image.NEAREST)
        d = ImageDraw.Draw(img)

        def px(x, y):
            r, c = self.grid.cell(x, y)
            return ((c - c0) * 4 + 2, (r1 - 1 - r) * 4 + 2)
        pts = [px(p[0], p[1]) for p in self.path]
        if len(pts) > 1:
            d.line(pts, fill=(220, 40, 40), width=3)
        for room, x, y in self.votes:
            a, b = px(x, y)
            d.ellipse([a - 3, b - 3, a + 3, b + 3], outline=(0, 0, 0), fill=palette.get(room))
        for i, (nm, cnt) in named.items():
            rs, cs = np.nonzero(labels == i)
            a, b = px(*self.grid.xy(int(rs.mean()), int(cs.mean())))
            d.text((a - 25, b), nm.replace("_", " "), fill=(0, 0, 0))
        img.save(os.path.join(self.out_dir, "explored_rooms.png"))

    def summary(self):
        labels, named = self.rooms()
        s = self.grid.state()
        return {"stops": len(self.visited), "free_m2": round(float((s == 0).sum()) * self.grid.res ** 2, 1),
                "rooms": {int(i): nm for i, (nm, _c) in named.items()}, "votes": len(self.votes)}
