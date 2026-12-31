"""The caregiver's corrections to the home map: split a room, join two rooms, straighten the walls.

They change only the rooms and the picture on the caregiver page. The car keeps driving with the
map it measured, so a line drawn on the page can never send it into a real wall.
"""
from __future__ import annotations

import numpy as np

from backend.navigator.rooms import _components, _long_runs, _shift

MIN_PART_M2 = 0.5       # a split that leaves less than this on one side missed the room
REACH = 0.6             # m. a drawn line may stop this far short of the walls
SNAP_DEG = 12           # a line this close to level or upright becomes exactly that
MIN_WALL = 0.7          # m. shorter steps in a wall are scanning noise
MIN_GAP = 0.45          # m. two walls closer than this are one wall
MIN_DOOR = 8            # cells. a smaller opening is a hole in the scan
REACH_OVER_WALL = 6     # cells. rooms grow this far to meet in the middle of the wall between them


class BadEdit(Exception):
    """The caregiver's edit does not fit the map; the text says why."""


def spread(labels, allowed, steps=None):
    """Let the rooms grow into ``allowed`` cells, one cell a step."""
    labels = labels.copy()
    while steps is None or steps > 0:
        before = labels.copy()
        for axis in (0, 1):
            for k in (1, -1):
                near = _shift(before, k, axis)
                take = allowed & (labels == 0) & (near > 0)
                labels[take] = near[take]
        if np.array_equal(before, labels):
            break
        steps = None if steps is None else steps - 1
    return labels


def snap(a, b):
    """Make a nearly level or nearly upright line exactly so, about its middle."""
    (r0, c0), (r1, c1) = a, b
    angle = np.degrees(np.arctan2(abs(r1 - r0), abs(c1 - c0)))
    if angle < SNAP_DEG:
        r0 = r1 = (r0 + r1) / 2
    elif angle > 90 - SNAP_DEG:
        c0 = c1 = (c0 + c1) / 2
    return (r0, c0), (r1, c1)


def _line(shape, a, b, extra):
    """The cells within 0.75 cell of the line a-b, made ``extra`` cells longer at both ends."""
    (r0, c0), (r1, c1) = a, b
    length = float(np.hypot(r1 - r0, c1 - c0))
    ur, uc = (r1 - r0) / length, (c1 - c0) / length
    rows, cols = np.indices(shape)
    along = (rows - r0) * ur + (cols - c0) * uc
    across = np.abs((rows - r0) * uc - (cols - c0) * ur)
    return (across <= 0.75) & (along >= -extra) & (along <= length + extra)


def split(labels, a, b, res):
    """Cut the room under the line a-b (row, column) in two. The bigger part keeps its number."""
    if np.hypot(b[0] - a[0], b[1] - a[1]) * res < 0.3:
        raise BadEdit("Draw a longer line, from one wall of the room to the other.")
    a, b = snap(a, b)
    under = labels[_line(labels.shape, a, b, 0)]
    under = under[under > 0]
    if under.size == 0:
        raise BadEdit("Draw the line across a room.")
    room = int(np.bincount(under).argmax())
    inside = labels == room
    for extra in (0, REACH / 2 / res, REACH / res):
        parts, n = _components(inside & ~_line(labels.shape, a, b, extra))
        sizes = np.bincount(parts.ravel(), minlength=n + 1)
        big = [i for i in np.argsort(-sizes[1:]) + 1 if sizes[i] * res * res >= MIN_PART_M2]
        if len(big) >= 2:
            break
    else:
        raise BadEdit("The line does not divide the room. Draw it from one wall to the other.")
    out = np.where(inside, 0, labels)
    new = int(labels.max())
    parts_out = np.zeros_like(labels)
    for k, part in enumerate(big):
        parts_out[parts == part] = room if k == 0 else new + k
    parts_out = spread(parts_out, inside)           # the cut itself and scraps join the nearest part
    return np.where(inside, parts_out, out)


def join(labels, first, second):
    if not first or not second:
        raise BadEdit("Tap inside a coloured room.")
    if first == second:
        raise BadEdit("Those are already one room. Tap two different rooms.")
    return np.where(labels == second, first, labels)


# ------------------------------------------------------------------ straight walls


def _wall_lines(labels, axis, min_len, min_gap):
    """Where the walls run: the positions along ``axis`` where most cells change room."""
    changes = np.count_nonzero(np.diff(labels, axis=axis), axis=1 - axis).astype(float)
    score = np.convolve(changes, np.ones(5), "same")          # a wall wobbles by a few cells
    lines = []
    for i in np.lexsort((-changes, -score)):
        if score[i] < min_len:
            break
        if all(abs(i - j) >= min_gap for j in lines):
            lines.append(int(i))
    return [0, *sorted(i + 1 for i in lines), labels.shape[axis]]


def straighten(labels, res):
    """The same rooms with straight walls: each box between the wall lines goes to the room that
    fills most of it. Every room keeps its number."""
    full = spread(labels, np.ones(labels.shape, bool), REACH_OVER_WALL)
    # back off again at the outside, where there is no room on the other side of the wall
    outside = full == 0
    for _ in range(REACH_OVER_WALL - 2):
        outside = outside | _shift(outside, 1, 0) | _shift(outside, -1, 0) \
            | _shift(outside, 1, 1) | _shift(outside, -1, 1)
    full[outside] = 0
    rows = _wall_lines(full, 0, MIN_WALL / res, MIN_GAP / res)
    cols = _wall_lines(full, 1, MIN_WALL / res, MIN_GAP / res)
    out = np.zeros_like(labels)
    for r0, r1 in zip(rows, rows[1:]):
        for c0, c1 in zip(cols, cols[1:]):
            out[r0:r1, c0:c1] = np.bincount(full[r0:r1, c0:c1].ravel()).argmax()
    return out


def straight_walls(plan, state):
    """The wall cells of a straightened plan. Doorways the car saw stay open."""
    wall = np.zeros(plan.shape, bool)
    for axis in (0, 1):
        other = _shift(plan, 1, axis)
        edge = plan != other
        free = np.ones(plan.shape, bool)
        for k in range(-3, 3):
            free &= _shift(state == 0, k, axis)
        door = edge & free & (plan > 0) & (other > 0)
        door = _long_runs(door, 1 - axis, MIN_DOOR)
        edge &= ~door
        wall |= edge | _shift(edge, -1, axis)
    return wall
