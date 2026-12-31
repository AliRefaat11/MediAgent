import argparse
import os
import sys
import threading
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import db
from backend.config import Config, demo_config
from backend.core import Broadcaster, Clock, LocalBus, MqttBus
from backend.runtime import Runtime
from backend.simulator import SimDevices
from backend.validation import ValidationError, validate_schedule

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "mediagent.db"

def parse_schedule(value):
    try:
        hour_text, minute_text, medication, slot_text = value.split(":")
        # Accept "8:00" on the command line but store a canonical "08:00".
        time_hhmm = f"{int(hour_text):02d}:{int(minute_text):02d}"
        clean = validate_schedule(
            {"medication": medication, "slot": slot_text, "time_hhmm": time_hhmm}
        )
        return clean["time_hhmm"], clean["medication"], clean["slot"]
    except (ValueError, ValidationError) as exc:
        raise argparse.ArgumentTypeError(
            "schedule must be HH:MM:MEDICATION:SLOT"
        ) from exc

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="MediAgent medication demo")
    parser.add_argument(
        "--speed", type=float, default=1.0,
        help="simulated-time multiplier (default 1 = real time). Not allowed with "
             "--dashboard: schedules follow this clock, so with --speed > 1 an 'HH:MM' "
             "schedule no longer fires at that wall-clock time.",
    )
    parser.add_argument("--confirm-prob", type=float, default=0.5)
    parser.add_argument("--obstacle-prob", type=float, default=0)
    parser.add_argument("--obstacle-s", type=float, default=6)
    parser.add_argument("--load-fail-prob", type=float, default=0)
    parser.add_argument(
        "--sim", action="store_true",
        help="run the simulated dispenser and robot in this process "
             "(always on without --mqtt; with --mqtt each device gets its own connection and Last Will)",
    )
    parser.add_argument(
        "--mqtt", action="store_true",
        help="use an MQTT broker; without --sim the devices must be real ESP32s "
             "or `python -m backend.simulator --mqtt`",
    )
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--confirm-method", choices=("button", "lid"), default="button")
    parser.add_argument(
        "--navigator", action="store_true",
        help="drive the car through the navigator (motion commands) instead of letting "
             "the robot drive itself; without --mqtt the simulated car is the FakeCar",
    )
    parser.add_argument(
        "--search", action="store_true",
        help="with --navigator --mqtt: run the real map-and-face search (needs a map from "
             "Stage 1 in backend/navigator/data/maps and the vision models)",
    )
    parser.add_argument(
        "--webots", action="store_true",
        help="drive the Webots car: same as --mqtt --navigator --search, plus a simulated "
             "dispenser (the car itself is the one in Webots)",
    )
    parser.add_argument(
        "--real-car", action="store_true",
        help="drive the real ESP32 car: same as --mqtt --navigator, plus mapping the home. "
             "Deliveries follow the short fixed route. Needs --camera and the vision packages",
    )
    parser.add_argument("--camera", help="address of the car's camera, for example http://192.168.1.50 "
                                         "(default MEDIAGENT_CAMERA_URL, else the Webots car's)")
    parser.add_argument("--maps", help="folder with the map from Stage 1 (default backend/navigator/data/maps)")
    parser.add_argument(
        "--patient-photos", action="append",
        help="photo or folder of photos of the patient's face, instead of the photos the "
             "caregiver uploaded on the dashboard's Patient Profile tab; can be given more than once",
    )
    parser.add_argument(
        "--map-home", action="store_true",
        help="with --search or --webots: map the flat first (Stage 1), then wait for doses",
    )
    parser.add_argument("--add-schedule", type=parse_schedule)
    parser.add_argument("--dashboard", action="store_true")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--db", type=Path, default=DB_PATH, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.speed <= 0:
        parser.error("--speed must be greater than zero")
    if args.dashboard and args.speed != 1:
        # Schedules are real clock times; a faster clock would deliver doses at
        # the wrong time. Ignore the flag rather than refuse to start.
        print(
            f"Note: --speed {args.speed:g} is ignored with --dashboard; "
            "running on the real clock so doses go out at their scheduled times."
        )
        args.speed = 1.0
    if args.real_car:
        if args.webots or args.sim or args.search:
            parser.error("--real-car cannot be combined with --webots, --sim or --search")
        args.mqtt = args.navigator = True
    if args.webots:
        if args.sim:
            parser.error("--webots already simulates the dispenser; leave out --sim")
        args.mqtt = args.navigator = args.search = True
    if args.navigator and args.mqtt and args.sim:
        parser.error("--navigator with --mqtt --sim is not supported yet: run the Webots car, "
                     "or leave out --mqtt to use the in-process FakeCar")
    if args.search and not (args.navigator and args.mqtt and not args.sim):
        parser.error("--search needs --navigator --mqtt with a real or Webots car")
    if (args.map_home or args.maps) and not (args.search or args.real_car):
        parser.error("--map-home and --maps need --webots, --search or --real-car")
    if args.patient_photos and not args.search:
        parser.error("--patient-photos needs --search or --webots")
    for name in ("confirm_prob", "obstacle_prob", "load_fail_prob"):
        if not 0 <= getattr(args, name) <= 1:
            parser.error(f"--{name.replace('_', '-')} must be between 0 and 1")
    return args

