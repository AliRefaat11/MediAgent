"""Stage 2 approach: drive up to the patient once they are found.

Ported from the Webots project (stage2/deliver.py). ``ApproachMixin`` is the other
half of ``navigator.delivery.Delivery``.
"""
import math
import time

from backend.navigator import mapper, planner
from backend.navigator.explore import SPEED, TILT_UP_DEG, wrap
from backend.navigator.search import APPROACH_M, HAND_OVER_M


class ApproachMixin:
    def face_point(self, x, y):
        px, py, _ = self.car.pose()
        self.ex.face(math.atan2(y - py, x - px))

    def face_still_fresh(self, sight, moved_m=0.3):
        """True if `sight` is a real face sighting made from (about) where the car is now."""
        if not sight or "similarity" not in sight or not sight.get("car"):
            return False
        cx, cy = sight["car"][0], sight["car"][1]
        px, py, _ = self.car.pose()
        return math.hypot(px - cx, py - cy) <= moved_m

    def aim_at_person(self, tx, ty):
        """Turn so the person nearest the expected spot is straight ahead (odometry can be a bit off)."""
        px, py, th = self.car.pose()
        want = math.atan2(ty - py, tx - px)
        self.set_tilt(TILT_UP_DEG / 2)
        try:
            for extra in (0, -45, 90):
                if extra:
                    self.car.turn(extra)
                time.sleep(0.3)
                img = self.car.frame_hi() if hasattr(self.car, "frame_hi") else self.car.frame()
                if not hasattr(img, "size") or not hasattr(self.v, "objects"):
                    return False
                W, H = img.size
                fx = (W / 2) / math.tan(mapper.CAMERA["hfov_rad"] / 2)
                pose = self.car.pose()
                best = None
                for o in self.v.objects(img, conf=0.35):
                    if o["label"] != "person":
                        continue
                    x1, _y1, x2, _y2 = o["box"]
                    b = pose[2] - math.atan2((x1 + x2) / 2 - (W / 2 - 0.5), fx)
                    off = abs(wrap(b - want))
                    if off < math.radians(50) and (best is None or off < best[0]):
                        best = (off, b)
                if best:
                    self.ex.face(best[1])
                    self.log(f"   person straight ahead now (was {math.degrees(best[0]):.0f} deg from where the map said)")
                    return True
            return False
        finally:
            self.set_tilt(0)

    def approach(self, sight, final_only=False):
        """Drive to the patient seen in `sight`. True when parked in front of them."""
        tx, ty = sight["xy"]
        latest = sight            # the last time the patient's face was seen
        for stage in (("final",) if final_only else ("approach", "final")):
            px, py, _ = self.car.pose()
            d = math.hypot(tx - px, ty - py)
            if stage == "approach" and d > APPROACH_M + 0.3:
                goal = self.spot_near(tx, ty)
                if goal is None:
                    # the map is thin there (far side of the bedroom): accept a wider ring
                    goal = self.spot_near(tx, ty, lo=0.6, hi=2.4, want=1.4)
                if goal is None:
                    # still nothing: drive along the map as near to them as it allows, then go
                    # in on the camera + sonar like the last step
                    self.log("   no spot near the patient on the map: driving as close as the map allows")
                    self.ex.go_to(tx, ty)
                    px, py, _ = self.car.pose()
                    if math.hypot(tx - px, ty - py) > 2.6:
                        self.log("   could not get within 2.6 m of the patient")
                        return False
                    stage = "final"
                    goal = (px, py)
                gx, gy = goal
                self.log(f"   driving to a spot {math.hypot(tx - gx, ty - gy):.1f} m from the patient ({gx:.2f}, {gy:.2f})")
                self.ex.go_to(gx, gy)
                px, py, _ = self.car.pose()
                if math.hypot(gx - px, gy - py) > 0.5:
                    self.log("   could not get there")
                    return False
                # look again from closer: aim better
                self.face_point(tx, ty)
                again = self.look_for_patient(turns=1) or self.sweep_for_patient()
                latest = again
                if again:
                    tx, ty = again["xy"]
                    self.log(f"   patient confirmed at ({tx:.2f}, {ty:.2f})")
                else:
                    # the first sighting was a small, far face: its distance guess is rough. Call
                    # them so they face the car, and measure again from here before going in.
                    again = self.call_and_look("to see the face again from closer") if hasattr(self, "calls") else None
                    latest = again
                    if again:
                        tx, ty = again["xy"]
                        self.log(f"   patient confirmed at ({tx:.2f}, {ty:.2f}) after calling")
                    else:
                        self.log("   did not see the face again from closer: going on with the first guess")
            if stage == "final":
                self.face_point(tx, ty)
                if self.face_still_fresh(latest):
                    # the face was just seen from here: turning to it is enough, no need to
                    # look left and right for the person again
                    aimed = True
                    self.log("   facing the patient's face just seen")
                else:
                    aimed = self.aim_at_person(tx, ty)   # face lost: look round for the person
                    if not aimed:
                        self.face_point(tx, ty)
                time.sleep(0.4)
                ahead = self.car.fresh_sonar_ahead(time.time()) if hasattr(self.car, "fresh_sonar_ahead") else None
                px, py, _ = self.car.pose()
                d = math.hypot(tx - px, ty - py)
                if ahead is not None and ahead < 3.9:
                    go = ahead - HAND_OVER_M                  # the sonar sees the person: trust it
                else:
                    go = d - 0.45
                # never past where the face said they are (the sonar can miss thin legs)
                go = min(go, d - 0.45)
                if ahead is not None and ahead < d - 0.6 and not aimed and not getattr(self, "_rerouted", False):
                    # something (a chair?) stands between the car and the patient: go round it
                    self._rerouted = True
                    self.log(f"   something {ahead:.2f} m ahead, before the patient: finding another side")
                    self.ex.grid.mark_blocked(self.car.pose(), ahead)
                    goal = self.spot_near(tx, ty)
                    if goal is not None:
                        self.ex.go_to(*goal)
                        return self.approach({"xy": (tx, ty)}, final_only=True)
                self.log(f"   final approach: sonar {ahead} m, driving {max(go, 0):.2f} m")
                if go > 0.05:
                    r = self.car.forward(go, SPEED * 0.7)
                    self.ex.drain_sonar()
                    if r.get("result") not in ("done", "obstacle"):
                        self.log(f"   forward result {r.get('result')}")
                return True
        return True

    def spot_near(self, tx, ty, lo=0.9, hi=1.6, want=APPROACH_M, roomy=False):
        """Reachable floor 0.9-1.6 m from the patient with a clear line to them, nearest by path."""
        g = self.ex.grid
        st = g.plan_state()
        _strict, ok = planner.traversable(st, g.res)
        start = planner.free_start(g.cell(*self.car.pose()[:2]), ok)
        if start is None:
            return None
        dist, _ = planner.dijkstra_from(start, ok, cost=planner.clearance_cost(st, g.res))
        room = planner.comfortable(st, g.res) if roomy else None
        best = None
        for (r, c), dd in dist.items():
            if room is not None and not room[r, c]:
                continue
            x, y = g.xy(r, c)
            d = math.hypot(tx - x, ty - y)
            if not (lo <= d <= hi):
                continue
            w = g.first_wall(x, y, math.atan2(ty - y, tx - x), d - 0.3)
            if w is not None:
                continue
            score = dd + 2.0 * abs(d - want) / g.res
            if best is None or score < best[0]:
                best = (score, (x, y))
        return best[1] if best else None

    def spots_around(self, tx, ty, r, n):
        """Up to n reachable spots about r from (tx, ty), on different sides, nearest first."""
        g = self.ex.grid
        st = g.plan_state()
        _strict, ok = planner.traversable(st, g.res)
        start = planner.free_start(g.cell(*self.car.pose()[:2]), ok)
        if start is None:
            return []
        dist, _ = planner.dijkstra_from(start, ok, cost=planner.clearance_cost(st, g.res))
        options = []
        for k in range(36):
            a = 2 * math.pi * (k % 12) / 12
            rr = (r, r + 0.4, r - 0.3)[k // 12]
            cell = g.cell(tx + rr * math.cos(a), ty + rr * math.sin(a))
            if not (4 <= cell[0] < g.n - 4 and 4 <= cell[1] < g.n - 4):
                continue
            c = planner.free_start(cell, ok, search=4)
            if c is None or c not in dist:
                continue
            x, y = g.xy(*c)
            d = math.hypot(tx - x, ty - y)
            if d < 0.9 or g.first_wall(x, y, math.atan2(ty - y, tx - x), d - 0.3) is not None:
                continue
            options.append((dist[c], a, (x, y)))
        options.sort()
        chosen = []
        for _d, a, xy in options:
            if all(abs(wrap(a - b)) >= math.radians(60) for b, _ in chosen):
                chosen.append((a, xy))
            if len(chosen) == n:
                break
        return [xy for _a, xy in chosen]
