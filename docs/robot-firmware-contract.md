# Robot firmware contract

What the car's ESP32 (and the Webots car) must send and accept. The laptop code
in `backend/navigator/contract.py` follows the same list; if the two disagree,
fix both together.

Status: **draft for review.** Items marked *(not decided)* are placeholders.

---

## 1. Basics

- **Broker:** Mosquitto on the laptop, port 1883. All topics start with `mediagent/`.
- **Client id:** `mediagent-robot`. Buffer size 1024 bytes (`setBufferSize(1024)`).
- **Envelope:** every message is a JSON object with
  `{"v": 1, "msg_id": "<unique>", "ts": <seconds>, "source": "robot", "dose_id": <id or null>, ...}`.
  The car copies `dose_id` from the last command that carried one.
- **QoS:** 1 for commands and events, 0 for heartbeat, odometry, sonar and band.
- **Last Will:** on `robot/state`, retained: `{"v": 1, "source": "robot", "state": "OFFLINE"}`.

## 2. Topics

| Topic | Direction | QoS | Payload (besides the envelope) |
|---|---|---|---|
| `robot/command` | laptop → car | 1 | `{"action": "deliver" \| "return" \| "alert" \| "stop"}`; `alert` adds `on`, `text`, `repeat` |
| `robot/motion` | laptop → car | 1 | `{"id": "<id>", "cmd": "<command>", ...}` (section 3) |
| `robot/alert` | laptop → car | 1 | `{"kind": "call_patient", "seconds": 3}` *(not decided)* |
| `robot/state` | car → laptop | 0, retained | `state`, `battery` (%), `moving` (bool), `code` (firmware version); optional `cup_g`, `tilt_deg`, `odom` |
| `robot/event` | car → laptop | 1 | `{"event": "<name>", ...}` (section 4) |
| `robot/odom` | car → laptop | 0 | `{"x": m, "y": m, "heading_deg": deg}` |
| `robot/sonar` | car → laptop | 0 | `{"angle_deg": deg, "cm": cm}`, one per scanner position; 400 cm = no echo |
| `robot/band` | car → laptop | 0 | `{"rssi": dBm}` from the patient band's BLE advert |

**Odometry frame:** (0, 0) is the car on the dock, x points straight out of
the dock, heading 0 along x, positive turns are to the left.

**Heartbeat:** `robot/state` about every 1 s and whenever the state changes.
States: `IDLE`, `DELIVERING`, `WAITING_CONFIRM`, `RETURNING`, `CHARGING`,
`EMERGENCY_STOP`, `OFFLINE` (Last Will only).

## 3. Motion commands (`robot/motion`)

Every command has an `id`. When it ends, the car sends `motion_done` on
`robot/event` with the same `id`.

| `cmd` | Fields | Range | Notes |
|---|---|---|---|
| `forward` | `distance_m`, optional `speed` | −3 to 3 m; speed up to 0.15 m/s | Negative distance = reverse |
| `turn` | `angle_deg` | −360 to 360 | Positive = left |
| `velocity` | `v`, `w`, `duration_s` | v ±0.15 m/s, w ±2 rad/s, up to 5 s | |
| `stop` | none | | Ends the current move with result `stopped` |
| `reset_odom` | none | | Sets x, y, heading to 0 (car is on the dock). While `RETURNING` it also sends `docked` and goes to `CHARGING` |
| `set_odom` | `x`, `y`, `heading_deg` | | The laptop corrected the position (dock markers) |
| `camera_tilt` | `angle_deg` | −30 to 45 | 0 = level, up is positive. Reply after the servo has had time to move (about 0.6 s) |
| `call_patient` | none | | ESP32 car only: beep to call the patient |
| `report` | `event` | `arrived`, `docked` | ESP32 car only: the laptop tells the car where it is. It goes to `WAITING_CONFIRM` or `IDLE` and sends the same event back |
| `scanner` | optional `angle_deg` | −90 to 90 | Hold the sonar at an angle; no angle = sweep again |

A new `forward`, `turn` or `velocity` replaces a running one (the old one ends
with `replaced`).

## 4. Events (`robot/event`)

