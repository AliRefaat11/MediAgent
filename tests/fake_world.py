"""Offline stand-in for the simulated flat (no Webots, no AI models).

A perfect 2D car in the true floor plan of the Webots flat, with depth pictures
rendered from it (as Depth Anything-style inverse depth) and fake face and person
detections. Ported from the Webots project's stage1/fake_world.py. Only for
checking that the code runs and makes sensible choices; Webots remains the real
test, and offline results are always rosier.
"""
from __future__ import annotations

import json
import math
import queue
from pathlib import Path

import numpy as np
from PIL import Image

from backend.navigator import mapper

DATA = Path(__file__).resolve().parent / "data" / "flat"
LABEL = {"Sofa": "couch", "Bed": "bed", "Fridge": "refrigerator", "Oven": "oven", "Table": "dining table",
         "Toilet": "toilet", "BathroomSink": "sink", "PottedTree": "potted plant",
         "WoodenChair": "chair", "Armchair": "chair"}
FACE_UP_M = 1.55          # face centre above the camera (standing person)


class World:
    def __init__(self):
        self.meta = json.loads((DATA / "rooms.json").read_text())
        self.gt = np.asarray(Image.open(DATA / "ground_truth.png"))
        self.res = self.meta["resolution_m"]
        self.x0, self.y0 = self.meta["origin_m"]
        self.people = {}      # name -> (x, y, facing rad), world frame

    def occ(self, x, y):
        c = int((x - self.x0) / self.res)
        r = self.gt.shape[0] - 1 - int((y - self.y0) / self.res)
        if not (0 <= r < self.gt.shape[0] and 0 <= c < self.gt.shape[1]):
            return True
        return self.gt[r, c] != 255

    def ray(self, x, y, a, maxr=6.0, step=0.02):
        d = 0.0
        while d < maxr:
            if self.occ(x + d * math.cos(a), y + d * math.sin(a)):
                return d
            d += step
        return maxr


class OfflineCar:
    """Car interface of navigator.car.Car with perfect odometry. frame() returns the true pose."""

    def __init__(self, world):
        self.w = world
        dk = world.meta["dock_pose"]
        self.dock = (dk["x"], dk["y"], math.radians(dk["heading_deg"]))
        self.true = list(self.dock)
        self.sonar = queue.Queue()
        self.band = None
        self.truth = None
        self.tilt_deg = 0.0
        self.calls = 0

    def pose(self):        # odometry frame (perfect odometry here)
        dx, dy = self.true[0] - self.dock[0], self.true[1] - self.dock[1]
        h = -self.dock[2]
        return (dx * math.cos(h) - dy * math.sin(h), dx * math.sin(h) + dy * math.cos(h),
                math.atan2(math.sin(self.true[2] - self.dock[2]), math.cos(self.true[2] - self.dock[2])))

    @property
    def sonar_ahead(self):
        x, y, a = self.true
        return min(4.0, self.w.ray(x + 0.095 * math.cos(a), y + 0.095 * math.sin(a), a, 4.0))

    def fresh_sonar_ahead(self, since, timeout=1.5):
        return self.sonar_ahead

    def turn(self, deg):
        self.true[2] += math.radians(deg)
        return {"result": "done", "turned_deg": deg}

    def tilt(self, deg):
        self.tilt_deg = max(-30.0, min(45.0, float(deg)))
        return {"result": "done", "angle_deg": self.tilt_deg}

    def motion(self, timeout=None, **command):
        return {"result": "done"}

    def call_patient(self):
        self.calls += 1

    def forward(self, m, speed=0.15):
        if m < 0:                                  # reversing: no sonar behind, just move
            self.true[0] += m * math.cos(self.true[2])
            self.true[1] += m * math.sin(self.true[2])
            return {"result": "done", "travelled_m": -m}
        done = 0.0
        while done < m:
            x, y, a = self.true
            ahead = self.w.ray(x + 0.095 * math.cos(a), y + 0.095 * math.sin(a), a, 0.5)
            if ahead < 0.2 and done > 0.0 or ahead < 0.12:
                return {"result": "obstacle", "ahead_m": round(ahead, 2), "travelled_m": done}
            stp = min(0.02, m - done)
            self.true[0] += stp * math.cos(a)
            self.true[1] += stp * math.sin(a)
            done += stp
        return {"result": "done", "travelled_m": done}

    def frame(self):
        return tuple(self.true)

    frame_hi = frame


