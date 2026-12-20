"""A thin simulated car that speaks the motion contract, for tests and demos.

Unlike ``backend.simulator.RobotSim`` (which pretends to drive to the patient
by itself), this car only does what the navigator tells it: it answers every
``robot/motion`` with ``motion_done`` after the time the move would take, and
keeps odometry, a heartbeat and the cup weight. It never decides it has
arrived; the navigator says so.

Test hooks through ``sim/control`` (device "robot"):
``press_button`` (the cup is emptied: ``confirmed`` with method ``weight``),
``block`` / ``unblock`` (an obstacle ahead), ``mute`` / ``unmute`` (stop
answering moves), ``set_battery``, plus the shared heartbeat and power actions.
"""
from __future__ import annotations

import math

from backend.navigator import contract as c
from backend.protocol import (
    CMD_ALERT, CMD_DELIVER, CMD_RETURN, CMD_STOP, EV_CONFIRMED, EV_DOCKED, ROBOT, ROBOT_COMMAND,
)
from backend.simulator import _Device

TURN_DEG_PER_S = 90.0


class FakeCar(_Device):
    source = ROBOT
    state_topic = c.ROBOT_STATE

    def __init__(self, bus, clock, *, battery: float = 90.0, cup_g: float = 0.5,
                 code: str = c.EXPECTED_CAR_CODE):
        super().__init__(bus, clock)
        self.state = "IDLE"
        self.battery = float(battery)
        self.code = code
        self.cup_g = cup_g
        self.dose_id = None
        self.x = self.y = self.heading = 0.0
        self.tilt_deg = 0.0
        self.motion = None        # {"id", "cmd", "until", "amount"}
        self.blocked = False
        self.muted = False
        self.alert_on = False
        self.calls = 0
        self.idle_at = None
        self.received: list[dict] = []   # every robot/motion seen, for tests
        bus.subscribe(ROBOT_COMMAND, self.on_command)
        bus.subscribe(c.ROBOT_MOTION, self.on_motion)
        bus.subscribe(c.ROBOT_ALERT, self.on_alert)

    # ------------------------------------------------------------ commands

    def on_command(self, message):
        if not self.powered:
            return
        action = message.get("action")
        if message.get("dose_id") is not None:
            self.dose_id = message["dose_id"]
        if action == CMD_DELIVER and self.state in ("IDLE", "CHARGING"):
            self._set_state("DELIVERING")
        elif action == CMD_RETURN and self.state in ("DELIVERING", "WAITING_CONFIRM"):
            self._set_state("RETURNING")
        elif action == CMD_STOP:
            self._finish(c.RESULT_STOPPED)
            self._set_state("IDLE")
        elif action == CMD_ALERT:
            self.alert_on = bool(message.get("on"))

    def on_alert(self, message):
        if self.powered and message.get("kind") == c.ALERT_CALL_PATIENT:
            self.calls += 1

    def on_motion(self, message):
        if not self.powered:
            return
        self.received.append(message)
        if self.muted:
            return
        cmd, motion_id = message.get("cmd"), message.get("id")
        now = self.clock.now()
        if cmd == "stop":
            self._finish(c.RESULT_STOPPED)
            return
        if cmd in ("reset_odom", "set_odom", "scanner", "camera_tilt"):
            extra = {}
            if cmd == "reset_odom":
                self.x = self.y = self.heading = 0.0
                if self.state == "RETURNING":
                    self._event(EV_DOCKED)
                    self._set_state("CHARGING")
                    self.idle_at = now + 3
            elif cmd == "set_odom":
                self.x, self.y = float(message["x"]), float(message["y"])
                self.heading = math.radians(float(message["heading_deg"]))
            elif cmd == "camera_tilt":
                self.tilt_deg = max(-30.0, min(45.0, float(message["angle_deg"])))
                extra["angle_deg"] = self.tilt_deg
            self._event(c.EV_MOTION_DONE, id=motion_id, cmd=cmd, result=c.RESULT_DONE, **extra)
            self._odom()
            return
        if self.motion is not None:
            self._finish(c.RESULT_REPLACED)
        if cmd == "forward":
            amount = float(message["distance_m"])
            speed = min(abs(float(message.get("speed", c.SPEED_CAP_MPS))), c.SPEED_CAP_MPS)
            duration = abs(amount) / speed if speed else 0.0
        elif cmd == "turn":
            amount = float(message["angle_deg"])
            duration = abs(amount) / TURN_DEG_PER_S
        elif cmd == "velocity":
            amount = 0.0
            duration = float(message.get("duration_s", 1.0))
        else:
            return
        if cmd == "forward" and amount > 0 and self.blocked:
            self._event(c.EV_MOTION_DONE, id=motion_id, cmd=cmd, result=c.RESULT_OBSTACLE,
                        travelled_m=0.0, ahead_m=0.15)
            return
        self.motion = {"id": motion_id, "cmd": cmd, "amount": amount, "until": now + duration}

    # ---------------------------------------------------- simulated hardware

    def on_sim_action(self, action, message):
        if action == "press_button" and self.state in ("DELIVERING", "WAITING_CONFIRM"):
            self.cup_g = 0.0
            self._event(EV_CONFIRMED, method=c.CONFIRM_WEIGHT)
        elif action == "block":
            self.blocked = True
        elif action == "unblock":
            self.blocked = False
        elif action == "mute":
            self.muted = True
        elif action == "unmute":
            self.muted = False
        elif action == "set_battery":
            self.battery = float(message.get("value", self.battery))

    # ---------------------------------------------------------------- tick

    def tick(self, now):
        if not self.powered:
            return
        if self.motion is not None and now >= self.motion["until"]:
            self._finish(c.RESULT_DONE)
        if self.state == "CHARGING" and self.idle_at is not None and now >= self.idle_at:
            self._set_state("IDLE")
            self.idle_at = None
            self.dose_id = None
        self._heartbeat(now, {
            "state": self.state, "battery": round(self.battery, 1), "moving": self.motion is not None,
            "code": self.code, "cup_g": self.cup_g, "tilt_deg": self.tilt_deg,
        })

    # ------------------------------------------------------------- helpers

    def _finish(self, result):
        m, self.motion = self.motion, None
        if m is None:
            return
        info = {"id": m["id"], "cmd": m["cmd"], "result": result}
        if m["cmd"] == "forward":
            info["travelled_m"] = abs(m["amount"]) if result == c.RESULT_DONE else 0.0
            if result == c.RESULT_DONE:
                self.x += m["amount"] * math.cos(self.heading)
                self.y += m["amount"] * math.sin(self.heading)
        elif m["cmd"] == "turn":
            info["turned_deg"] = m["amount"] if result == c.RESULT_DONE else 0.0
            if result == c.RESULT_DONE:
                self.heading += math.radians(m["amount"])
        self._event(c.EV_MOTION_DONE, **info)
        self._odom()

    def _odom(self):
        self.out.send(c.ROBOT_ODOM, {"x": round(self.x, 4), "y": round(self.y, 4),
                                     "heading_deg": round(math.degrees(self.heading), 1)}, self.dose_id)

    def _event(self, event, **extra):
        self.out.send(c.ROBOT_EVENT, {"event": event, **extra}, self.dose_id)

    def _set_state(self, state):
        self.state = state
        self.last_heartbeat = None  # publish the change at once
