#!/bin/bash
# Builds the ESP32 programs for a simulated board (Linux), into firmware/tests/build/.
# LIBS = folder that holds the Arduino libraries PubSubClient 2.8 and ArduinoJson 7.
set -eo pipefail
cd "$(dirname "$0")"
LIBS=${LIBS:-$HOME/Arduino/libraries}
OUT=$PWD/build; FW=$PWD/..
rm -rf "$OUT"; mkdir -p "$OUT"
FLAGS="-std=c++17 -O1 -w -DARDUINO=10800 -DESP32 -DARDUINOJSON_ENABLE_ARDUINO_STRING=0
 -DARDUINOJSON_ENABLE_ARDUINO_STREAM=0 -DARDUINOJSON_ENABLE_ARDUINO_PRINT=0 -DARDUINOJSON_ENABLE_PROGMEM=0"
build() {   # name, sketch file, test folder, folder with the sketch's own .h files
  (echo '#include <Arduino.h>'; echo "#line 1 \"$(basename "$2")\""; cat "$2") > "$OUT/$1.cpp"
  g++ $FLAGS -I"$3/shim" -I"$LIBS/PubSubClient/src" -I"$LIBS/ArduinoJson/src" -I"$4" \
    "$OUT/$1.cpp" "$3/board.cpp" "$LIBS/PubSubClient/src/PubSubClient.cpp" -o "$OUT/$1.bin" -pthread
}
build car "$FW/car/car.ino" car "$FW/car"
# "manual" = the dispenser as shipped (it counts nothing), "dispenser" = with the two IR beams
build manual "$FW/dispenser/dispenser.ino" dispenser "$FW/dispenser"
mkdir "$OUT/beams"; cp "$FW"/dispenser/*.h "$OUT/beams/"
sed -i 's/USE_BEAMS = false/USE_BEAMS = true/' "$OUT/beams/config.h"
build dispenser "$FW/dispenser/dispenser.ino" dispenser "$OUT/beams"
build dispenser_test "$FW/dispenser_test/dispenser_test.ino" dispenser "$FW/dispenser_test"
(cd band && g++ -std=c++17 -DESP8266 -Ishim test_band.cpp -o "$OUT/band.bin")
ls "$OUT"/*.bin
