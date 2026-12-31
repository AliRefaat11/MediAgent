"""A small MQTT client that drives the car in the tests and waits for each answer."""
import json
import math
import os
import queue
import threading
import time
import uuid

import paho.mqtt.client as mqtt

PORT = int(os.environ.get("MEDIAGENT_MQTT_PORT", "1883"))


class CarLink:
    def __init__(self):
        self.lock = threading.Lock()
        self.odom = self.state = self.sonar_ahead = None
        self.sonar_ahead_t = 0.0
        self.done, self.band = {}, queue.Queue()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.c.on_message = self._on_message
        self.c.connect("127.0.0.1", PORT, 30)
        for topic in ("odom", "sonar", "event", "state", "band"):
            self.c.subscribe(f"mediagent/robot/{topic}", qos=1)
        self.c.loop_start()

    def _on_message(self, _client, _userdata, message):
        d, topic = json.loads(message.payload), message.topic.rsplit("/", 1)[-1]
        with self.lock:
            if topic == "odom":
                self.odom = (d["x"], d["y"], math.radians(d["heading_deg"]))
            elif topic == "state":
                self.state = d
            elif topic == "event" and d.get("event") == "motion_done":
                self.done[d.get("id")] = d
            elif topic == "band" and self.odom:
                self.band.put((float(d["rssi"]), self.odom))
            elif topic == "sonar":
                self.sonar_ahead, self.sonar_ahead_t = d["cm"] / 100.0, time.time()

    def _until(self, check, timeout):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                value = check()
            if value is not None and value is not False:
                return value
            time.sleep(0.03)
        return None

    def wait_ready(self, timeout=15):
        return bool(self._until(lambda: self.odom and self.state and self.state["state"] != "OFFLINE", timeout))

    def fresh_sonar_ahead(self, since, timeout=1.5):
        return self._until(lambda: self.sonar_ahead if self.sonar_ahead_t > since + 0.05 else None, timeout)

    def pose(self):
        with self.lock:
            return self.odom

    def motion(self, timeout=60, **command):
        motion_id = uuid.uuid4().hex[:8]
        self.c.publish("mediagent/robot/motion", json.dumps({"id": motion_id, **command}), qos=1)
        return self._until(lambda: self.done.pop(motion_id, None), timeout) or {"result": "timeout"}

    def forward(self, metres, speed=0.15):
        return self.motion(cmd="forward", distance_m=round(metres, 3), speed=speed)

    def turn(self, degrees):
        return self.motion(cmd="turn", angle_deg=round(degrees, 1))

    def set_odom(self, x, y, heading):
        return self.motion(cmd="set_odom", x=x, y=y, heading_deg=math.degrees(heading))

    def tilt(self, degrees):
        return self.motion(timeout=5, cmd="camera_tilt", angle_deg=degrees)

    def close(self):
        self.c.disconnect()
        self.c.loop_stop()
