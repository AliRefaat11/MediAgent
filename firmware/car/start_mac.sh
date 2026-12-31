#!/bin/bash
# Mac: open Terminal, type "bash " (with a space), drag this file into the window, press Enter.
# Opens the message centre (Mosquitto) for the car and starts the remote.
cd "$(dirname "$0")" || exit 1
PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:$PATH"
if ! command -v mosquitto >/dev/null; then
  if ! command -v brew >/dev/null; then echo "First install Homebrew from https://brew.sh, then run this again."; exit 1; fi
  brew install mosquitto || exit 1
fi
command -v brew >/dev/null && brew services stop mosquitto >/dev/null 2>&1    # it only answers this Mac itself
D="$HOME/.mediagent"; mkdir -p "$D"
[ -x "$D/venv/bin/python" ] || python3 -m venv "$D/venv" || exit 1
"$D/venv/bin/python" -m pip install --quiet --disable-pip-version-check paho-mqtt || exit 1
printf 'listener 1883\nallow_anonymous true\n' > "$D/mosquitto.conf"
mosquitto -c "$D/mosquitto.conf" > "$D/mosquitto.log" 2>&1 &
MQ=$!
trap 'kill $MQ 2>/dev/null' EXIT
sleep 1
if ! kill -0 $MQ 2>/dev/null; then echo "The message centre did not start:"; cat "$D/mosquitto.log"; exit 1; fi
echo; echo "==== Write this address in secrets.h (MQTT_HOST) ===="
for i in en0 en1; do ipconfig getifaddr $i 2>/dev/null; done
echo "If the Mac asks about incoming connections for mosquitto, press Allow."; echo
"$D/venv/bin/python" car_remote.py
