"""Robot message contract: what the laptop and the car firmware send each other.

This file is the single source of truth for the car side of the protocol. The
human-readable version for firmware writers is ``docs/robot-firmware-contract.md``;
keep the two in step.

Two layers share the robot topics:

* **Intent** (``backend/protocol.py``): the agents send ``deliver``, ``return``,
  ``alert`` and ``stop`` on ``robot/command`` and read ``robot/event`` and
  ``robot/state``. Unchanged by this file.
* **Motion** (this file): only the navigator sends low-level moves on
  ``robot/motion`` and reads odometry, sonar and the band signal. No agent
  uses these topics.

Every message uses the v1 envelope from ``backend/protocol.py``
(``v``, ``msg_id``, ``ts``, ``source``, ``dose_id``).

Values listed in ``PENDING`` are placeholders that the team has not agreed yet.
"""
from __future__ import annotations

from backend import protocol as p
from backend.protocol import PREFIX, TopicSpec

# ------------------------------------------------------------------ topics

# Existing intent-layer topics, re-exported so firmware code has one list.
ROBOT_COMMAND = p.ROBOT_COMMAND    # laptop -> car: deliver / return / alert / stop
ROBOT_EVENT = p.ROBOT_EVENT        # car -> laptop: events, including motion_done
ROBOT_STATE = p.ROBOT_STATE        # car -> laptop: heartbeat, retained, Last Will OFFLINE

# Motion-layer topics (gaps G1, G2, G6, G7 of the migration plan).
ROBOT_MOTION = PREFIX + "robot/motion"   # navigator -> car: low-level moves
ROBOT_ODOM = PREFIX + "robot/odom"       # car -> navigator: x, y, heading_deg
ROBOT_SONAR = PREFIX + "robot/sonar"     # car -> navigator: angle_deg, cm
ROBOT_BAND = PREFIX + "robot/band"       # car -> navigator: rssi of the patient band
ROBOT_ALERT = PREFIX + "robot/alert"     # navigator -> car: call the patient

# Laptop only: the navigator reports to the Delivery Agent. The car never sees it.
NAVIGATOR_EVENT = PREFIX + "navigator/event"

TOPICS: dict[str, TopicSpec] = {
    ROBOT_MOTION: TopicSpec(1),
    ROBOT_ODOM: TopicSpec(0),
    ROBOT_SONAR: TopicSpec(0),
    ROBOT_BAND: TopicSpec(0),
    ROBOT_ALERT: TopicSpec(1),
    NAVIGATOR_EVENT: TopicSpec(1),
}

# navigator/event "event" values
NAV_ARRIVED = "arrived"        # parked next to the patient
NAV_NOT_FOUND = "not_found"    # searched everywhere, no patient
NAV_DOCKED = "docked"          # back on the dock
NAV_FAILED = "failed"          # could not carry on; carries "reason"
NAV_MAPPED = "mapped"          # a mapping run (Stage 1) finished; carries "summary"
NAV_EVENTS = (NAV_ARRIVED, NAV_NOT_FOUND, NAV_DOCKED, NAV_FAILED, NAV_MAPPED)

# ---------------------------------------------------------- robot/motion

# Each command: required fields -> (type, min, max). Every command also
# carries "id" (a short string); the car echoes it in motion_done.
MOTION_COMMANDS: dict[str, dict[str, tuple[type, float | None, float | None]]] = {
    "forward": {"distance_m": (float, -3.0, 3.0)},       # negative = reverse; optional "speed"
    "turn": {"angle_deg": (float, -360.0, 360.0)},      # positive = left (counter-clockwise)
    "velocity": {"v": (float, -0.15, 0.15), "w": (float, -2.0, 2.0),
                 "duration_s": (float, 0.0, 5.0)},
    "stop": {},
    "reset_odom": {},
    "set_odom": {"x": (float, None, None), "y": (float, None, None),
                 "heading_deg": (float, -360.0, 360.0)},
    "camera_tilt": {"angle_deg": (float, -30.0, 45.0)},  # 0 = level, positive = up
    "call_patient": {},                                  # real car only: beep
    "report": {},                                        # real car only: "event" arrived | docked
    "scanner": {},                                       # optional "angle_deg" -90..90; none = sweep
}
OPTIONAL_FIELDS = {
    "forward": {"speed": (float, 0.0, 0.15)},
    "scanner": {"angle_deg": (float, -90.0, 90.0)},
}

