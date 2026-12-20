"""Heading check from straight walls.

Most rooms have walls that meet at right angles, and the map frame starts lined up with them
(the dock sits square against a wall). Gyro drift slowly turns the car's idea of "north".
After each 360-degree scan we take the wall points it saw, find the direction most of the
short wall pieces run in, and compare it with the nearest multiple of 90 degrees. The
difference is how far the heading has drifted.

Real flats: this needs walls that are mostly square to each other (true for almost every
apartment). A room with a slanted wall just gives a weak peak, and then nothing changes.
"""
import math
import numpy as np

MAX_FIX_DEG = 8.0      # never believe a bigger drift than this from one scan
MIN_FIX_DEG = 1.0      # smaller differences are noise: leave the heading alone
MIN_STRENGTH = 0.40    # share of wall length that must agree (within 3 deg) with the peak
GAIN = 0.5             # apply half of each estimate: single scans are off by 1-2 deg
MAX_RANGE_M = 2.5      # far depth points are too noisy for directions
MAX_GAP_M = 0.12       # neighbouring columns further apart than this are different objects
MIN_PIECES_M = 4.0     # need at least this much wall in total


def wall_points(views):
    """views: list of (pose, ranges) with ranges from mapper.column_ranges.
    Returns lists of consecutive hit points per view, in the odom frame."""
    out = []
    for pose, ranges in views:
        x, y, th = pose
        pts = []
        for bearing, hit, _free in ranges:
            if hit is None or hit > MAX_RANGE_M:
                pts.append(None)
                continue
            a = th + bearing
            pts.append((x + hit * math.cos(a), y + hit * math.sin(a)))
        out.append(pts)
    return out


def estimate(views):
    """Heading drift in radians (add it to the heading to correct it), or None, plus info."""
    hist = np.zeros(90)                       # 1-degree bins of direction modulo 90
    total = 0.0
    for pts in wall_points(views):
        for i in range(len(pts) - 2):
            p, q = pts[i], pts[i + 2]
            if p is None or q is None or pts[i + 1] is None:
                continue
            d = math.hypot(q[0] - p[0], q[1] - p[1])
            if d < 0.02 or d > MAX_GAP_M:
                continue
            ang = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) % 90.0
            hist[int(ang) % 90] += d
            total += d
    info = {"wall_m": round(total, 2)}
    if total < MIN_PIECES_M:
        return None, info
    # smooth over +-3 degrees, wrapping round (89 is next to 0)
    k = np.ones(7)
    sm = np.convolve(np.concatenate([hist[-3:], hist, hist[:3]]), k, mode="valid")
    peak = int(np.argmax(sm))
    strength = sm[peak] / total
    # refine with a weighted mean around the peak
    idx = np.arange(peak - 3, peak + 4)
    w = hist[idx % 90]
    ang = float(np.sum((idx + 0.5) * w) / max(w.sum(), 1e-9))
    drift = ((ang + 45.0) % 90.0) - 45.0     # how far the walls sit from square
    info.update({"peak_deg": round(drift, 1), "strength": round(float(strength), 2)})
    if strength < MIN_STRENGTH or abs(drift) > MAX_FIX_DEG or abs(drift) < MIN_FIX_DEG:
        return None, info
    return -math.radians(drift), info
