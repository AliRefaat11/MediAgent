"""Mapping with the real ESP32 car.

The mapping run (``Explorer``) already looks around by turning the whole car and stopping for
each picture, so a sonar that is fixed forward is enough. What differs from the Webots car:

* its sizes: ``MEASURED`` below, taken with a ruler;
* its camera is slow over Wi-Fi and sometimes sends a broken picture: ``RealCar.frame`` retries;
* it reports problems the Webots car never has (stuck wheels, a dead sensor): ``CarFault`` ends
  the run and the caregiver page says why;
* it never reverses to the dock blind: only when it has seen the dock papers.

Finding the patient by face is not ready for this car, so ``RealCarPlan`` still delivers along
the short fixed route of ``SkeletonPlan``.
"""
from __future__ import annotations

import importlib.util
import io
import time
import urllib.request

from backend.navigator import contract as c
from backend.navigator.car import Car
from backend.navigator.navigator import SkeletonPlan
from backend.navigator.plan import DeliveryPlan
from backend.navigator.robot_io import Cancelled

# Measure these on the car and change them. "Axle" = the middle between the two driven rear
# wheels: the point the car turns around. All in metres.
MEASURED = {
    "camera_height_m": 0.16,       # floor to the middle of the lens, camera level
    "camera_forward_m": 0.11,      # axle to the lens, positive = in front of the axle
    "camera_hfov_deg": 60.0,       # how wide the picture is (normal ESP32-CAM lens: about 60)
    "sonar_forward_m": 0.12,       # axle to the front of the distance sensor
    "reach_m": 0.18,               # axle to the farthest corner of the car
}

CAMERA_TRIES = 4
CAMERA_TIMEOUT_S = 8
SETTLE_S = 0.5              # extra wait before a picture, so it does not show the last movement
PICTURE = (320, 240)
VISION_PACKAGES = ("torch", "transformers", "ultralytics")

# what the car answers -> why the run ends
FAULTS = {
    "sensor_fault": c.CAR_SENSOR_FAULT,
    "program_hung": c.CAR_SENSOR_FAULT,
    "connection_lost": c.MOTION_TIMEOUT,
    "emergency_stop": c.CAR_STOPPED,
}


class CarFault(Exception):
    """The run cannot go on; ``reason`` is what the caregiver page explains."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def apply_measurements(measured=None):
    """Use the real car's sizes in the mapping code. This process then drives only that car."""
    import math

    from backend.navigator import mapper, planner

    m = {**MEASURED, **(measured or {})}
    mapper.CAMERA.update(height_m=m["camera_height_m"], forward_m=m["camera_forward_m"],
                         hfov_rad=math.radians(m["camera_hfov_deg"]))
    mapper.SONAR["forward_m"] = m["sonar_forward_m"]
    planner.ROBOT_RADIUS = m["reach_m"] + 0.02


class RealCar(Car):
    """The same methods as ``Car``, with the real car's own answers and camera."""

    def _checked(self, reply):
        result = reply.get("result")
        if result in FAULTS:
            raise CarFault(FAULTS[result])
        if result == c.RESULT_TIMEOUT and reply.get("event") != c.EV_MOTION_DONE:
            raise CarFault(c.MOTION_TIMEOUT)          # the car itself did not answer
        return reply

    def forward(self, metres, speed=c.SPEED_CAP_MPS):
        reply = self._checked(super().forward(metres, speed))
        result = reply.get("result")
        if result not in ("stuck", "tilted"):
            return reply
        if metres < 0:                                # it could not even back out: a person must help
            raise CarFault(c.CAR_TILTED if result == "tilted" else c.CAR_STUCK)
        if result == "stuck":
            self.forward(-0.15, speed)
            return {**reply, "result": c.RESULT_OBSTACLE, "ahead_m": 0.15}
        # the mapping run backs out by itself after this one
        return {**reply, "result": c.RESULT_OBSTACLE, "reason": "tilted", "ahead_m": 0.05}

    def turn(self, degrees):
        reply = self._checked(super().turn(degrees))
        if reply.get("result") in ("stuck", "tilted"):
            self.forward(-0.10)                       # free the front, then try once more
            reply = self._checked(super().turn(degrees))
            if reply.get("result") in ("stuck", "tilted"):
                raise CarFault(c.CAR_TILTED if reply["result"] == "tilted" else c.CAR_STUCK)
        return reply

    def _picture(self, path):
        from PIL import Image

        with urllib.request.urlopen(f"{self.camera_url}{path}", timeout=CAMERA_TIMEOUT_S) as reply:
            return Image.open(io.BytesIO(reply.read())).convert("RGB")    # raises if it is cut short

    def _wait(self, seconds):
        if self.session.cancel.wait(seconds):
            raise Cancelled("camera")

    def frame(self):
        self._wait(SETTLE_S)
        for attempt in range(CAMERA_TRIES):
            try:
                image = self._picture(c.CAMERA_CAPTURE)
                return image if image.size == PICTURE else image.resize(PICTURE)
            except (OSError, ValueError):             # no answer, or a broken picture
                self._wait(0.5 * (attempt + 1))
        raise CarFault(c.CAMERA_OFFLINE)

    def frame_hi(self):
        """The ESP32-CAM has one picture size."""
        return self.frame()


class RealCarPlan(DeliveryPlan):
    maps_real_car = True
    blind_dock = False

    def __init__(self, *, route=None, measured=None, make_car=RealCar, **options):
        super().__init__(make_car=make_car, **options)
        self.fixed = route or SkeletonPlan()
        self.measured = measured

    # deliveries: the fixed route
    def find_patient(self, session):
        return self.fixed.find_patient(session)

    def go_home(self, session):
        return self.fixed.go_home(session)

    def mapping_blocker(self):
        """Why mapping cannot work on this laptop, or None."""
        if self.make_vision.__name__ != "_default_vision":
            return None
        missing = [name for name in VISION_PACKAGES if importlib.util.find_spec(name) is None]
        if missing:
            return f"This Python cannot map: it is missing {', '.join(missing)}. Start the backend with the other Python."
        return None

    def map_home(self, session):
        apply_measurements(self.measured)
        try:
            return super().map_home(session)
        except CarFault as fault:
            self.log(f"mapping ended early: {fault.reason}")
            session.io.send_motion("stop")
            return {"event": c.NAV_FAILED, "reason": fault.reason}

    def _before_mapping(self, car, vision):
        """Load the models and check the camera while the car is still on its dock."""
        t0 = time.time()
        image = car.frame()
        vision.depth(image)
        vision.objects(image)
        self.log(f"camera and vision models ready in {time.time() - t0:.0f} s")

    def _wrong_code(self, session):
        code = str((session.io.state or {}).get("code") or "")
        if self.check_code and not code.startswith(c.REAL_CAR_PREFIX):
            self.log(f"this is not the real car (code {code or 'unknown'})")
            return {"event": c.NAV_FAILED, "reason": c.CAR_CODE_MISMATCH}
        return None
