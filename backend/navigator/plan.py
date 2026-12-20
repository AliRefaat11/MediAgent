"""DeliveryPlan: the real search, plugged into the navigator.

The navigator runs two jobs per dose: ``find_patient`` (leave the dock, search
the flat, drive up to the patient) and ``go_home`` (leave the patient and
reverse into the dock). Between the two the agents wait for the cup's weight.

Both jobs share one ``Delivery`` (and so one map and one ``Explorer``), because
going home needs to know where the search left the car. Each job brings its own
``RobotSession`` (its own cancel flag), so the ``Car`` adapter is pointed at the
new session at the start of every job.

The vision models are loaded on the first delivery, not at start-up, because
loading them takes a while and needs torch.
"""
from __future__ import annotations

import threading

from backend.navigator import contract as c
from backend.navigator.car import Car


def _default_vision():
    from backend.navigator.vision_core import Vision

    return Vision()


class DeliveryPlan:
    def __init__(self, *, make_car=Car, make_vision=_default_vision, maps_dir=None,
                 out_dir=None, use_band=True, log=print, check_code=True):
        self.make_car = make_car
        self.make_vision = make_vision
        self.maps_dir, self.out_dir = maps_dir, out_dir
        self.use_band = use_band
        self.log = log
        self.check_code = check_code
        self.car = None
        self.vision = None
        self.delivery = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ the jobs
    def find_patient(self, session) -> dict:
        wrong = self._wrong_code(session)
        if wrong:
            return wrong
        d = self._delivery(session, fresh=True)
        result = d.find_patient()
        if not result.get("found"):
            return {"event": c.NAV_NOT_FOUND, "summary": result}
        return {"event": c.NAV_ARRIVED, "parked": bool(result.get("parked")), "summary": result}

    def go_home(self, session) -> dict:
        d = self._delivery(session, fresh=False)
        result = d.go_back()
        if not result.get("docked"):
            return {"event": c.NAV_FAILED, "reason": c.DOCK_FAILED, "summary": result}
        session.reset_odom()          # tells the car it is on the dock
        return {"event": c.NAV_DOCKED, "summary": result}

    # ------------------------------------------------------------ helpers
    def _wrong_code(self, session):
        if not self.check_code:
            return None
        code = (getattr(session.io, "state", None) or {}).get("code")
        if code is not None and code != c.EXPECTED_CAR_CODE:
            self.log(f"the car runs code {code}, the laptop expects {c.EXPECTED_CAR_CODE}")
            return {"event": c.NAV_FAILED, "reason": c.CAR_CODE_MISMATCH}
        return None

    def _delivery(self, session, *, fresh):
        from backend.navigator.delivery import Delivery

        with self._lock:
            if self.car is None:
                self.car = self.make_car(session)
            else:
                self.car.session = session
                self.car.io = session.io
            if self.delivery is None or fresh:
                if self.vision is None:
                    self.vision = self.make_vision()
                self.delivery = Delivery(self.car, self.vision, self.log, maps_dir=self.maps_dir,
                                         out_dir=self.out_dir, use_band=self.use_band)
            return self.delivery
