"""Stage 1 mapper: camera depth + car pose -> 2D occupancy grid.

How one frame becomes map cells:
  1. Depth Anything V2 (relative) gives a value per pixel that grows as things get nearer
     (inverse depth, up to an unknown scale and offset).
  2. Floor fix: the floor in front of the car is flat and the camera height is known, so
     every floor pixel's true distance is known from its row. We fit
         1 / distance = a * depth_value + b
     on those floor pixels. That turns the whole picture into metres. The sonar reading
     straight ahead is used as a check (and as the fallback scale).
  3. Each pixel becomes a 3D point. Points 4 cm - 1.2 m above the floor are obstacles
     (the car could hit them), points near the floor are free floor.
  4. For each picture column, the cells along the ray up to the nearest obstacle become
     "free" and the obstacle cell becomes "occupied" (log-odds, so repeated views win).

Frames: the grid is in the ODOMETRY frame (0,0 = dock, x = the car's start direction),
because that is all the real car knows. Scoring converts it to the flat's frame.
"""
import math

import numpy as np
from PIL import Image

# ---------------------------------------------------------------- camera
# Webots: Camera fieldOfView 1.05 rad, 320 x 240, 0.156 m above the floor, 0.108 m in
# front of the car centre. For the real ESP32-CAM, measure these and change them.
# The camera sits low on an SG90 tilt servo: level (pitch_deg 0) for map pictures, tilted up
# (explore.TILT_UP_DEG) for furniture and faces. pitch_deg > 0 would point it below level.
CAMERA = {"width": 320, "height": 240, "hfov_rad": 1.05, "height_m": 0.156, "forward_m": 0.108, "pitch_deg": 0.0}
SONAR = {"forward_m": 0.095}      # the distance sensor, in front of the car centre

L_FREE, L_OCC, L_MIN, L_MAX = -0.25, 0.5, -3.0, 3.5     # log-odds steps and limits
# a wall needs two agreeing pictures (2 x 0.5 > 0.6), so one bad depth guess cannot draw it
OBST_MIN_H, OBST_MAX_H = 0.04, 1.2                       # what counts as an obstacle (m)
MAX_RANGE = 3.5                                           # trust obstacles up to this far (m)
FREE_MAX = 2.0                                            # mark floor free at most this far (m)
OVERHANG_MIN_H, OVERHANG_MAX_H = 0.18, 0.40
OVERHANG_VOTES = 3
# an obstacle whose lowest edge is between these heights is a bed or sofa frame: the car could
# squeeze under it and get trapped (run 15), so its edge becomes a permanent wall. Tables and
# chairs (0.45 m and up) are left out: marking them closed the kitchen in replay.


class Ranges(list):
    """column_ranges() result: a list of (bearing, hit, free), plus .overhang (bool per column)."""
    overhang = ()
MIN_FLOOR_PIXELS = 3000                                   # fewer: the floor fit is not trusted
SONAR_MAX_ECHO_M = 3.0                                    # farther sonar echoes are too unreliable
MIN_SLOPE, MAX_OFFSET = 0.1, 1.0                          # outside these the floor fit has collapsed


def intrinsics(cam=CAMERA):
    fx = (cam["width"] / 2) / math.tan(cam["hfov_rad"] / 2)
    return fx, fx, cam["width"] / 2 - 0.5, cam["height"] / 2 - 0.5     # fx, fy, cx, cy


def resize_depth(depth, w, h):
    if depth.shape == (h, w):
        return depth.astype(np.float32)
    return np.asarray(Image.fromarray(depth.astype(np.float32), mode="F").resize((w, h), Image.BILINEAR))


def _rays(h, w, cam):
    """Per pixel: (right, down, forward) parts of the ray for depth 1 along the optical axis,
    in the level car frame (the camera is pitched down by cam["pitch_deg"])."""
    fx, fy, cx, cy = intrinsics(cam)
    p = math.radians(cam.get("pitch_deg", 0.0))
    yr = (np.arange(h, dtype=np.float32)[:, None] - cy) / fy
    xr = (np.arange(w, dtype=np.float32)[None, :] - cx) / fx
    down = yr * math.cos(p) + math.sin(p)
    fwd = math.cos(p) - yr * math.sin(p)
    return np.broadcast_to(xr, (h, w)), np.broadcast_to(down, (h, w)), np.broadcast_to(fwd, (h, w))


