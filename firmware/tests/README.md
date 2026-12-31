# Firmware tests

These run the real `.ino` programs on a simulated board (Linux), against Mosquitto and the Python backend.
They do not replace a test on the real car, band and dispenser.

Needs `g++`, `mosquitto`, the repository's `requirements.txt`, and a folder with the Arduino libraries
PubSubClient 2.8 and ArduinoJson 7.

```
LIBS=~/Arduino/libraries bash firmware/tests/build.sh
python -m pytest firmware/tests
```

Without the build, pytest skips these tests.
