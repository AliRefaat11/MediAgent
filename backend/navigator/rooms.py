"""Stage 1 rooms: split the free space into rooms and name them from YOLO furniture votes.

1. Split: doorways are gaps in straight walls. "Closing" the walls with straight lines up to
   DOOR_MAX long (along the map's two axes, which follow the walls because the car starts
   square to them) shuts every doorway. What stays connected is one room. Small pieces
   (behind furniture, corners) join the room they touch. Then the doorway cells go back to
   the nearest room.
2. Name: every furniture detection (bed, couch, refrigerator, toilet ...) was placed on the
   map from its picture column and depth. Each room takes the name with most votes.
"""
from collections import Counter, deque

import numpy as np

DOOR_MAX = 1.2        # m. Doorways are 0.9 m; close wall gaps up to this length
MIN_ROOM_M2 = 2.0
WALL_MIN = 0.4       # m. A straight wall piece must be at least this long


def _shift(m, k, axis):
    """Shift without wrap-around."""
    out = np.zeros_like(m)
    n = m.shape[axis]
    if k == 0:
        return m.copy()
    src = [slice(None)] * 2
    dst = [slice(None)] * 2
    if k > 0:
        src[axis], dst[axis] = slice(0, n - k), slice(k, n)
    else:
        src[axis], dst[axis] = slice(-k, n), slice(0, n + k)
    out[tuple(dst)] = m[tuple(src)]
    return out


def _long_runs(mask, axis, minlen):
    """Cells that belong to a straight run of at least minlen cells along axis."""
    start = mask.copy()
    for k in range(1, minlen):
        start &= _shift(mask, -k, axis)
    out = start.copy()
    for k in range(1, minlen):
        out |= _shift(start, k, axis)
    return out


def _close_doorways(occ, gap, minwall):
    """Fill gaps up to `gap` cells between two straight wall pieces on the same line."""
    filled = occ.copy()
    for axis, across in ((1, 0), (0, 1)):          # walls along x, then walls along y
        solid = occ | (_shift(occ, 1, axis) & _shift(occ, -1, axis))      # bridge 1-cell holes
        wall = _long_runs(solid, axis, minwall)
        wall = wall | _shift(wall, 1, across) | _shift(wall, -1, across)  # allow 1-cell wiggle
        before = np.zeros_like(occ)
        after = np.zeros_like(occ)
        for k in range(1, gap + 1):
            before |= _shift(wall, k, axis)
            after |= _shift(wall, -k, axis)
        filled |= before & after
    return filled


def _components(mask):
    lab = np.zeros(mask.shape, np.int32)
    n = 0
    for r, c in zip(*np.nonzero(mask)):
        if lab[r, c]:
            continue
        n += 1
        q = deque([(r, c)])
        lab[r, c] = n
        while q:
            a, b = q.popleft()
            for x, y in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
                if 0 <= x < mask.shape[0] and 0 <= y < mask.shape[1] and mask[x, y] and not lab[x, y]:
                    lab[x, y] = n
                    q.append((x, y))
    return lab, n


def _grow(labels, allowed):
    q = deque(zip(*np.nonzero(labels)))
    while q:
        a, b = q.popleft()
        for x, y in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
            if 0 <= x < labels.shape[0] and 0 <= y < labels.shape[1] and allowed[x, y] and not labels[x, y]:
                labels[x, y] = labels[a, b]
                q.append((x, y))
    return labels


def segment(state, res):
    free = state == 0
    closed = _close_doorways(state == 1, int(round(DOOR_MAX / res)), int(round(WALL_MIN / res)))
    lab, n = _components(free & ~closed)
    sizes = np.bincount(lab.ravel(), minlength=n + 1)
    big = [i for i in range(1, n + 1) if sizes[i] * res * res >= MIN_ROOM_M2]
    labels = np.where(np.isin(lab, big), lab, 0).astype(np.int32)
    labels = _grow(labels, free)            # small pieces and doorway cells join the nearest room
    return labels, big


def name_rooms(labels, ids, votes, grid):
    """votes: list of (room_name, x, y) in the odom frame. Returns {id: (name, Counter)}."""
    result = {}
    for i in ids:
        result[i] = ["unknown", Counter()]
    for name, x, y in votes:
        r, c = grid.cell(x, y)
        # a piece of furniture sits on occupied cells: use the nearest labelled cell
        best = None
        for d in range(0, 12):
            for dr in range(-d, d + 1):
                for dc in (-d, d) if abs(dr) != d else range(-d, d + 1):
                    a, b = r + dr, c + dc
                    if 0 <= a < labels.shape[0] and 0 <= b < labels.shape[1] and labels[a, b] in result:
                        best = labels[a, b]
                        break
                if best:
                    break
            if best:
                break
        if best:
            result[best][1][name] += 1
    for i, (nm, cnt) in result.items():
        if cnt:
            result[i][0] = cnt.most_common(1)[0][0]
    return result


def room_box(labels, i, grid):
    rs, cs = np.nonzero(labels == i)
    x0, y0 = grid.xy(rs.min(), cs.min())
    x1, y1 = grid.xy(rs.max(), cs.max())
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]
