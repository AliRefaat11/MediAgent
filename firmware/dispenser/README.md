# Dispenser software: setup and test

Two sketches for the dispenser's ESP32 (2 tubes, flat panel):

1. `dispenser_test`: no Wi-Fi. Checks each part and finds the wheel positions.
2. `dispenser`: the real program. It takes orders from the Python backend.

## Before you start

- Arduino IDE, board **ESP32 Dev Module** (esp32 core 3.x or newer), Serial Monitor at **115200**.
- For `dispenser` only: in Tools > Manage Libraries install **PubSubClient** (Nick O'Leary) and **ArduinoJson** (Benoit Blanchon, version 7).
- Power for the servos: 12 V charger -> buck module (LM2596) set to **5.0 V** -> red and blue rails. Set the buck with a multimeter before its OUT touches the breadboard. Never put 12 V on a rail or on V5. Pictures: `hardware/dispenser/wiring-steps/`, steps 4 and 5.
- Testing with the laptop: USB powers the ESP32, the buck powers the servos, and the ESP32's **V5 pin stays empty**. GND is joined.
- Running without the laptop: unplug the USB first, then add one wire from the red rail (5.0 V) to V5. Take that wire out again before you plug the USB back in.
- Green LED: G18 -> 220 ohm -> long leg, short leg -> GND. The wiring picture shows G18 touching the GND rail, which is wrong.

## Step 1: test sketch

Upload `dispenser_test`, then type these letters in the Serial Monitor.

| Type | What should happen |
|---|---|
| `b` | Green, then red, then a beep |
| `v` | Live view: ultrasonic distance in cm and the switch (`ON` / `OFF`). The magnet makes the car `PARKED`. `v` again stops it |
| `l` | Choose the LEFT servo (tube 1, G25). Left and right are seen from the front |
| `u` | The servo goes to "notch up". Fit the wheel now, with its notch under the tube |
| `d` | Half a turn: the notch must sit over the funnel. Use `+` and `-` until it does |
| `r` | Choose the RIGHT servo (tube 2, G26), then repeat `u` and `d` |
| `p` | One pill must fall |
| `t` | Ten drops. Count the pills in the cup: there must be exactly 10. Do this for each tube |
| `s` | Prints two lines to copy into `dispenser/config.h` |

If a wheel cannot reach a full half turn, the servo's range is too short. Try another SG90 before you re-cut the wheel.

## Step 2: the real program

1. Set the Wi-Fi name, password and the laptop's IP address in a new file `secrets.h` (see the top of `config.h`). In `config.h` set the two lines from `s`, and how many pills fill each tube.
2. On the laptop, create `mosquitto.conf` with these two lines, then run `mosquitto -c mosquitto.conf -v`. Allow it through the Windows firewall on private networks.
   ```
   listener 1883
   allow_anonymous true
   ```
   Use this only on your own Wi-Fi: anyone on the network could send a command.
3. Upload `dispenser`. The green LED blinks slowly, then stays on when it is connected.
4. Fill the tubes. **The dispenser does not count pills** (`USE_BEAMS = false` in `config.h`): keep the numbers on the web page.
   Only with `USE_BEAMS = true`: tell it when a tube is full. Until you do this it reports `slot_empty`.
   Hold the button 2 s (green blinks once = tube 1). Short press switches tube. Hold 2 s again = "this tube is full".
   With an on/off switch instead of a button: ON then OFF within 1 second = short press. ON until the beep (2 s), then OFF = hold. Always leave it OFF.
5. Send one test order without the backend:
   ```
   mosquitto_pub -t mediagent/dispenser/command -m "{\"v\":1,\"msg_id\":\"test1\",\"ts\":1,\"source\":\"test\",\"dose_id\":9001,\"action\":\"load\",\"slot\":1,\"attempt\":1}"
   ```
   Change `msg_id` and `dose_id` each time. The same dose is never dropped twice.
6. Run the backend with `python backend/main.py --mqtt --dashboard --speed 1`. Do not add `--sim`: that starts a second, simulated dispenser. The backend also needs a robot on MQTT before it will order a dose.

To test without the car, set `REQUIRE_CAR = false`. Set it back afterwards.

## Without IR beams (the current setting)

With `USE_BEAMS = false` it turns the wheel once and reports `loaded`. It cannot notice a jam, an empty tube or two pills, so someone must look in the cup before it goes to the patient. `slot_empty`, `sensor_fault`, `jam`, `double_drop` and `stray_pill` below happen only with the beams.

The switch then does one thing: ON then OFF quickly = "I checked the cup", which clears an error.

## What it reports

| Error | Meaning | What to do |
|---|---|---|
| `slot_empty` | The stored count is 0 | Refill, then use the button |
| `no_robot` | No magnet at the hall sensor for 2 s | Park the car |
| `sensor_fault` | A beam is blocked, dead, or sees sunlight | Check the chute and LEDs |
| `jam` | The wheel turned, no pill passed | Look at the tube and wheel. A retry is allowed |
| `double_drop` | More than one pill passed | Empty the cup |
| `car_left` | The car moved during the drop | Find the pill |
| `interrupted` | Power failed during the drop | Check the cup |
| `stray_pill` | A pill fell, or a beam was blocked, while no wheel was turning | Check the cup |
| `check_cup` | One of the four above happened and nobody has checked yet | Check the cup, then short-press the button |
| `bad_slot` | A schedule uses a slot other than 1 or 2 | Fix the schedule |

`busy` and `refill_mode` mean it was already working or being refilled.

## Limits

- If a pill falls but both beams miss it, it reports `jam` and a retry drops a second pill. Ten-drop tests on both tubes are how you catch weak beams.
- Two pills that fall within 0.05 s of each other count as one.
- The count is what was filled minus what dropped. It does not measure the tube.
- Student prototype and assistive aid, not a certified medical device.
