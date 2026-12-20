"""Checks for the robot message contract (backend/navigator/contract.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend import protocol as p
from backend.navigator import contract as c

DOC = Path(__file__).resolve().parent.parent / "docs" / "robot-firmware-contract.md"


def test_new_topics_do_not_clash_with_protocol():
    assert not set(c.TOPICS) & set(p.TOPICS)
    for topic in c.TOPICS:
        assert topic.startswith(p.PREFIX)


def test_intent_topics_are_the_protocol_ones():
    assert (c.ROBOT_COMMAND, c.ROBOT_EVENT, c.ROBOT_STATE) == (
        p.ROBOT_COMMAND, p.ROBOT_EVENT, p.ROBOT_STATE)


def test_streams_are_qos0_and_commands_qos1():
    assert c.TOPICS[c.ROBOT_MOTION].qos == 1
    assert c.TOPICS[c.ROBOT_ALERT].qos == 1
    for topic in (c.ROBOT_ODOM, c.ROBOT_SONAR, c.ROBOT_BAND):
        assert c.TOPICS[topic].qos == 0


def test_new_names_do_not_reuse_existing_failure_reasons():
    existing = {v for k, v in vars(p).items() if k.isupper() and isinstance(v, str)}
    assert c.PATIENT_NOT_FOUND not in existing


@pytest.mark.parametrize("message", [
    {"id": "a1", "cmd": "forward", "distance_m": 0.5, "speed": 0.15},
    {"id": "a2", "cmd": "forward", "distance_m": -0.3},
    {"id": "a3", "cmd": "turn", "angle_deg": -90},
    {"id": "a4", "cmd": "velocity", "v": 0.1, "w": 0.5, "duration_s": 1},
    {"id": "a5", "cmd": "stop"},
    {"id": "a6", "cmd": "reset_odom"},
    {"id": "a7", "cmd": "set_odom", "x": 1.2, "y": -0.4, "heading_deg": 12.5},
    {"id": "a8", "cmd": "camera_tilt", "angle_deg": 35},
    {"id": "a9", "cmd": "scanner"},
    {"id": "b1", "cmd": "scanner", "angle_deg": 0},
])
def test_valid_motion_commands(message):
    assert c.check_motion(message) == []


@pytest.mark.parametrize("message, problem", [
    ({"id": "x", "cmd": "fly"}, "unknown cmd"),
    ({"cmd": "stop"}, "missing id"),
    ({"id": "x", "cmd": "turn"}, "missing angle_deg"),
    ({"id": "x", "cmd": "forward", "distance_m": 0.5, "speed": 0.5}, "speed 0.5 above"),
    ({"id": "x", "cmd": "camera_tilt", "angle_deg": 60}, "angle_deg 60.0 above"),
    ({"id": "x", "cmd": "turn", "angle_deg": "90"}, "must be a number"),
    ({"id": "x", "cmd": "turn", "angle_deg": True}, "must be a number"),
])
def test_invalid_motion_commands(message, problem):
    assert any(problem in text for text in c.check_motion(message))


def test_doc_lists_every_motion_command_topic_and_error():
    text = DOC.read_text(encoding="utf-8")
    for cmd in c.MOTION_COMMANDS:
        assert f"`{cmd}`" in text, cmd
    for topic in c.TOPICS:
        assert f"`{topic.removeprefix(p.PREFIX)}`" in text, topic
    for error in c.DISPENSER_ERRORS:
        assert f"`{error}`" in text, error
    assert f"`{c.PATIENT_NOT_FOUND}`" in text
