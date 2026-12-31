"""Stage 2 search: look-out points, looking round for faces, the band, calling the patient.

Ported from the Webots project (stage2/deliver.py). ``SearchMixin`` is one half of
``navigator.delivery.Delivery``; it expects ``self.car``, ``self.v`` (vision),
``self.ex`` (an Explorer holding the map), ``self.log`` and ``self.out_dir``.
"""
import math
import os
import time

import numpy as np

from backend.navigator import mapper, planner
from backend.navigator.explore import SPEED, TILT_UP_DEG, shift_pose

FACE_THRESHOLD = 0.35        # ArcFace similarity needed to call a face the patient
FACE_WIDTH_M = 0.15          # a face is about this wide (used to guess the distance)
LOOK_MIN_M, LOOK_MAX_M = 0.9, 3.5   # tilted 35 deg up, faces show between these distances
COVER = 0.92                 # look-out points must see this share of the floor
MAX_POINTS = 16
MIN_SPACING_M = 1.0         # look-out points at least this far apart
PERSON_WIDTH_M = 0.45       # shoulders, for a rough distance to a person seen without a face
MIN_FACE_M = 0.7            # a face box nearer than this (by its size) is a false detection
CLOSE_PX = 40                # a face narrower than this (pixels) is too small to be sure about
CHECK_M = 1.2                # drive this close to an unsure face and look again
MAX_CHECKS = 6
APPROACH_M = 1.4             # first stop this far from the patient, then look again
HAND_OVER_M = 0.35           # final gap between the car's front sonar and the patient
WAIT_S = 8                   # simulated: the patient takes the cup
DOCK_DH = 1.55               # sim only: face centre height minus camera height (scoring)
DOCK_WORLD = (-0.6, -2.6, 90.0)
CALL_SURE = 0.6              # band this sure -> go near its spot and call the patient
CALL_FROM_M = (1.2, 2.2, 1.6)  # stand this far from the band's spot to call (min, max, best)
CALL_WAIT_S = 3.0
CLOSE_TILT_DEG = 45          # camera tilt for a person standing close (the servo's top limit)
BAND_MANY_SURE = 0.6         # band this sure a faceless person is the patient -> many views
BAND_MANY_RADII = (1.2, 1.7, 2.3)
BAND_MANY_MAX = 9
BAND_SURE = 0.35             # band guess this sure (share of probability within 1 m) -> go look there
BAND_SKIP = 0.0              # band never skips a sighting (it was too sure of the exact spot); it only orders the search ...
BAND_SKIP_SURE = 0.6         # ... but only once the band's own guess is at least this sure


# ------------------------------------------------------------------ map
def map_file(maps_dir):
    """The map that deliveries use, or None. delivery_map.npy is one picked by hand (a copy of the
    best mapping run); a mapping run that is newer than it wins, so mapping again takes effect."""
    paths = [os.path.join(maps_dir, name) for name in ("delivery_map.npy", "explored_plan.npy")]
    paths = [path for path in paths if os.path.exists(path)]
    if paths:
        return max(paths, key=os.path.getmtime)       # the first one when they are equally old
    path = os.path.join(maps_dir, "explored_grid.npy")
    return path if os.path.exists(path) else None


def load_grid(maps_dir):
    g = mapper.Grid()
    path = map_file(maps_dir)
    if path is None:
        raise FileNotFoundError(f"no map in {maps_dir}: run the mapping (Stage 1) first")
    st = np.load(path)
    g.seen[:] = st != -1
    g.logodds[st == 0] = mapper.L_MIN
    g.logodds[st == 2] = mapper.L_MIN
    g.logodds[st == 1] = mapper.L_MAX
    g.hard[:] = st == 1
    g.trail[:] = st == 2
    return g, os.path.basename(path)