def make_perceive(world, cam=mapper.CAMERA):
    fx, fy, cx, cy = mapper.intrinsics(cam)
    W, H = cam["width"], cam["height"]
    furn = world.meta["furniture"]

    def perceive(true_pose):
        x, y, th = true_pose
        camx, camy = x + cam["forward_m"] * math.cos(th), y + cam["forward_m"] * math.sin(th)
        z = np.zeros((H, W), np.float32)
        _xr, down, fwd = mapper._rays(H, W, cam)
        down, fwd = down[:, 0], fwd[:, 0]
        with np.errstate(divide="ignore"):
            zf = np.where(down > 0, cam["height_m"] / np.maximum(down, 1e-6), np.inf)
        for u in range(W):
            rel = -math.atan2(u - cx, fx)
            r = world.ray(camx, camy, th + rel)
            zo = r * math.cos(rel) / fwd                 # wall: forward distance -> depth along the axis
            z[:, u] = np.where(zf < zo, zf, zo)
        # like Depth Anything: inverse depth with an unknown scale and offset (1/z = a*d + b, b > 0)
        disp = np.maximum(2.0 / np.maximum(z, 0.05) - 0.3 + np.random.normal(0, 0.01, z.shape), 0.01).astype(np.float32)
        objs = []
        for f in furn:
            dx, dy = f["x"] - camx, f["y"] - camy
            dist = math.hypot(dx, dy)
            rel = math.atan2(math.sin(math.atan2(dy, dx) - th), math.cos(math.atan2(dy, dx) - th))
            if abs(rel) > cam["hfov_rad"] / 2 or dist > 3.5:
                continue
            if world.ray(camx, camy, th + rel) < dist - 1.1:      # big furniture: centre is deep inside
                continue
            u = cx - fx * math.tan(rel)
            half = fx * 0.3 / max(dist, 0.3)
            p = math.radians(cam.get("pitch_deg", 0.0))
            dn = cam["height_m"] / max(dist - 0.3, 0.2)
            vb = min(H - 1, cy + fy * (dn - math.sin(p)) / math.cos(p))
            objs.append({"label": LABEL[f["type"]], "conf": 0.8,
                         "box": [max(0, u - half), max(0, vb - 2 * half), min(W - 1, u + half), vb]})
        return disp, objs
    return perceive


class FakeVision:
    """faces / embed / similarity / objects for OfflineCar pictures (the true car pose).

    A face shows when the person is in the camera's view, nothing solid is in
    between, they face the car within 80 degrees and the face fits in the picture
    at the car's current camera tilt. The patient matches with 0.8, anyone else 0.2.
    """

    def __init__(self, world, car, cam=mapper.CAMERA):
        self.w, self.car, self.cam = world, car, cam
        self.fx, _fy, self.cx, self.cy = mapper.intrinsics(cam)

    def _seen(self, pose):
        x, y, th = pose
        camx = x + self.cam["forward_m"] * math.cos(th)
        camy = y + self.cam["forward_m"] * math.sin(th)
        out = []
        for name, (px, py, facing) in self.w.people.items():
            dist = math.hypot(px - camx, py - camy)
            to = math.atan2(py - camy, px - camx)
            rel = math.atan2(math.sin(to - th), math.cos(to - th))
            if abs(rel) > self.cam["hfov_rad"] / 2 or dist < 0.3:
                continue
            if self.w.ray(camx, camy, to, maxr=dist) < dist - 0.25:
                continue                                         # wall or furniture in between
            u = self.cx - self.fx * math.tan(rel)
            out.append((name, dist, to, facing, u))
        return out

    def faces(self, img, conf=0.4):
        found = []
        tilt = math.radians(self.car.tilt_deg)
        for name, dist, to, facing, u in self._seen(img):
            back = math.atan2(math.sin(to + math.pi - facing), math.cos(to + math.pi - facing))
            if abs(back) > math.radians(80):
                continue                                         # their back is to the car
            up = math.atan2(FACE_UP_M, dist) - tilt
            v = self.cy - self.fx * math.tan(up)
            half = 0.075 * self.fx / math.hypot(dist, FACE_UP_M)
            if not (half <= v <= 2 * self.cy - half):
                continue                                         # face above or below the picture
            found.append({"conf": 0.9, "box": [u - half, v - half, u + half, v + half], "who": name})
        return found

    def embed(self, img, box):
        for f in self.faces(img):
            if abs(f["box"][0] - box[0]) < 1e-6:
                return f["who"]
        return None

    def similarity(self, emb):
        return 0.8 if emb == "patient" else 0.2

    def objects(self, img, conf=0.35):
        out = []
        for _name, dist, _to, _facing, u in self._seen(img):
            half = 0.225 * self.fx / dist
            out.append({"label": "person", "conf": 0.9, "box": [u - half, 5, u + half, 2 * self.cy - 1]})
        return out


def odom_to_world(car, x, y):
    dx, dy, h = car.dock
    return dx + x * math.cos(h) - y * math.sin(h), dy + x * math.sin(h) + y * math.cos(h)
