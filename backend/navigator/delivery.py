"""Stage 2: take the medicine to the patient and come back.

Ported from the Webots project (stage2/deliver.py), split in three:
``search.py`` (look-outs, faces, band, calling), ``approach.py`` (driving up to
the patient) and this file, which joins them and runs one delivery.

Uses the map from Stage 1. The car:
  1. leaves the dock,
  2. drives to a few look-out points that together see the whole flat,
  3. at each one turns round with the camera tilted up and checks every face against the
     patient's photo (YOLO face + ArcFace),
  4. when the patient is found: drives to about 1.4 m away, looks again to aim better,
     then goes straight in and stops about 35 cm in front of them (sonar),
  5. (the patient takes the cup: the Reminder Agent waits for the cup's weight),
  6. backs off, turns round and goes back to the dock (dock markers).

The navigator calls ``find_patient`` and ``go_back`` as two jobs, so the backend's
agents can wait for the dose in between. ``run_once`` does it all in one go, the
way the Webots test runs did.
"""
import math
import os
import time

from backend.navigator import mapper
from backend.navigator.approach import ApproachMixin
from backend.navigator.band import BandLocator
from backend.navigator.explore import DATA, SPEED, Explorer, wrap
from backend.navigator.search import (
    BAND_SKIP, BAND_SKIP_SURE, MAX_CHECKS, WAIT_S, SearchMixin, load_grid, lookout_points,
)