def geometry(z, cam=CAMERA):
    """Depth (along the optical axis) -> height above the floor and distance along the floor."""
    h, w = z.shape
    xr, down, fwd = _rays(h, w, cam)
    height = cam["height_m"] - down * z
    ground = np.hypot(fwd * z, xr * z)
    return height, ground


def to_metres(depth, kind="relative", sonar_m=None, cam=CAMERA):
    """Convert a depth model output to metres. Returns (metres HxW, info dict)."""
    h, w = depth.shape
    if kind == "metric":
        return depth.astype(np.float32), {"method": "metric"}
    _xr, down, _f = _rays(h, w, cam)
    with np.errstate(divide="ignore"):
        floor_z = np.where(down > 0.015, cam["height_m"] / np.maximum(down, 1e-6), np.nan)   # metres
    # start with the bottom rows (almost always floor), then refit on all floor-like pixels
    sel = np.zeros_like(depth, dtype=bool)
    sel[int(h * 0.8):, :] = True
    finite = np.isfinite(depth)
    depth = np.where(finite, depth, 0).astype(np.float32)
    sel &= finite
    a = b = None
    for _ in range(3):
        d, inv = depth[sel], 1.0 / floor_z[sel]
        if d.size < 50:
            break
        A = np.stack([d, np.ones_like(d)], 1)
        (a, b), *_ = np.linalg.lstsq(A, inv, rcond=None)
        pred = a * depth + b
        ok = np.isfinite(floor_z) & (pred > 0)
        resid = np.abs(1.0 / np.where(ok, pred, np.nan) - floor_z) / floor_z
        sel = ok & finite & (resid < 0.12) & (floor_z < 3.0)
    info = {"method": "floor", "a": None if a is None else float(a), "b": None if b is None else float(b),
            "floor_pixels": int(sel.sum())}
    # a tiny slope with a large offset means the fit collapsed (close wall filling the picture):
    # every pixel would come out at the same ~0.45 m and draw a fake ring of walls
    if a is None or a < MIN_SLOPE or b < 0 or b > MAX_OFFSET or sel.sum() < MIN_FLOOR_PIXELS:
        # fallback: scale only, from the sonar straight ahead (needs a sonar reading)
        c = depth[h // 2 - 3:h // 2 + 3, w // 2 - 3:w // 2 + 3].mean()
        if not sonar_m or sonar_m >= 3.5 or c <= 0:      # 4 m = no echo: nothing to scale by
            return None, {**info, "method": "failed", "sonar_m": sonar_m}   # details kept for replay
        a, b = 1.0 / (sonar_m * c), 0.0
        info = {"method": "sonar", "a": float(a), "b": 0.0}
    with np.errstate(divide="ignore", invalid="ignore"):
        z = 1.0 / (a * depth + b)
    z[~np.isfinite(z) | (z <= 0)] = np.inf
    if sonar_m and sonar_m < 3.5:
        # the sonar measures the nearest thing in a ~15 degree cone straight ahead: compare
        # with the nearest depth in the same cone, and fix the overall scale if they disagree
        fx = intrinsics(cam)[0]
        half = int(fx * math.tan(math.radians(7.5)))
        hgt, gnd = geometry(z, cam)
        hgt, gnd = hgt[:, w // 2 - half:w // 2 + half], gnd[:, w // 2 - half:w // 2 + half]
        band = gnd[(hgt > 0.04) & (hgt < 0.3) & np.isfinite(gnd)]          # what the sonar can hit
        ahead = float(np.percentile(band, 5)) if band.size else None
        info["sonar_m"] = round(sonar_m, 3)
        if ahead:
            info["depth_ahead_m"] = round(ahead, 3)
            k = sonar_m / ahead
            # only scale DOWN: the sonar found something nearer than the picture says, so the
            # picture is too far (that is what makes free space leak through walls). If the
            # sonar reads farther, it may simply have missed a thin or side object.
            if k < 0.85:
                z = z * max(0.5, k)
                info["sonar_scale"] = round(k, 2)
            elif k > 1.3:
                # the picture says the wall ahead is much nearer than the sonar does: the depth
                # guess is off for this picture, so it may clear floor but must not draw walls
                info["walls_trusted"] = False
    return z.astype(np.float32), info


def column_ranges(z, cam=CAMERA):
    """Per picture column: (bearing rad, left = +; nearest obstacle distance or None, free distance)."""
    h, w = z.shape
    fx, fy, cx, cy = intrinsics(cam)
    height, ground = geometry(z, cam)
    obst = (height > OBST_MIN_H) & (height < OBST_MAX_H) & (ground < MAX_RANGE)
    floor = (np.abs(height) <= OBST_MIN_H) & (ground < MAX_RANGE)
    out, over = Ranges(), []
    for c in range(w):
        bearing = -math.atan2(c - cx, fx)
        o = ground[obst[:, c], c]
        f = ground[floor[:, c], c]
        hit = float(np.percentile(o, 5)) if o.size >= 3 else None
        free = min(float(f.max()), FREE_MAX) if f.size else 0.0
        ov = False
        if hit is not None:
            # overhang: everything near the hit is well off the floor, and floor shows beyond it
            near = obst[:, c] & (ground[:, c] < hit + 0.10)
            # (only close by, and only when the floor is seen right up to the edge, so it is not
            # just the bottom of a wall hidden behind something nearer)
            ov = bool(hit < 1.2 and near.any() and OVERHANG_MIN_H < height[near, c].min() < OVERHANG_MAX_H
                      and ((f > hit - 0.25) & (f < hit)).sum() >= 3 and (f > hit + 0.3).sum() >= 3)
            free = hit
        out.append((bearing, hit, free))
        over.append(ov)
    out.overhang = over
    return out


class Grid:
    def __init__(self, size_m=16.0, res=0.05):
        self.res = res
        self.n = int(size_m / res)
        self.origin = -size_m / 2                        # odom (0,0) in the middle
        self.logodds = np.zeros((self.n, self.n), np.float32)   # [row = y, col = x]
        self.seen = np.zeros((self.n, self.n), bool)
        self.over_n = np.zeros((self.n, self.n), np.int16)  # pictures that saw a bed/sofa edge here
        self.hard = np.zeros((self.n, self.n), bool)
        self.trail = np.zeros((self.n, self.n), bool)    # where the car centre has driven     # where the car itself got stopped: never cleared

    def cell(self, x, y):
        return int((y - self.origin) / self.res), int((x - self.origin) / self.res)

    def xy(self, r, c):
        return self.origin + (c + 0.5) * self.res, self.origin + (r + 0.5) * self.res

    def inside(self, r, c):
        return 0 <= r < self.n and 0 <= c < self.n

    def _ray(self, x0, y0, x1, y1):
        r0, c0 = self.cell(x0, y0)
        r1, c1 = self.cell(x1, y1)
        k = max(abs(r1 - r0), abs(c1 - c0), 1)
        rs = np.round(np.linspace(r0, r1, k + 1)).astype(int)
        cs = np.round(np.linspace(c0, c1, k + 1)).astype(int)
        return rs, cs

    def add_ray(self, x0, y0, bearing, free_m, hit_m):
        """bearing in the odom frame (rad)."""
        end = hit_m if hit_m is not None else free_m
        if end <= 0.05:
            return
        x1, y1 = x0 + end * math.cos(bearing), y0 + end * math.sin(bearing)
        rs, cs = self._ray(x0, y0, x1, y1)
        ok = (rs >= 0) & (rs < self.n) & (cs >= 0) & (cs < self.n)
        rs, cs = rs[ok], cs[ok]
        if hit_m is not None and len(rs):
            # free space stops ~10 cm before the hit, so rays that graze a wall do not erase it
            keep = max(0, len(rs) - 1 - int(round(0.10 / self.res)))
            fr, fc = rs[:keep], cs[:keep]
            self.logodds[rs[-1], cs[-1]] = min(L_MAX, self.logodds[rs[-1], cs[-1]] + L_OCC)
            self.seen[rs[-1], cs[-1]] = True
        else:
            fr, fc = rs, cs
        self.logodds[fr, fc] = np.maximum(L_MIN, self.logodds[fr, fc] + L_FREE)
        self.seen[fr, fc] = True

    def add_frame(self, pose, ranges, cam=CAMERA, step=2, walls=True):
        """pose = (x, y, heading rad) of the car centre in the odom frame.
        walls=False: only clear floor (up to 80% of the hit), add no walls."""
        x, y, th = pose
        cxw = x + cam["forward_m"] * math.cos(th)
        cyw = y + cam["forward_m"] * math.sin(th)
        over = getattr(ranges, "overhang", ())
        for i in range(0, len(ranges), step):
            bearing, hit, free = ranges[i]
            if not walls:
                hit, free = None, (0.8 * hit if hit is not None else free)
            self.add_ray(cxw, cyw, th + bearing, free, hit)
            if walls and hit is not None and i < len(over) and over[i] and hit < 2.0:
                # the edge of a bed / sofa / table: keep the car out from under it for good
                r, c = self.cell(cxw + hit * math.cos(th + bearing), cyw + hit * math.sin(th + bearing))
                if self.inside(r, c):
                    # only after several pictures agree: one bad depth guess near a doorway
                    # must not close it for good
                    self.over_n[r, c] += 1
                    if self.over_n[r, c] >= OVERHANG_VOTES:
                        self.logodds[r, c] = L_MAX
                        self.seen[r, c] = True
                        self.hard[r, c] = True

    def add_sonar(self, pose, angle_rad, metres, forward_m=None):
        x, y, th = pose
        forward_m = SONAR["forward_m"] if forward_m is None else forward_m
        sx, sy = x + forward_m * math.cos(th), y + forward_m * math.sin(th)
        # No echo (4 m) does NOT mean 4 m of open floor: a sonar beam that meets a wall at a
        # slant bounces away and never comes back. Only trust a real echo, and only nearby.
        if metres >= SONAR_MAX_ECHO_M:
            return
        self.add_ray(sx, sy, th + angle_rad, metres, metres)

    def first_wall(self, x0, y0, bearing, max_m):
        """Distance to the first occupied cell along a ray, or None."""
        rs, cs = self._ray(x0, y0, x0 + max_m * math.cos(bearing), y0 + max_m * math.sin(bearing))
        occ = self.seen & (self.logodds > 0.6)
        for i, (r, c) in enumerate(zip(rs, cs)):
            if not self.inside(r, c):
                return None
            if occ[max(r - 1, 0):r + 2, max(c - 1, 0):c + 2].any():     # thin walls: look one cell around
                return i * max_m / max(len(rs) - 1, 1)
        return None

    def mark_spot(self, x, y, radius_m=0.06):
        """Something small the car touched or nearly touched (chair or table leg): block it for good."""
        k = int(math.ceil(radius_m / self.res))
        r0, c0 = self.cell(x, y)
        for dr in range(-k, k + 1):
            for dc in range(-k, k + 1):
                r, c = r0 + dr, c0 + dc
                if self.inside(r, c) and (dr * dr + dc * dc) * self.res ** 2 <= radius_m ** 2 + 1e-9:
                    self.logodds[r, c] = L_MAX
                    self.seen[r, c] = True
                    self.hard[r, c] = True

    def mark_blocked(self, pose, ahead_m):
        """The car's own safety stop: something is ahead_m in front of the sonar."""
        x, y, th = pose
        d = SONAR["forward_m"] + max(ahead_m, 0.05)
        # block a patch the car's width and 25 cm deep, for good: the camera may see open floor
        # there (under a bed), but the car has proved it cannot pass
        for fwd in np.arange(0.0, 0.251, self.res):
            for side in np.arange(-0.15, 0.151, self.res):
                px = x + (d + fwd) * math.cos(th) - side * math.sin(th)
                py = y + (d + fwd) * math.sin(th) + side * math.cos(th)
                r, c = self.cell(px, py)
                if self.inside(r, c):
                    self.logodds[r, c] = L_MAX
                    self.seen[r, c] = True
                    self.hard[r, c] = True

    def add_trail(self, x0, y0, x1, y1):
        """The car drove from (x0, y0) to (x1, y1): that strip is floor it can use again."""
        n = max(1, int(math.hypot(x1 - x0, y1 - y0) / (self.res / 2)))
        for i in range(n + 1):
            r, c = self.cell(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n)
            if self.inside(r, c):
                self.trail[r, c] = True

    def plan_state(self):
        """state() for the planner: driven cells are 2 (always usable)."""
        s = self.state()
        s[self.trail] = 2
        return s

    # three-state view: 0 free, 1 occupied, -1 unknown
    def state(self):
        s = np.full(self.logodds.shape, -1, np.int8)
        s[self.seen & (self.logodds < -0.2)] = 0
        s[self.seen & (self.logodds > 0.6)] = 1
        s[self.hard] = 1
        return s

    def save_png(self, path):
        s = self.state()
        img = np.full(s.shape, 128, np.uint8)
        img[s == 0] = 255
        img[s == 1] = 0
        Image.fromarray(img[::-1]).save(path)        # flip so +y is up

    def to_dict(self):
        return {"resolution_m": self.res, "origin_m": [self.origin, self.origin], "size": self.n,
                "frame": "odometry (0,0 = dock, x = start heading)"}