def lookout_points(g, start_xy):
    """Greedy: pick roomy reachable spots until together they see COVER of the reachable floor."""
    st = g.plan_state()
    _strict, ok = planner.traversable(st, g.res)
    s = planner.free_start(g.cell(*start_xy), ok)
    if s is None:                       # car is in a spot the map calls blocked: no plan from here
        return [], 0
    dist, _ = planner.dijkstra_from(s, ok)
    reach = np.zeros_like(ok)
    for c in dist:
        reach[c] = True
    roomy = planner.comfortable(st, g.res) & reach
    free = (st == 0) | (st == 2)
    step = int(0.4 / g.res)
    cands = [(r, c) for r, c in zip(*np.nonzero(roomy)) if r % step == 0 and c % step == 0]
    # floor where a person could stand: free, within 1.5 m of somewhere the car can reach
    target = free & mapper_dilate(reach, int(1.5 / g.res))
    tidx = set(zip(*np.nonzero(target)))
    wall = st == 1
    views = {}
    nr = 90
    for cand in cands:
        seen = set()
        for k in range(nr):
            a = 2 * math.pi * k / nr
            for i in range(int(LOOK_MIN_M / g.res), int(LOOK_MAX_M / g.res)):
                r = int(round(cand[0] + i * math.sin(a)))
                c = int(round(cand[1] + i * math.cos(a)))
                if not g.inside(r, c) or wall[r, c]:
                    break
                if (r, c) in tidx:
                    seen.add((r, c))
        # rays only sample a fan: widen each seen cell a little
        views[cand] = seen
    # pick the next look-out by "new floor seen per metre driven", starting where the car is,
    # so nearby rooms are searched first and the car does not criss-cross the flat
    order, covered = [], set()
    total = max(len(tidx), 1)
    here = g.cell(*start_xy)
    while len(covered) / total < COVER and len(order) < MAX_POINTS:
        def value(c):
            gain = len(views[c] - covered)
            far = math.hypot(c[0] - here[0], c[1] - here[1]) * g.res
            return gain / (1.0 + 0.5 * far)
        pool = [c for c in cands if all(math.hypot(c[0] - o[0], c[1] - o[1]) * g.res >= MIN_SPACING_M
                                        for o in order)]
        best = max(pool, key=value, default=None)
        if best is None or len(views[best] - covered) < 0.02 * total:
            break
        order.append(best)
        covered |= views[best]
        here = best
    return [g.xy(*c) for c in order], round(100 * len(covered) / total)


def mapper_dilate(mask, n):
    return planner.inflate(mask, n)


