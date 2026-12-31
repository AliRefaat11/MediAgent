"""The car as the ported navigation code sees it.

``Explorer`` and ``Delivery`` were written against the Webots project's
``CarLink`` (pose, forward, turn, tilt, frame, sonar queue, ...). ``Car`` offers
the same methods on top of a navigator job's ``RobotSession``, so that code runs
unchanged on the backend's bus, against Webots or the real car alike.
"""
from __future__ import annotations

import io
import os
import urllib.request

from backend.navigator import contract as c


def camera_address() -> str:
    """The car's camera: set by ``--camera`` or MEDIAGENT_CAMERA_URL, else the Webots car's."""
    return os.environ.get("MEDIAGENT_CAMERA_URL", "http://localhost:8080").rstrip("/")


class Car:
    def __init__(self, session, camera_url: str | None = None):
        self.session = session
        self.io = session.io
        self.camera_url = (camera_url or camera_address()).rstrip("/")
        self.truth = None        # simulator ground truth, for scoring only; the real car has none

    # sensors -------------------------------------------------------------
    @property
    def sonar(self):
        return self.io.sonar

    @property
    def band(self):
        return self.io.band

    @property
    def sonar_ahead(self):
        return self.io.sonar_ahead

    @property
    def state(self):
        return self.io.state

    def pose(self):
        return self.io.pose()

    def fresh_sonar_ahead(self, since, timeout=1.5):
        return self.io.fresh_sonar_ahead(since, timeout)

    def wait_ready(self, timeout=15):
        return self.io.wait_ready(timeout)

    # moves ---------------------------------------------------------------
    def motion(self, timeout=None, **command):
        command = dict(command)
        cmd = command.pop("cmd")
        return self.session.motion(cmd, timeout=timeout, **command)

    def forward(self, metres, speed=c.SPEED_CAP_MPS):
        return self.session.forward(metres, speed)

    def turn(self, degrees):
        return self.session.turn(degrees)

    def tilt(self, degrees):
        return self.session.tilt(degrees)

    def set_odom(self, x, y, heading_rad):
        return self.session.set_odom(x, y, heading_rad)

    def call_patient(self):
        self.session.call_patient()

    # camera --------------------------------------------------------------
    def _get(self, path, timeout):
        from PIL import Image

        with urllib.request.urlopen(f"{self.camera_url}{path}", timeout=timeout) as reply:
            return Image.open(io.BytesIO(reply.read())).convert("RGB")

    def frame(self):
        return self._get(c.CAMERA_CAPTURE, 5)

    def frame_hi(self):
        """Large still (800 x 600) for reading faces."""
        return self._get(c.CAMERA_CAPTURE_HI, 8)
