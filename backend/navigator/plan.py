"""DeliveryPlan: the real mapping and search, plugged into the navigator.

The navigator runs two jobs per dose: ``find_patient`` (leave the dock, search
the flat, drive up to the patient) and ``go_home`` (leave the patient and
reverse into the dock). Between the two the agents wait for the cup's weight.
A third job, ``map_home``, drives round the empty flat once and saves the map
the search needs (Stage 1).

Both delivery jobs share one ``Delivery`` (and so one map and one
``Explorer``), because going home needs to know where the search left the car.
Each job brings its own ``RobotSession`` (its own cancel flag), so the ``Car``
adapter is pointed at the new session at the start of every job.

The vision models are loaded on the first job, not at start-up, because loading
them takes a while and needs torch. The patient's face is learnt from the
photos in ``patient_photos`` (files or folders) if given, otherwise from the
photos the caregiver uploaded on the dashboard's Patient Profile tab (read from
the database, main photo first). Before every delivery the plan checks whether
the photos changed and learns the face again if they did.
"""
from __future__ import annotations

import glob
import os
import sqlite3
import threading
import time
from contextlib import closing

from backend.navigator import contract as c
from backend.navigator.car import Car

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
DEFAULT_DB = os.path.join(ROOT, "data", "mediagent.db")
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".webp")


def _default_vision():
    from backend.navigator.vision_core import Vision

    return Vision()


def dashboard_photo_files(db_path):
    """The patient photos uploaded on the dashboard, main photo first."""
    if not db_path or not os.path.exists(db_path):
        return []
    uri = "file:" + os.path.abspath(db_path).replace("\\", "/") + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
            rows = conn.execute(
                "SELECT url FROM patient_photos ORDER BY is_primary DESC, id ASC").fetchall()
    except sqlite3.Error:
        return []                 # no patient_photos table yet: no photo uploaded
    files = []
    for (url,) in rows:
        if url and url.startswith("/static/"):
            path = os.path.join(ROOT, "dashboard", *url.lstrip("/").split("/"))
            if os.path.isfile(path):
                files.append(path)
    return files


def photo_files(paths):
    files = []
    for path in paths:
        if os.path.isdir(path):
            files += sorted(f for f in glob.glob(os.path.join(path, "*"))
                            if f.lower().endswith(PHOTO_TYPES))
        elif os.path.isfile(path):
            files.append(path)
    return files


