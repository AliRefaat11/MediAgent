# Car software: setup and first drive

`car.ino` is the real program. It takes drive commands from the laptop, keeps the speed and heading steady,
works out its position from the wheel sensors and the gyro, and stops by itself for obstacles.
`policy.h` is the driver that was trained in Webots (the `goto` command).

## 1. Laptop
On Windows, double-click `start_laptop.bat`. On a Mac, run `bash start_mac.sh` in Terminal. It does all of this section, shows the address for `secrets.h` and opens the remote. Or by hand:

1. Install Mosquitto. Make a file `mosquitto.conf` with these two lines, then run `mosquitto -c mosquitto.conf -v`.
   Allow it through the Windows firewall on private networks.
   ```
   listener 1883
   allow_anonymous true
   ```
   Use this only on your own Wi-Fi: anyone on that network could drive the car.
2. `pip install paho-mqtt`
3. Run `ipconfig` and note the IPv4 address of the Wi-Fi.

## 2. ESP32
1. Arduino IDE, Tools > Manage Libraries: **PubSubClient** (Nick O'Leary), **ArduinoJson** (Benoit Blanchon, 7.x), **LiquidCrystal I2C** (Frank de Brabander).
2. Open `car/car.ino` (keep all files of this folder together). Set the Wi-Fi name, password and the laptop's address in a new file `secrets.h` (see the top of `config.h`).
3. Battery switch OFF, USB in, board **ESP32 Dev Module**, press Upload (the arrow).
4. Put the car on a flat floor and switch it on. **Keep it still for 5 seconds.** The LCD shows `IDLE` when it is connected.

## 3. First tests, wheels in the air
Run `python car_remote.py` in this folder.

| Type | Must happen | If not |
|---|---|---|
| `f 0.3` | Both wheels turn forward | Swap that motor's two wires at the L298N |
| `s` | Stops at once | Switch the battery off |
| hand 10 cm in front of the sonar, `f 0.3` | `obstacle`, the wheels do not turn | Check TRIG 4, ECHO 18 |

In the air the gyro feels no turning, so the two wheels may run at different speeds. Do not test turns like this.

## 4. On the floor (2 m free, one person at the switch)
1. `f 0.5`: measure with a tape. Within 5 cm is good. If it is always too long or too short, change `WHEEL_D` in `config.h` by the same percentage.
2. `l 90` and `r 90`: about a quarter turn.
3. `0`, then `g 1 0`: the learned driver goes 1 m ahead. Then put a box in the way and try again. **Expect some bumps**, use soft boxes.

## What the car answers
`done`, `obstacle`, `stuck` (wheels do not turn), `tilted`, `timeout`, `stopped`, `replaced`, `sensor_fault`,
`connection_lost`, `too_far` (goto over 2.6 m), `emergency_stop`, `program_hung` (the safety timer cut the motors).

Problems shown on the LCD: `gyro`, `sonar`, `left_wheel_sensor`, `right_wheel_sensor`. With one bad wheel sensor it
keeps driving on the other one. With a gyro fault it does not drive, with a sonar fault it does not drive forward.

## Commands (MQTT)
- `mediagent/robot/motion`, each with an `id`: `forward` distance_m speed, `turn` angle_deg, `velocity` v w duration_s, `goto` x y,
  `stop`, `reset_odom`, `set_odom` x y heading_deg, `camera_tilt` angle_deg, `call_patient`, `report` event `arrived` or `docked`.
- `mediagent/robot/command` from the backend: `deliver`, `return`, `alert`, `stop` (emergency stop), and `release` to leave the emergency stop.

## Patient band
The car listens to the patient's band (`band/band.ino`) and sends `mediagent/robot/band` every 0.5 s while it hears it:
`raw_dbm` is what it measured, `rssi` is the same number on the scale the laptop's search expects. `band_dbm` in the state
is empty when the band is not heard. Set `BAND_ID` and `BAND_AT_1M` in `config.h`, see `band/README.md`.

## Limits
- On the real car only short drives and turns were checked. A whole mapping run was checked on the simulated board only.
- There is no sensor behind: driving back is blind.
- The sonar looks only forward. Table legs beside the car are not seen.
- The battery is not measured. The car always reports 100 % with `battery_measured: false`.
- "Taken" means the cup left its place for 2 seconds. It does not prove that the pill was swallowed.
- Student prototype and assistive aid, not a certified medical device.
