"""The one place where the laptop sends moves to the car and waits for them.

``RobotIO`` lives on the main loop's bus. Its subscriptions run on the main
thread (inside ``bus.pump()``); navigation jobs run on a worker thread and
block in ``motion()`` until the car's ``motion_done`` arrives. Publishing from
the worker is safe because both bus types only queue the message.
"""
from __future__ import annotations

import math
import queue
import threading
import time
import uuid

from backend.core import Endpoint
from backend.navigator import contract as c

NAVIGATOR = "navigator"   # message source


class Cancelled(Exception):
    """The job was cancelled (a newer job or a stop) while waiting for the car."""


class RobotIO:
    def __init__(self, bus, clock, *, motion_timeout: float = c.MOTION_TIMEOUT_S,
                 poll_s: float = 0.02):
        self.out = Endpoint(bus, clock, NAVIGATOR)
        self.motion_timeout = motion_timeout
        self.poll_s = poll_s
        self._lock = threading.Condition()
        self._done: dict[str, dict] = {}
        self.odom = None         # (x, y, heading_rad)
        self.state = None        # last robot/state payload
        self.dose_id = None      # stamped on every message the navigator sends
        self.sonar = queue.Queue()   # (angle rad, metres, pose at that time)
        self.band = queue.Queue()    # (rssi dBm, pose at that time)
        self.sonar_ahead = None      # last straight-ahead reading (m) and its wall time
        self.sonar_ahead_t = 0.0
        bus.subscribe(c.ROBOT_EVENT, self._on_event)
        bus.subscribe(c.ROBOT_ODOM, self._on_odom)
        bus.subscribe(c.ROBOT_STATE, self._on_state)
        bus.subscribe(c.ROBOT_SONAR, self._on_sonar)
        bus.subscribe(c.ROBOT_BAND, self._on_band)

    # ------------------------------------------------ main thread (bus pump)

    def _on_event(self, message):
        if message.get("event") != c.EV_MOTION_DONE:
            return
        with self._lock:
            self._done[str(message.get("id"))] = message
            self._lock.notify_all()

    def _on_odom(self, message):
        try:
            pose = (float(message["x"]), float(message["y"]), math.radians(float(message["heading_deg"])))
        except (KeyError, TypeError, ValueError):
            return
        with self._lock:
            self.odom = pose

    def _on_state(self, message):
        with self._lock:
            self.state = message

    def _on_sonar(self, message):
        try:
            angle_deg, metres = float(message["angle_deg"]), float(message["cm"]) / 100.0
        except (KeyError, TypeError, ValueError):
            return
        with self._lock:
            pose = self.odom
            if pose is None:
                return
            if abs(angle_deg) < 1:
                self.sonar_ahead, self.sonar_ahead_t = metres, time.time()
        self.sonar.put((math.radians(angle_deg), metres, pose))

    def _on_band(self, message):
        with self._lock:
            pose = self.odom
        if pose is not None and "rssi" in message:
            try:
                self.band.put((float(message["rssi"]), pose))
            except (TypeError, ValueError):
                pass

    def fresh_sonar_ahead(self, since, timeout=1.5):
        """The first straight-ahead sonar reading taken after wall time ``since``, or None."""
        limit = time.time() + timeout
        with self._lock:
            while time.time() < limit:
                if self.sonar_ahead_t > since + 0.05:
                    return self.sonar_ahead
                self._lock.wait(self.poll_s)
        return None

    def wait_ready(self, timeout=15):
        """True once the car has sent its position and a heartbeat that is not OFFLINE."""
        limit = time.monotonic() + timeout
        with self._lock:
            while time.monotonic() < limit:
                if self.odom and self.state and self.state.get("state") != "OFFLINE":
                    return True
                self._lock.wait(self.poll_s)
        return False

    # ------------------------------------------------------ worker thread

    def send_motion(self, cmd: str, **fields) -> str:
        """Publish one robot/motion command without waiting; returns its id."""
        motion_id = uuid.uuid4().hex[:8]
        message = {"id": motion_id, "cmd": cmd, **fields}
        problems = c.check_motion(message)
        if problems:
            raise ValueError(f"bad {cmd} command: {', '.join(problems)}")
        self.out.send(c.ROBOT_MOTION, message, self.dose_id)
        return motion_id

    def motion(self, cmd: str, *, timeout: float | None = None, cancel=None, **fields) -> dict:
        """Send a command and wait for its motion_done.

        On timeout the car is told to stop and ``{"result": "timeout"}`` is
        returned. If ``cancel`` (a threading.Event) is set while waiting, the
        car is told to stop and ``Cancelled`` is raised.
        """
        motion_id = self.send_motion(cmd, **fields)
        limit = time.monotonic() + (self.motion_timeout if timeout is None else timeout)
        with self._lock:
            while motion_id not in self._done:
                if cancel is not None and cancel.is_set():
                    break
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    break
                self._lock.wait(min(self.poll_s, remaining))
            reply = self._done.pop(motion_id, None)
        if reply is not None:
            return reply
        self.send_motion("stop")
        if cancel is not None and cancel.is_set():
            raise Cancelled(cmd)
        return {"id": motion_id, "cmd": cmd, "result": c.RESULT_TIMEOUT}

    @property
    def is_real_car(self) -> bool:
        with self._lock:
            code = (self.state or {}).get("code")
        return str(code or "").startswith(c.REAL_CAR_PREFIX)

    def report(self, event: str) -> None:
        """Tell the ESP32 car it has arrived or docked: it cannot know by itself."""
        if self.is_real_car:
            self.send_motion("report", event=event)

    def call_patient(self, seconds: float = 3) -> None:
        if self.is_real_car:
            self.send_motion("call_patient")
            return
        self.out.send(c.ROBOT_ALERT, {"kind": c.ALERT_CALL_PATIENT, "seconds": seconds}, self.dose_id)

    def pose(self):
        with self._lock:
            return self.odom


class RobotSession:
    """What a navigation job uses: RobotIO bound to the job's cancel flag."""

    def __init__(self, io: RobotIO, cancel: threading.Event):
        self.io = io
        self.cancel = cancel

    def motion(self, cmd, timeout=None, **fields):
        if self.cancel.is_set():
            raise Cancelled(cmd)
        return self.io.motion(cmd, timeout=timeout, cancel=self.cancel, **fields)

    def forward(self, metres, speed=c.SPEED_CAP_MPS):
        return self.motion("forward", distance_m=round(metres, 3), speed=speed)

    def turn(self, degrees):
        return self.motion("turn", angle_deg=round(degrees, 1))

    def tilt(self, degrees):
        return self.motion("camera_tilt", timeout=c.TILT_TIMEOUT_S, angle_deg=round(degrees, 1))

    def reset_odom(self):
        return self.motion("reset_odom")

    def set_odom(self, x, y, heading_rad):
        return self.motion("set_odom", x=x, y=y, heading_deg=math.degrees(heading_rad))

    def call_patient(self, seconds=3):
        self.io.call_patient(seconds)

    def pose(self):
        return self.io.pose()