class DeliveryPlan:
    blind_dock = True         # see Explorer

    def __init__(self, *, make_car=Car, make_vision=_default_vision, maps_dir=None,
                 out_dir=None, patient_photos=None, db_path=DEFAULT_DB, use_band=True, log=print,
                 check_code=True, map_stops=40, map_minutes=60):
        self.make_car = make_car
        self.make_vision = make_vision
        self.maps_dir = maps_dir or os.environ.get("MEDIAGENT_MAPS")
        self.out_dir = out_dir
        env = os.environ.get("MEDIAGENT_PATIENT_PHOTOS")
        self.patient_photos = patient_photos or (env.split(os.pathsep) if env else None)
        self.db_path = db_path
        self.enrolled_from = None     # (path, modified time) of the photos last learnt
        self.use_band = use_band
        self.log = log
        self.check_code = check_code
        self.map_stops, self.map_minutes = map_stops, map_minutes
        self.car = None
        self.vision = None
        self.enrolled = 0
        self.delivery = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ the jobs
    def find_patient(self, session) -> dict:
        wrong = self._wrong_code(session)
        if wrong:
            return wrong
        car = self._car(session)
        if self._vision(need_patient=True) is None:
            return {"event": c.NAV_FAILED, "reason": c.NO_PATIENT_PHOTO}
        session.reset_odom()          # leaving from the dock: a known position
        car.tilt(0)
        d = self._new_delivery()
        result = d.find_patient()
        if not result.get("found"):
            return {"event": c.NAV_NOT_FOUND, "summary": dict(result)}
        return {"event": c.NAV_ARRIVED, "parked": bool(result.get("parked")), "summary": dict(result)}

    def go_home(self, session) -> dict:
        self._car(session)
        with self._lock:
            d = self.delivery
        if d is None:
            if self._vision(need_patient=False) is None:
                return {"event": c.NAV_FAILED, "reason": c.NAVIGATOR_ERROR}
            d = self._new_delivery()
        result = d.go_back()
        if not result.get("docked"):
            return {"event": c.NAV_FAILED, "reason": c.DOCK_FAILED, "summary": dict(result)}
        session.reset_odom()          # tells the car it is on the dock
        return {"event": c.NAV_DOCKED, "summary": dict(result)}

    def map_home(self, session) -> dict:
        """Stage 1: explore the flat from the dock, save the map, and dock again."""
        from backend.navigator import mapper
        from backend.navigator.explore import DATA, Explorer

        if not session.io.wait_ready(30):
            return {"event": c.NAV_FAILED, "reason": c.MOTION_TIMEOUT}
        wrong = self._wrong_code(session)
        if wrong:
            return wrong
        car = self._car(session)
        v = self._vision(need_patient=False)
        session.reset_odom()
        car.tilt(-mapper.CAMERA["pitch_deg"])           # map pictures look slightly down
        self._before_mapping(car, v)
        out_dir = self.maps_dir or os.path.join(DATA, "maps")
        ex = Explorer(car, lambda img: (v.depth(img), v.objects(img)), log=self.log,
                      out_dir=out_dir, detect=lambda img: v.objects(img, conf=0.3),
                      blind_dock=self.blind_dock)
        t0 = time.time()
        summary = ex.run(self.map_stops, self.map_minutes)
        docked = ex.go_home()
        if docked:
            session.reset_odom()
        self.log(f"mapping done in {(time.time() - t0) / 60:.1f} min, maps in {out_dir}")
        with self._lock:
            self.delivery = None      # the next delivery loads the new map
        return {"event": c.NAV_MAPPED, "docked": bool(docked), "maps_dir": out_dir,
                "summary": summary if isinstance(summary, dict) else str(summary)}

    def _before_mapping(self, car, vision):
        """A last check before the car leaves the dock (see ``RealCarPlan``)."""

    # ------------------------------------------------------------ helpers
    def _wrong_code(self, session):
        if not self.check_code:
            return None
        code = (getattr(session.io, "state", None) or {}).get("code")
        if str(code or "").startswith(c.REAL_CAR_PREFIX):
            self.log(f"the real car ({code}) cannot run the map-and-face search yet: its sonar is fixed. "
                     "Start with --real-car instead: it maps the home and delivers along the fixed route")
            return {"event": c.NAV_FAILED, "reason": c.CAR_CODE_MISMATCH}
        if code is not None and code != c.EXPECTED_CAR_CODE:
            self.log(f"the car runs code {code}, the laptop expects {c.EXPECTED_CAR_CODE}: "
                     "in Webots click File > Reload World and press play")
            return {"event": c.NAV_FAILED, "reason": c.CAR_CODE_MISMATCH}
        return None

    def _car(self, session):
        with self._lock:
            if self.car is None:
                self.car = self.make_car(session)
            else:
                self.car.session = session
                self.car.io = session.io
            return self.car

    def _vision(self, *, need_patient):
        """The vision models, loaded once; None if the patient's face is needed and missing."""
        with self._lock:
            first = self.vision is None
            if first:
                self.vision = self.make_vision()
            if not hasattr(self.vision, "enroll"):
                self.enrolled = 1         # test vision that knows the patient already
            else:
                files = self.photo_files()
                stamp = tuple((f, os.path.getmtime(f)) for f in files)
                if stamp != self.enrolled_from:     # first time, or the caregiver changed the photos
                    from PIL import Image

                    self.enrolled = self.vision.enroll([Image.open(f).convert("RGB") for f in files])
                    self.enrolled_from = stamp
                    self.log(f"patient face learnt from {self.enrolled} of {len(files)} photos")
            if need_patient and not self.enrolled:
                self.log("no usable photo of the patient's face: add a clear photo of their face "
                         "on the dashboard's Patient Profile tab")
                return None
            return self.vision

    def photo_files(self):
        if self.patient_photos:
            return photo_files(self.patient_photos)
        return dashboard_photo_files(self.db_path)

    def _new_delivery(self):
        from backend.navigator.delivery import Delivery

        with self._lock:
            self.delivery = Delivery(self.car, self.vision, self.log, maps_dir=self.maps_dir,
                                     out_dir=self.out_dir, use_band=self.use_band)
            return self.delivery
