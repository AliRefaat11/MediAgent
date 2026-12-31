"""Drive the real car from the laptop by typing. First: pip install paho-mqtt
Run:  python car_remote.py            (or: python car_remote.py <broker address>)"""
import json, sys, time, uuid
import paho.mqtt.client as mqtt

HELP = """f 0.5      forward 0.5 m          b 0.3      back 0.3 m (no sensor behind!)
l 90       turn left 90 deg       r 90       turn right 90 deg
g 1 0      learned driver: go to x=1 m (ahead of the start), y=0 (left is +)
0          make this spot x=0 y=0 t 30       camera up 30 deg
s or just Enter = STOP            i          show the car's state          q = quit"""
HOST = sys.argv[1] if len(sys.argv) > 1 else "localhost"
state = {}


def on_message(c, u, m):
    d = json.loads(m.payload)
    if m.topic.endswith("state"):
        if d.get("state") != state.get("state") or d.get("fault") != state.get("fault"):
            print(f"\n[car] {d.get('state')}  problem: {d.get('fault') or 'none'}")
        state.clear(); state.update(d)
    elif d.get("event") == "motion_done":
        extra = {k: d[k] for k in ("travelled_m", "turned_deg", "left_m", "ahead_m") if k in d}
        print(f"\n[car] {d['cmd']}: {d['result']} {extra} position {d.get('odom')}")
    else:
        print(f"\n[car] {d.get('event')}")


c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
c.on_connect = lambda c, *a: c.subscribe([("mediagent/robot/state", 0), ("mediagent/robot/event", 1)])
c.on_message = on_message
try:
    c.connect(HOST, 1883 if len(sys.argv) < 3 else int(sys.argv[2]))
except OSError as e:
    sys.exit(f"No MQTT broker at {HOST}: start Mosquitto first ({e})")
c.loop_start()


def send(**k):
    c.publish("mediagent/robot/motion", json.dumps({"id": uuid.uuid4().hex[:8], **k}), 1)


print(HELP); time.sleep(1.5)
if not state: print("The car has not answered yet. Is it on and connected?")
while True:
    try:
        w = input("> ").split() or ["s"]
        n = [float(v) for v in w[1:]]
        if w[0] == "q": send(cmd="stop"); time.sleep(.3); break
        elif w[0] == "s": send(cmd="stop")
        elif w[0] == "f": send(cmd="forward", distance_m=n[0] if n else .3)
        elif w[0] == "b": send(cmd="forward", distance_m=-(n[0] if n else .3))
        elif w[0] == "l": send(cmd="turn", angle_deg=n[0] if n else 90)
        elif w[0] == "r": send(cmd="turn", angle_deg=-(n[0] if n else 90))
        elif w[0] == "g": send(cmd="goto", x=n[0], y=n[1])
        elif w[0] == "0": send(cmd="reset_odom")
        elif w[0] == "t": send(cmd="camera_tilt", angle_deg=n[0])
        elif w[0] == "i": print(json.dumps(state, indent=1))
        else: print(HELP)
    except (ValueError, IndexError): print(HELP)
    except (EOFError, KeyboardInterrupt): send(cmd="stop"); time.sleep(.3); break
