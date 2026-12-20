"""Starting the backend against the Webots car (--webots) and a dispenser-only simulator."""
from __future__ import annotations

import pytest

from backend.core import LocalBus
from backend.main import parse_args
from backend.simulator import SimDevices


class Clock:
    t = 1000.0

    def now(self):
        return self.t


def test_webots_flag_turns_on_the_navigator_and_search():
    args = parse_args(["--webots", "--patient-photos", "face.jpg", "--maps", "maps"])
    assert args.mqtt and args.navigator and args.search
    assert args.patient_photos == ["face.jpg"] and args.maps == "maps"


@pytest.mark.parametrize("argv", [
    ["--webots", "--sim"],
    ["--map-home"],
    ["--patient-photos", "face.jpg"],
    ["--search"],
])
def test_bad_flag_mixes_are_refused(argv):
    with pytest.raises(SystemExit):
        parse_args(argv)


def test_dispenser_only_simulator_has_no_robot():
    bus, clock = LocalBus(), Clock()
    seen = []
    bus.subscribe("mediagent/robot/state", seen.append)
    devices = SimDevices(bus, bus, clock, robot=False)
    assert devices.robot is None and devices.buses == [bus]
    for _ in range(3):
        clock.t += 1
        devices.step(clock.now())
    assert devices.dispenser is not None
    assert not seen                            # nothing pretends to be the car
    devices.close(clock)