def search_navigator(args):
    def make(ctx):
        from backend.navigator import DeliveryPlan, Navigator

        return Navigator(ctx, plan=DeliveryPlan(maps_dir=args.maps, patient_photos=args.patient_photos,
                                                db_path=str(args.db)))

    return make


def real_car_navigator(args):
    def make(ctx):
        from backend.navigator import Navigator, RealCarPlan

        plan = RealCarPlan(maps_dir=args.maps, db_path=str(args.db))
        if plan.mapping_blocker():
            print(f"Note: {plan.mapping_blocker()} Everything else works.")
        return Navigator(ctx, plan=plan)

    return make


def run(argv=None):
    args = parse_args(argv)
    if args.camera:
        address = args.camera if "://" in args.camera else f"http://{args.camera}"
        os.environ["MEDIAGENT_CAMERA_URL"] = address
    config = demo_config() if args.dashboard else Config()
    clock = Clock(args.speed)
    if args.speed != 1:
        print(
            f"Warning: --speed {args.speed:g} runs the agents' clock faster than real time; "
            "scheduled doses will not fire at their wall-clock times."
        )
    bus = MqttBus(args.host, args.mqtt_port, client_id="mediagent-agents") if args.mqtt else LocalBus()
    sim_kwargs = dict(
        confirm_prob=0 if args.dashboard else args.confirm_prob,
        obstacle_prob=args.obstacle_prob,
        obstacle_s=args.obstacle_s,
        load_fail_prob=args.load_fail_prob,
        confirm_method=args.confirm_method,
    )
    if not args.mqtt:
        devices = None  # simulated devices on the in-process LocalBus
    elif args.webots:
        devices = SimDevices.over_mqtt(args.host, args.mqtt_port, clock, robot=False, **sim_kwargs)
        print("Simulated dispenser on MQTT; waiting for the Webots car (press play in Webots)")
    elif args.sim:
        devices = SimDevices.over_mqtt(args.host, args.mqtt_port, clock, **sim_kwargs)
    else:
        devices = False
        print("Waiting for devices on MQTT (real hardware or `python -m backend.simulator --mqtt`)")
    connection = db.init_db(args.db)

    # Startup writes happen before the dashboard thread exists, so the main
    # thread is still the only DB writer. Today's doses are generated by
    # SchedulingAgent on its first tick (and again at every midnight).
    if args.add_schedule:
        time_hhmm, medication, slot = args.add_schedule
        schedule_id, created = db.ensure_schedule(connection, medication, slot, time_hhmm)
        print(
            f"{'Added' if created else 'Schedule already exists:'} "
            f"#{schedule_id} {time_hhmm} {medication} slot {slot}"
        )

    broadcaster = Broadcaster()
    runtime = Runtime(
        connection,
        config,
        clock,
        bus,
        broadcaster=broadcaster,
        devices=devices,
        verbose=True,
        navigator=search_navigator(args) if args.search
        else real_car_navigator(args) if args.real_car else args.navigator,
        **sim_kwargs,
    )
    if args.map_home:
        print("Mapping the flat first (Stage 1); doses wait until the car is back on the dock")
        runtime.start_mapping(force=True)

    if args.dashboard:
        from dashboard.app import create_app

        app = create_app(runtime.get_snapshot, runtime.control_queue, args.db, broadcaster,
                         maps_dir=args.maps)
        threading.Thread(
            target=app.run,
            kwargs={
                "host": "127.0.0.1",
                "port": args.port,
                "use_reloader": False,
                "threaded": True,
            },
            daemon=True,
        ).start()
        print(f"Dashboard: http://localhost:{args.port}")

    try:
        while True:
            runtime.step(clock.now())
            time.sleep(0.05)
    except KeyboardInterrupt:
        print("MediAgent stopped.")
    finally:
        if runtime.devices:
            runtime.devices.close(clock)
        if isinstance(bus, MqttBus):
            bus.close()
        connection.close()

if __name__ == "__main__":
    run()