| `event` | Fields | When |
|---|---|---|
| `motion_done` | `id`, `cmd`, `result`; `forward` adds `travelled_m`, `turn` adds `turned_deg`, `camera_tilt` adds `angle_deg` | A motion command ended |
| `obstacle` | `distance_cm`, `clearer_side` (`left` / `right`) | The sonar sees something inside the stop distance |
| `path_clear` | none | The obstacle is gone |
| `dose_in_cup` | `grams` | The cup's load cell saw the pill arrive |
| `confirmed` | `method`: `weight` or `cup` (`button` and `lid` stay for the simulator) | The cup's load cell saw the pill lifted out. The car stays with the patient: the dose is confirmed by the patient's slide on the patient page, and `weight` or `cup` only counts if the confirmation time runs out |
| `arrived`, `docked`, `emergency_stop` | as today | Unchanged |

`motion_done` results: `done`, `obstacle` (adds `ahead_m`, and `left_m` /
`right_m`, or `reason: "tilted"` with `tilt_deg`), `stopped`, `replaced`.
The laptop uses `timeout` itself when no reply comes; the car never sends it.

## 5. Safety the car does on its own

These run on the car even if the laptop is gone.

| Rule | Value |
|---|---|
| Speed cap | 0.15 m/s |
| Stop for obstacle ahead | 20 cm |
| Stop for obstacle at the sides | 12 cm |
| Tip-over stop (MPU6050) | more than 4° while moving: stop, report `tilted`, back out 15 cm |
| MQTT-loss stop | moving and no command for 2 s *(not decided)* |
| Gyro bias | learn it only while the motors are off |
| Low battery | report in `robot/state`; the laptop decides what to do |

## 6. Camera (ESP32-CAM, HTTP)

| URL | What |
|---|---|
| `/capture` | 320 × 240 JPEG, for mapping and objects |
| `/capture_hi` | 800 × 600 JPEG still, for faces, only when asked |

The tilt servo is driven through `camera_tilt` on `robot/motion`.

## 7. Patient band

The band is a spare ESP32 that only sends BLE adverts at a steady rate. The
car scans for it and publishes `robot/band`. The laptop model assumes −59 dBm
at 1 m and 8 dB lost per wall until the real band is calibrated.

## 8. Failures and dispenser errors

- New failure reasons on `agents/failure`: `patient_not_found` (the search ran
  out of time; search limit about 30 minutes *(not decided)*), `motion_timeout`
  (the car did not answer a move), `navigator_error` (the laptop navigation
  code failed), `dock_failed` (could not reverse into the dock) and
  `car_code_mismatch` (the car's `code` in `robot/state` is not the one the
  laptop expects) and `no_patient_photo` (no usable face photo of the patient
  to search with).
- The laptop also has `navigator/event` (`arrived`, `not_found`, `docked`,
  `failed`, `mapped`), used only between the navigator and the Delivery Agent.
  The car never sends or reads it.
- `dispenser/status` `error` values: `jam`, `slot_empty`, `no_robot`,
  `busy`, `refill_mode` (all may be asked again), and `double_drop`, `car_left`,
  `interrupted`, `stray_pill`, `check_cup`, `sensor_fault`, `bad_slot` (never asked
  again: a person must look first, and the caregiver gets this reason).

## 9. The Webots car

The Webots car follows this contract from code version `2026-12-20b`: it
reads `action` on `robot/command`, answers `robot/alert`, and after
`reset_odom` while `RETURNING` it sends `docked`, goes to `CHARGING`, then
`IDLE`. Two things exist only in the simulator:

- When the dispenser reports a load (`dispenser/status` with `loaded: true`)
  and the car is on the dock, it puts the pill's weight in its cup. On the real
  car the load cell sees the pill drop.
- On `robot/alert` `call_patient` it also asks the simulator (`sim/control`) to
  turn everyone who can hear it (patient and visitor) towards the car, as a
  real buzzer would. With `auto_take` switched on, when the backend says the
  car arrived (`agents/arrived`) the simulator has the patient take the cup if
  the car is really within reach.

## 10. The ESP32 car

`firmware/car` names its code `car-<date>` (now `car-2026-12-30b`). It differs from
the Webots car in these points:

- It does not listen to `robot/alert`; the laptop uses `call_patient` and `report` on
  `robot/motion` instead.
- The sonar is fixed and looks ahead: `scanner` answers `unsupported`.
- The cup has an infrared sensor, not a load cell: `confirmed` has method `cup`.
- The battery is not measured: it always sends 100 with `battery_measured: false`.
- `robot/command` `stop` is an emergency stop. `{"action": "release"}` ends it.
- `goto` (`x`, `y`, up to 2.6 m) uses the learned driver. The navigator does not use it yet.
- The band sends ESP-NOW radio messages, not BLE adverts.

The map-and-face search (`--search`) refuses this car for now.
