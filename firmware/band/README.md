# Patient band: setup and tests

The band (ESP8266 NodeMCU) sends a small radio message 10 times a second. The car's ESP32 measures how strong it arrives.
Stronger = nearer, and walls make it weaker. It gives a rough area to search first. The camera and the face check still confirm the patient.

**Wiring: none.** The NodeMCU only needs power from its USB socket: the computer for uploading, a small power bank for wearing.
Some power banks switch off by themselves because the board uses very little. If the blue light goes out after a minute, try another one.

## 1. Upload the band (NodeMCU)
1. Arduino IDE > Settings > Additional boards manager URLs, add on a new line:
   `https://arduino.esp8266.com/stable/package_esp8266com_index.json`
2. Tools > Board > Boards Manager: install **esp8266** by ESP8266 Community.
3. Open `band.ino` and check `WIFI_NAME`: the Wi-Fi the car uses, 2.4 GHz. No password is needed.
   iPhone hotspot: turn on Settings > Personal Hotspot > **Maximize Compatibility**, and keep that screen open.
4. Board **NodeMCU 1.0 (ESP-12E Module)**, choose its port, Upload.
5. The blue light gives **one short blink a second**: working. Fast blinking: the Wi-Fi name was not found.

## 2. See the signal
1. Open `band_receiver_test.ino`, set the same `WIFI_NAME`, board **ESP32 Dev Module**, and upload it to the car's ESP32.
   Car battery switch OFF, USB only.
2. Serial Monitor at 115200. Every second it shows the strength. Walk away with the band: the number must fall
   (for example from -45 to -70; closer to 0 is stronger).

## 3. Calibrate
1. Wear the band as the patient will, 1 m from the car, facing it. Type `c` and stand still for 10 s.
2. Write the number it prints into `car/config.h` as `BAND_AT_1M`. The -45 in there is only a guess.
3. Write down the strength in each room with the car in one place. If two rooms give the same numbers, the band cannot tell them apart from there.

## 4. The car
Upload the new `car/` program. If you already filled in Wi-Fi and laptop address in your own `config.h`, copy them over.
Type `i` in the Serial Monitor: it also shows `band -52 dBm` or `band not heard`.

## Good to know
- The body blocks part of the signal: turning around can change it by several dBm. That is why it is a hint, not a position.
- If the router changes its channel, the band finds it again within about a minute.
- Every message carries only a band number, no name or health data. It is not protected: someone could imitate it.
- Student prototype and assistive aid, not a certified medical device.