class SearchMixin:
    def set_tilt(self, deg):
        """Camera tilt servo; remember the angle so face distances are worked out right."""
        r = self.car.tilt(deg)
        self.tilt_now = float(deg)
        return r

    def call_and_look(self, why):
        """Beep / say "medicine time" so the patient turns round, then look straight ahead."""
        if not hasattr(self.car, "call_patient"):
            return None
        self.log(f"   calling the patient ({why}): \"medicine time\"")
        self.car.call_patient()
        time.sleep(CALL_WAIT_S)
        self.calls += 1
        return self.look_for_patient(turns=1) or self.sweep_for_patient()

    def band_call(self):
        """The band is sure where the patient is: stand 1.2-2.2 m from that spot, face it, call."""
        if self.band is None or not self.band.ready(3):
            return None
        bx, by, sure = self.band.best()
        if sure < CALL_SURE or any(math.hypot(bx - a, by - b) < 1.0 for a, b in self.called):
            return None
        self.called.append((bx, by))
        lo, hi, want = CALL_FROM_M
        px, py, _ = self.car.pose()
        d = math.hypot(bx - px, by - py)
        clear = self.ex.grid.first_wall(px, py, math.atan2(by - py, bx - px), max(d - 0.3, 0.1)) is None
        if not (lo <= d <= hi and clear):
            spot = self.spot_near(bx, by, lo=lo, hi=hi, want=want)
            if spot is None:
                self.log("   band: no spot to call the patient from")
                return None
            self.log(f"   band: patient most likely near ({bx:.2f}, {by:.2f}) ({sure:.0%} sure): going there to call them")
            self.ex.go_to(*spot)
        self.face_point(bx, by)
        return self.call_and_look("the band says they are here")

    def band_update(self):
        if self.band is None:
            return False
        q = getattr(self.car, "band", None)
        if q is None:
            return False
        return self.band.update(q)

    def band_order(self, points, i):
        """Re-sort the look-outs not visited yet: most likely to see the patient per metre first."""
        if self.band is None or not self.band.ready():
            return points
        here = self.car.pose()[:2]
        rest = points[i:]

        def value(p):
            m = self.band.mass_seen_from(p[0], p[1], LOOK_MIN_M, LOOK_MAX_M)
            return m / (1.0 + 0.3 * math.hypot(p[0] - here[0], p[1] - here[1]))
        rest = sorted(rest, key=value, reverse=True)
        bx, by, sure = self.band.best()
        if sure >= 0.8:             # the band is very sure: do not search far rooms it rules out
            keep = [p for p in rest if math.hypot(p[0] - bx, p[1] - by) <= 4.0]
            if keep and len(keep) < len(rest):
                self.log(f"   band: {len(rest) - len(keep)} look-outs dropped, too far from where the band says")
            rest = keep or rest
        g = self.ex.grid

        def saw(a, b):          # already looked at that area from close enough, nothing in between
            d = math.hypot(bx - a, by - b)
            return d < 1.5 or (d < 2.5 and g.first_wall(a, b, math.atan2(by - b, bx - a), d) is None)
        if sure >= BAND_SURE and not any(saw(a, b) for a, b in self.looked) \
                and not any(math.hypot(bx - a, by - b) < 1.0 for a, b in self.band_tried):
            self.band_tried.append((bx, by))
            # a roomy spot that sees the guessed area (not a tight corner by a doorway)
            spot = self.spot_near(bx, by, lo=1.2, hi=2.6, want=1.8, roomy=True)
            if spot:
                rest.insert(0, spot)
                self.log(f"   band: patient most likely near ({bx:.2f}, {by:.2f}) ({sure:.0%} sure): looking there next")
        return points[:i] + rest

    def look_for_patient(self, turns=8):
        """Turn round with the camera up. Returns the best patient sighting or None."""
        best = None
        full = turns >= 8 and self.ex.perceive is not None
        if full:                                       # level pictures too: check heading and position
            self.ex.buffering, self.ex.buf_views, self.ex.buf_sonar = True, [], []
            self.ex.scan_marker_fix = None
        try:
            for i in range(turns):
                if full:
                    self.set_tilt(0)
                    try:
                        self.ex.look()
                    except Exception as e:
                        self.log(f"   (level picture failed: {e})")
                hit = None
                # one-way looks (checking a person close by): if the face is not found at the
                # normal angle, tilt the camera further up, a near face sits high in the picture
                for t in ((TILT_UP_DEG,) if turns > 1 else (TILT_UP_DEG, CLOSE_TILT_DEG)):
                    r = self.set_tilt(t)
                    if r.get("result") != "done":
                        self.log(f"   camera tilt result {r.get('result')}")
                    time.sleep(0.3)
                    hit = self.check_faces()
                    if hit:
                        break
                if hit and (best is None or hit["similarity"] > best["similarity"]):
                    best = hit
                if best and best["similarity"] >= FACE_THRESHOLD + 0.1:
                    break                                     # sure enough: stop turning
                if i < turns - 1:
                    self.car.turn(360 / turns)
        finally:
            self.set_tilt(0)
            if full:
                self.ex.buffering = False
                self.ex.drain_sonar()
                corr, pivot = self.ex.marker_fix_during_scan()
                if not corr:
                    corr, pivot = self.ex.square_up()
                # keep the map up to date (rooms the mapping run hardly saw get filled in)
                fix = (lambda p: shift_pose(p, corr, pivot)) if corr else (lambda p: p)
                for pose, cols, walls in self.ex.buf_views:
                    self.ex.grid.add_frame(fix(pose), cols, walls=walls)
                for pose, a, m in self.ex.buf_sonar:
                    self.ex.grid.add_sonar(fix(pose), a, m)
                self.looked.append(self.car.pose()[:2])
                if corr and best:                       # move the sighting with the corrected position
                    x, y, _ = shift_pose((*best["xy"], 0.0), corr, pivot)
                    best["xy"] = (x, y)
        return best

    def check_faces(self):
        pose = self.car.pose()
        img = self.car.frame_hi() if hasattr(self.car, "frame_hi") else self.car.frame()
        if hasattr(img, "size"):                       # the large still has its own focal length
            W, H = img.size
            fx = (W / 2) / math.tan(mapper.CAMERA["hfov_rad"] / 2)
            self.fx = self.fy = fx
            self.cx, self.cy = W / 2 - 0.5, H / 2 - 0.5
        out = []
        faces = self.v.faces(img)
        people = [o for o in self.v.objects(img, conf=0.4) if o["label"] == "person"] \
            if hasattr(self.v, "objects") else []
        for o in people:
            x1, y1, x2, y2 = o["box"]
            if any(x1 <= (f["box"][0] + f["box"][2]) / 2 <= x2 for f in faces):
                continue                                   # its face is in view: the face check decides
            u, w = (x1 + x2) / 2, max(x2 - x1, 1)
            bearing = pose[2] - math.atan2(u - self.cx, self.fx)
            dist = PERSON_WIDTH_M * self.fx / w
            if dist > 4.0:
                continue                                   # too far to judge the spot
            dist = max(dist, 0.4)
            px, py = pose[0] + dist * math.cos(bearing), pose[1] + dist * math.sin(bearing)
            r_, c_ = self.ex.grid.cell(px, py)
            if not self.ex.grid.inside(r_, c_) or not self.ex.grid.seen[max(r_ - 6, 0):r_ + 7, max(c_ - 6, 0):c_ + 7].any():
                continue                                   # outside the known flat: a picture or a mistake
            if not self.rejected_near(px, py):
                self.log(f"   person seen without a readable face, about {dist:.1f} m away at ({px:.2f}, {py:.2f})")
                kind = "close_person" if dist < 0.8 or y1 < 2 else "person"   # box cut off: too close to judge
                self.unsure.append({"similarity": 0.0, "width_px": 0, "xy": (px, py), "kind": kind,
                                    "dist_m": dist, "bearing": bearing})
        for f in faces:
            sim = self.v.similarity(self.v.embed(img, f["box"]))
            x1, y1, x2, y2 = f["box"]
            u, vv, w = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, 1)
            bearing = pose[2] - math.atan2(u - self.cx, self.fx)
            elev = math.radians(self.tilt_now) + math.atan2(self.cy - vv, self.fy)
            slant = FACE_WIDTH_M * self.fx / w
            dist = slant * math.cos(elev)
            camx = pose[0] + mapper.CAMERA["forward_m"] * math.cos(pose[2])
            camy = pose[1] + mapper.CAMERA["forward_m"] * math.sin(pose[2])
            px, py = camx + dist * math.cos(bearing), camy + dist * math.sin(bearing)
            if not (MIN_FACE_M <= slant <= 7.0) or (y2 - y1) > 1.6 * w or w > 1.6 * (y2 - y1):
                continue                                   # not a real face (wall pattern, too close, odd shape)
            small = w < CLOSE_PX
            rec = {"similarity": round(sim, 3), "box": f["box"], "conf": f["conf"], "dist_m": round(dist, 2),
                   "width_px": round(w), "bearing": bearing, "xy": (px, py), "car": pose,
                   "truth": self.truth_people()}
            self.faces_seen.append({k: v for k, v in rec.items() if k != "bearing"})
            if sim >= FACE_THRESHOLD:
                who = "PATIENT"
            elif small:
                who = "too small to be sure"
            else:
                who = "not the patient"
            self.log(f"   face seen: similarity {sim:.2f} ({who}), {w:.0f} px wide, about {dist:.1f} m away at "
                     f"({px:.2f}, {py:.2f})")
            if hasattr(img, "crop"):                          # keep what the car saw, for checking
                d = os.path.join(self.out_dir, "faces")
                os.makedirs(d, exist_ok=True)
                half = w * 0.8
                img.crop((u - half, vv - half, u + half, vv + half)).resize((112, 112)).save(
                    os.path.join(d, f"{len(self.faces_seen):03d}_sim{sim:.2f}_{w:.0f}px.jpg"))
            if sim >= FACE_THRESHOLD:
                out.append(rec)
            elif small and not self.rejected_near(px, py):
                self.unsure.append(rec)
                os.makedirs(self.out_dir, exist_ok=True)
                if hasattr(img, "save"):
                    img.save(os.path.join(self.out_dir, "patient_found.jpg"))
        return max(out, key=lambda d: d["similarity"]) if out else None

    def rejected_near(self, x, y):
        return any(math.hypot(x - a, y - b) < 0.8 for a, b in self.rejected)

    def check_closer(self, cand):
        """Drive to about CHECK_M from an unsure face and look again. Returns a patient sighting or None."""
        tx, ty = cand["xy"]
        self.log(f"   going closer to check the face at ({tx:.2f}, {ty:.2f})")
        if cand.get("kind") == "close_person" and any(math.hypot(tx - a, ty - b) < 0.8 for a, b in self.close_tried):
            cand = dict(cand, kind="person")          # backed away from them before: look from the sides
        if cand.get("kind") == "close_person":
            self.close_tried.append((tx, ty))
            # standing right next to someone: the face is above the picture. Back away from them
            # and look again; a full view gives a face (or a better position to check from).
            self.ex.face(cand["bearing"])
            # no sonar at the back: only reverse as far as the map says is clear behind the car
            px, py, th = self.car.pose()
            wall = self.ex.grid.first_wall(px, py, th + math.pi, 1.3)
            back = 0.9 if wall is None else max(0.0, min(0.9, wall - 0.35))
            self.log(f"   person right next to the car: backing away {back:.2f} m to see their face")
            if back > 0.05:
                self.car.forward(-back, SPEED)
            self.ex.drain_sonar()
            hit = self.look_for_patient(turns=1) or self.sweep_for_patient()
            if hit:
                return hit
            if self.band is None or not self.band.ready(3) or self.band.mass_near(tx, ty, 1.2) < 0.15:
                self.log("   still no face: will check them from the side if seen again")
                return None
            self.log(f"   still no face, but the band says the patient is likely here "
                     f"({self.band.mass_near(tx, ty, 1.2):.0%}): checking them from the sides now")
        if cand.get("kind") in ("person", "close_person"):
            # a person whose face we could not read: they may be facing away. Look from up to
            # three sides before giving up on them.
            goals = self.spots_around(tx, ty, 1.5, 4)
            backed = False
            if self.band is not None and self.band.ready(3):
                bx, by, sure = self.band.best()
                backed = sure >= BAND_MANY_SURE and math.hypot(tx - bx, ty - by) < 1.5
            if backed:
                # the band says this is very likely the patient: something (a bed frame, a chair)
                # may hide the face from one side. Call them, then look from many sides AND distances.
                self.log(f"   band is {sure:.0%} sure the patient is here: calling, then checking from "
                         f"several sides and distances")
                if not any(math.hypot(tx - a, ty - b) < 1.0 for a, b in self.called):
                    self.called.append((tx, ty))
                    self.face_point(tx, ty)
                    hit = self.call_and_look("the band says this person is the patient")
                    if hit:
                        return hit
                goals = []
                for r in BAND_MANY_RADII:
                    for g in self.spots_around(tx, ty, r, 4):
                        if all(math.hypot(g[0] - a, g[1] - b) > 0.4 for a, b in goals):
                            goals.append(g)
                # visit nearest-next so the car does not criss-cross the room
                here, order = self.car.pose()[:2], []
                while goals and len(order) < BAND_MANY_MAX:
                    g = min(goals, key=lambda q: math.hypot(q[0] - here[0], q[1] - here[1]))
                    goals.remove(g)
                    order.append(g)
                    here = g
                goals = order
            for goal in goals:
                self.log(f"   looking at them from ({goal[0]:.2f}, {goal[1]:.2f}), "
                         f"{math.hypot(goal[0] - tx, goal[1] - ty):.1f} m away")
                self.ex.go_to(*goal)
                self.face_point(tx, ty)
                hit = self.look_for_patient(turns=1) or self.sweep_for_patient()
                if hit:
                    return hit
        else:
            goal = self.spot_near(tx, ty, lo=0.9, hi=1.5, want=CHECK_M)
            if goal is not None:
                self.ex.go_to(*goal)
            self.face_point(tx, ty)
            hit = self.look_for_patient(turns=1) or self.sweep_for_patient()
            if hit:
                return hit
        if cand.get("kind") in ("person", "close_person") and not any(
                math.hypot(tx - a, ty - b) < 1.0 for a, b in self.called):
            # a person whose face never showed: they may simply have their back to us. Call them.
            self.called.append((tx, ty))
            px, py, _ = self.car.pose()
            if math.hypot(tx - px, ty - py) < 1.0:
                self.face_point(tx, ty)
                _x, _y, th = self.car.pose()
                wall = self.ex.grid.first_wall(_x, _y, th + math.pi, 1.0)
                back = 0.4 if wall is None else max(0.0, min(0.4, wall - 0.35))
                if back > 0.05:                         # step back so the face fits in the picture
                    self.car.forward(-back, SPEED)
                    self.ex.drain_sonar()
            self.face_point(tx, ty)
            hit = self.call_and_look("a person whose face we could not see")
            if hit:
                return hit
        self.log("   checked from closer: not the patient")
        self.rejected.append((tx, ty))
        return None

    def truth_people(self):
        t = getattr(self.car, "truth", None)
        if not t:
            return None
        return {k: to_odom(t[k]) for k in ("patient", "visitor", "car") if t.get(k)}

    def sweep_for_patient(self):
        """Small look left and right (the first guess can be off by a few degrees), at the normal
        camera angle and tilted further up (a person standing close has their face high up)."""
        try:
            for turn in (-30, 60):
                self.car.turn(turn)
                for t in (TILT_UP_DEG, CLOSE_TILT_DEG):
                    self.set_tilt(t)
                    time.sleep(0.3)
                    hit = self.check_faces()
                    if hit:
                        if t != TILT_UP_DEG:
                            self.log(f"   face found with the camera tilted up {t} deg")
                        return hit
            self.car.turn(-30)
        finally:
            self.set_tilt(0)
        return None


def to_odom(p):
    """Sim world (x, y, heading deg) -> odometry frame of the dock."""
    X, Y = p["x"], p["y"]
    x, y = Y - DOCK_WORLD[1], DOCK_WORLD[0] - X
    th = math.radians(p.get("heading_deg", 0.0) - DOCK_WORLD[2])
    return (x, y, th)