class Delivery(SearchMixin, ApproachMixin):
    def __init__(self, car, vision, log=print, *, maps_dir=None, out_dir=None, use_band=True):
        self.car, self.v, self.log = car, vision, log
        self.use_band = use_band
        self.out_dir = out_dir or os.path.join(DATA, "deliveries")
        self.band = None
        self.tilt_now = 0.0
        perceive = (lambda img: (vision.depth(img), [])) if hasattr(vision, "depth") else None
        self.ex = Explorer(car, perceive=perceive, log=log, out_dir=os.path.join(self.out_dir, "pictures"))
        maps_dir = maps_dir or os.path.join(DATA, "maps")
        self.ex.grid, src = load_grid(maps_dir)
        self.log(f"map loaded from {src}")
        fx, fy, cx, cy = mapper.intrinsics()
        self.fx, self.fy, self.cx, self.cy = fx, fy, cx, cy
        self.faces_seen = []
        self.looked = []
        self.band_tried = []
        self.found = None
        self.result = {}

    # ---------------------------------------------------- one delivery
    def find_patient(self):
        """Leave the dock, search, and drive up to the patient. Returns the result dict;
        ``result["found"]`` and ``result["parked"]`` say how it went."""
        self.t0 = time.time()
        self.faces_seen = []
        self.unsure, self.rejected, checks = [], [], 0
        self.looked, refilled = [], False
        self._rerouted = False
        self.band = BandLocator(self.ex.grid) if self.use_band else None
        self.band_tried = []
        self.close_tried = []
        self.called, self.calls = [], 0
        q = getattr(self.car, "band", None)
        if q is not None:
            while not q.empty():        # readings from before the patient was moved
                q.get()
        self.log("leaving the dock: forward 0.5 m")
        self.car.forward(0.5, SPEED)
        self.ex.drain_sonar()
        self.ex.grid.add_trail(0.0, 0.0, *self.car.pose()[:2])
        points, cover = lookout_points(self.ex.grid, self.car.pose()[:2])
        self.log(f"{len(points)} look-out points cover {cover}% of the floor")
        found = self.look_for_patient()
        last_look = self.car.pose()[:2]
        i = 0
        while not found:
            self.band_update()
            # a face seen from too far to be sure: go and look at it from closer first
            self.unsure = [c for c in self.unsure if not self.rejected_near(*c["xy"])]
            if BAND_SKIP > 0 and self.band is not None and self.band.ready(6) and self.unsure \
                    and self.band.best()[2] >= BAND_SKIP_SURE:
                keep = []
                for c in self.unsure:
                    m = self.band.mass_near(*c["xy"], r=1.0)
                    if m < BAND_SKIP:
                        self.log(f"   band: skipping the {c.get('kind', 'face')} at ({c['xy'][0]:.2f}, {c['xy'][1]:.2f}), "
                                 f"the band says the patient is not there ({m:.0%})")
                    else:
                        c["band"] = m
                        keep.append(c)
                self.unsure = keep
            if self.unsure and checks < MAX_CHECKS:
                cand = max(self.unsure, key=lambda c: (c.get("band", 0.0), c["width_px"], -c.get("dist_m", 9)))
                self.unsure = [c for c in self.unsure if math.hypot(c["xy"][0] - cand["xy"][0],
                                                                    c["xy"][1] - cand["xy"][1]) >= 0.8]
                checks += 1
                found = self.check_closer(cand)
                last_look = self.car.pose()[:2]
                continue
            self.unsure = []
            found = self.band_call()
            if found:
                break
            if i >= len(points):
                if refilled:
                    break
                # the map has grown while searching: plan look-outs again, away from where it looked
                refilled = True
                more, cover = lookout_points(self.ex.grid, self.car.pose()[:2])
                more = [p for p in more if all(math.hypot(p[0] - a, p[1] - b) > 1.0 for a, b in self.looked)]
                if not more:
                    break
                self.log(f"{len(more)} more look-out points from the updated map")
                points, i = more, 0
            points = self.band_order(points, i)
            x, y = points[i]
            i += 1
            self.log(f"look-out {i} of {len(points)}: going to ({x:.2f}, {y:.2f})")
            if not self.ex.go_to(x, y):
                px, py, _ = self.car.pose()
                if math.hypot(px - last_look[0], py - last_look[1]) < 0.8:
                    self.log("   could not get there: next one")
                    continue
                self.log("   could not get all the way there: looking from here")
            found = self.look_for_patient()
            last_look = self.car.pose()[:2]
        result = {"found": bool(found), "lookouts_used": i, "faces": len(self.faces_seen), "closer_checks": checks,
                  "calls": self.calls,
                  "band": self.band is not None}
        if self.band is not None and self.band.ready(1):
            bx, by, sure = self.band.best()
            result["band_guess"] = [round(bx, 2), round(by, 2), round(sure, 2)]
            tr = self.truth_people()
            if tr and "patient" in tr:
                result["band_guess_off_m"] = round(math.hypot(bx - tr["patient"][0], by - tr["patient"][1]), 2)
            self.log(f"band guess at the end: ({bx:.2f}, {by:.2f}), {sure:.0%} sure, from {self.band.n_spots_used} spots"
                     + (f", {result['band_guess_off_m']} m from the real patient" if "band_guess_off_m" in result else ""))
        if found:
            self.log(f"patient found (similarity {found['similarity']}), about {found['dist_m']} m away")
            ok = self.approach(found)
            tr = self.truth_people()
            result["parked"] = ok
            if tr and "patient" in tr:
                px, py, th = self.car.pose()
                tc = tr["car"]
                pt = tr["patient"]
                gap = math.hypot(pt[0] - tc[0], pt[1] - tc[1])
                aim = math.degrees(wrap(math.atan2(pt[1] - tc[1], pt[0] - tc[0]) - tc[2]))
                result.update({"true_gap_m": round(gap, 2), "aim_off_deg": round(aim, 1)})
                self.log(f"   TRUE: car centre {gap:.2f} m from the patient, pointing {aim:.0f} deg off")
        else:
            self.log("patient NOT found anywhere: going back to the dock")
        result["minutes_to_patient"] = round((time.time() - self.t0) / 60, 1)
        self.found, self.result = found, result
        return result

    def go_back(self):
        """Leave the patient (if parked there) and dock. Returns the result dict with "docked"."""
        if self.found:
            # step back from the patient and turn away before planning the way home
            self.car.forward(-0.3, SPEED)
            self.car.turn(180)
            self.ex.drain_sonar()
            self.found = None
        docked = self.ex.go_home()
        err = getattr(self.ex, "dock_result", {}).get("true_error_cm_deg") if docked else None
        t0 = getattr(self, "t0", time.time())
        self.result.update({"docked": bool(docked), "dock_error": err, "minutes": round((time.time() - t0) / 60, 1)})
        return self.result

    def run_once(self):
        """The whole delivery in one go (Webots test runs): find, wait, go back."""
        self.find_patient()
        if self.found:
            self.log(f"handing over the cup: waiting {WAIT_S} s")
            time.sleep(WAIT_S)
        return self.go_back()