# motion_done "result" values (robot/event, event = "motion_done")
RESULT_DONE = "done"            # finished as asked
RESULT_OBSTACLE = "obstacle"    # stopped by the car's own safety layer
RESULT_STOPPED = "stopped"      # a stop command (or robot/command stop) ended it
RESULT_REPLACED = "replaced"    # a newer motion command took over
RESULT_TIMEOUT = "timeout"      # set by the laptop only, never sent by the car
MOTION_RESULTS = (RESULT_DONE, RESULT_OBSTACLE, RESULT_STOPPED, RESULT_REPLACED, RESULT_TIMEOUT)

# Extra fields the car adds to motion_done
#   forward: travelled_m; turn: turned_deg; camera_tilt: angle_deg (after clamping)
#   obstacle: ahead_m, and left_m / right_m, or reason "tilted" with tilt_deg

# ------------------------------------------------------------ robot/event

EV_MOTION_DONE = "motion_done"   # id, cmd, result (+ fields above)
EV_DOSE_IN_CUP = "dose_in_cup"   # grams: the cup's load cell saw the pill arrive
# p.EV_CONFIRMED gains two methods (gap G4): "weight" (load cell) and "cup" (infrared, real car)
CONFIRM_BUTTON, CONFIRM_LID, CONFIRM_WEIGHT, CONFIRM_CUP = "button", "lid", "weight", "cup"
CONFIRM_METHODS = (CONFIRM_BUTTON, CONFIRM_LID, CONFIRM_WEIGHT, CONFIRM_CUP)
# Obstacle events already exist (p.EV_OBSTACLE, p.EV_PATH_CLEAR). The car adds
# distance_cm and clearer_side ("left" | "right") to obstacle.

# ------------------------------------------------------------ robot/state

# Fields the car must send in every heartbeat (gap G3 adds "code").
STATE_FIELDS = ("state", "battery", "moving", "code")
# Optional: cup_g, tilt_deg, odom {x, y, heading_deg}
HEARTBEAT_S = 1.0
# The navigator refuses to drive a car whose "code" differs from this.
# "2026-12-20b" is the Webots car on this contract (reads "action", answers
# robot/alert); the firmware sets its own when written.
EXPECTED_CAR_CODE = "2026-12-20b"
# The ESP32 car (firmware/car) names its code "car-<date>". It is told to beep and
# that it has arrived or docked through robot/motion (call_patient, report).
REAL_CAR_PREFIX = "car-"
REPORT_EVENTS = ("arrived", "docked")

# ------------------------------------------------------------ robot/alert

ALERT_CALL_PATIENT = "call_patient"   # {"kind": "call_patient", "seconds": 3}
ALERT_KINDS = (ALERT_CALL_PATIENT,)

# ------------------------------------------------------------- robot/band

# {"rssi": -67}  (dBm). The band model on the laptop assumes these until the
# real band is calibrated at 1 m.
BAND_TX_DBM_AT_1M = -59.0
BAND_WALL_LOSS_DB = 8.0

# ---------------------------------------------------------- camera (HTTP)

CAMERA_CAPTURE = "/capture"          # 320 x 240 JPEG, for mapping and objects
CAMERA_CAPTURE_HI = "/capture_hi"    # 800 x 600 JPEG still, for faces, on request

# --------------------------------------------------- failures and errors

# New agents/failure reasons (gap G5, and the navigator's own failures).
PATIENT_NOT_FOUND = "patient_not_found"
MOTION_TIMEOUT = "motion_timeout"       # the car did not answer a move in time
NAVIGATOR_ERROR = "navigator_error"     # a bug or crash in the laptop navigation code
DOCK_FAILED = "dock_failed"             # could not line up with the dock and reverse in
CAR_CODE_MISMATCH = "car_code_mismatch"  # the car runs other code than the laptop expects
NO_PATIENT_PHOTO = "no_patient_photo"   # no usable face photo of the patient to search with
CAMERA_OFFLINE = "camera_offline"       # the car's camera sends no usable picture
CAR_STUCK = "car_stuck"                 # its wheels cannot turn and it could not back out
CAR_TILTED = "car_tilted"               # it tipped and could not back out
CAR_SENSOR_FAULT = "car_sensor_fault"   # gyro or distance sensor (see the car's LCD)
CAR_STOPPED = "emergency_stop"
FAILURE_REASONS = (PATIENT_NOT_FOUND, MOTION_TIMEOUT, NAVIGATOR_ERROR, DOCK_FAILED, CAR_CODE_MISMATCH,
                   NO_PATIENT_PHOTO, CAMERA_OFFLINE, CAR_STUCK, CAR_TILTED, CAR_SENSOR_FAULT, CAR_STOPPED)

# dispenser/status "error" values (gap G9). "jam" and "slot_empty" exist today.
DISPENSER_JAM = "jam"
DISPENSER_SLOT_EMPTY = p.SLOT_EMPTY
DISPENSER_NO_ROBOT = "no_robot"            # no car at the dispenser's magnet switch
DISPENSER_SENSOR_FAULT = "sensor_fault"
DISPENSER_DOUBLE_DROP = "double_drop"
DISPENSER_ERRORS = (DISPENSER_JAM, DISPENSER_SLOT_EMPTY, DISPENSER_NO_ROBOT, "busy", "refill_mode",
                    *p.DISPENSER_NEEDS_PERSON)

# --------------------------------------------------------- timing and safety

MOTION_TIMEOUT_S = 60.0       # laptop waits this long for motion_done, then sends stop
TILT_TIMEOUT_S = 5.0          # camera_tilt has its own shorter wait
SEARCH_TIMEOUT_S = 30 * 60    # placeholder, see PENDING
MQTT_LOSS_STOP_S = 2.0        # car stops if moving and no command for this long (proposal)

# Car-side safety layer: the car enforces these by itself, laptop or not.
SPEED_CAP_MPS = 0.15
STOP_AHEAD_CM = 20
STOP_SIDE_CM = 12
TIP_OVER_DEG = 4.0            # stop and report reason "tilted"
TIP_OVER_BACKOUT_M = 0.15

# ------------------------------------------------------- not decided yet

PENDING = {
    "SEARCH_TIMEOUT_S": "about 30 min proposed; replaces the 120 s delivery_timeout for searches",
    "MQTT_LOSS_STOP_S": "2 s proposed for the firmware MQTT-loss stop",
    "ROBOT_ALERT": "new topic proposed (G6); the Webots car still uses sim/control call_patient",
}


def check_motion(message: dict) -> list[str]:
    """Return the problems with a robot/motion payload (empty list = valid)."""
    problems: list[str] = []
    cmd = message.get("cmd")
    if cmd not in MOTION_COMMANDS:
        return [f"unknown cmd {cmd!r}"]
    if not isinstance(message.get("id"), str) or not message["id"]:
        problems.append("missing id")
    if cmd == "report" and message.get("event") not in REPORT_EVENTS:
        problems.append(f"event must be one of {', '.join(REPORT_EVENTS)}")
    fields = dict(MOTION_COMMANDS[cmd])
    optional = OPTIONAL_FIELDS.get(cmd, {})
    for name, (kind, low, high) in {**fields, **optional}.items():
        if name not in message:
            if name in fields:
                problems.append(f"missing {name}")
            continue
        value = message[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            problems.append(f"{name} must be a number")
            continue
        value = kind(value)
        if low is not None and value < low:
            problems.append(f"{name} {value} below {low}")
        if high is not None and value > high:
            problems.append(f"{name} {value} above {high}")
    return problems
