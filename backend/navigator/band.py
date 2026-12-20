"""The patient's band: guess where the patient is from its BLE signal strength (RSSI).

The car's ESP32 hears the band's Bluetooth adverts and reports how strong they are
(mediagent/robot/band, {"rssi": -67}). Stronger = nearer, and every wall in between
makes it weaker. One reading only says "about this far, somewhere"; readings taken at
many places while the car drives around narrow it down, like a game of hot-and-cold.

This keeps a probability for every free floor cell of the map:
    expected rssi = TX_DBM - 20*log10(distance) - WALL_DB * (walls on the straight line)
and each reading makes cells that fit it more likely. Readings are averaged per spot
(within SPOT_M) first, which removes most of the noise and keeps it fast.

It is only a helper: the camera and the face check still decide who the patient is.
"""
import math

import numpy as np

TX_DBM = -59.0          # rssi at 1 m (calibrate on the real band: hold it 1 m from the car)
WALL_DB = 8.0           # loss per wall
SIGMA_DB = 6.0          # how wrong the model can be for one averaged reading (body, furniture)
SPOT_M = 0.35           # readings taken within this distance are averaged together
CELL_M = 0.2            # resolution of the guess
MAX_WALLS = 3


class BandLocator:
    def __init__(self, grid):
        self.g = grid
        st = grid.plan_state()
        self.wall = st == 1
        free = (st == 0) | (st == 2)
        step = max(1, int(round(CELL_M / grid.res)))
        rows, cols = np.nonzero(free)
        keep = (rows % step == 0) & (cols % step == 0)
        self.cells = np.stack([rows[keep], cols[keep]], 1)
        self.xy = np.array([grid.xy(r, c) for r, c in self.cells])
        self.logp = np.zeros(len(self.cells))
        self.spots = []          # [x, y, sum_rssi, n]
        self.used = 0            # readings folded in
        self.n_spots_used = 0
        self._done = {}          # spot index -> n readings already folded in

    # ------------------------------------------------ readings
    def add(self, rssi, pose):
        x, y = pose[0], pose[1]
        for s in self.spots:
            if math.hypot(s[0] - x, s[1] - y) < SPOT_M:
                s[2] += rssi
                s[3] += 1
                return
        self.spots.append([x, y, rssi, 1])

    def drain(self, q):
        n = 0
        while not q.empty():
            self.add(*q.get())
            n += 1
        return n

    def walls_from(self, x, y):
        """Number of walls (runs of occupied cells) on the line from (x, y) to every cell."""
        g = self.g
        r0, c0 = g.cell(x, y)
        dr = self.cells[:, 0] - r0
        dc = self.cells[:, 1] - c0
        n = int(max(np.abs(dr).max(initial=1), np.abs(dc).max(initial=1)))
        t = np.linspace(0, 1, n + 1)[None, :]
        rr = np.clip(np.round(r0 + dr[:, None] * t).astype(int), 0, self.wall.shape[0] - 1)
        cc = np.clip(np.round(c0 + dc[:, None] * t).astype(int), 0, self.wall.shape[1] - 1)
        hit = self.wall[rr, cc]
        # a wall starts where the line enters occupied cells
        starts = hit[:, 1:] & ~hit[:, :-1]
        return np.minimum(starts.sum(1), MAX_WALLS)

    def update(self, q=None):
        """Fold new readings into the guess. Each spot is (re)counted with its latest average."""
        if q is not None:
            self.drain(q)
        changed = False
        for i, s in enumerate(self.spots):
            old = self._done.get(i)
            if old == s[3]:
                continue
            x, y, tot, n = s
            exp = self.expected(x, y, i)
            sig2 = SIGMA_DB ** 2 + 16.0 / n          # noise ~4 dB per reading, averages out
            ll = -((tot / n) - exp) ** 2 / (2 * sig2)
            if old is not None:
                self.logp -= self._ll[i]
            else:
                self.n_spots_used += 1
            self.logp += ll
            self._ll[i] = ll
            self._done[i] = s[3]
            changed = True
        return changed

    _ll = None

    def expected(self, x, y, i):
        if self._ll is None:
            self._ll, self._exp = {}, {}
        if i not in self._exp:
            d = np.maximum(np.hypot(self.xy[:, 0] - x, self.xy[:, 1] - y), 0.3)
            self._exp[i] = TX_DBM - 20 * np.log10(d) - WALL_DB * self.walls_from(x, y)
        return self._exp[i]

    # ------------------------------------------------ answers
    def prob(self):
        p = np.exp(self.logp - self.logp.max())
        return p / p.sum()

    def ready(self, min_spots=3):
        return self.n_spots_used >= min_spots

    def best(self):
        """(x, y, share of probability within 1 m of it)."""
        p = self.prob()
        # smooth: the spot whose 1 m neighbourhood holds the most probability
        k = int(np.argmax(p))
        d = np.hypot(self.xy[:, 0] - self.xy[k, 0], self.xy[:, 1] - self.xy[k, 1])
        near = d < 1.0
        w = p[near]
        cx, cy = (self.xy[near] * w[:, None]).sum(0) / w.sum()
        return float(cx), float(cy), float(w.sum())

    def mass_near(self, x, y, r=1.0):
        p = self.prob()
        return float(p[np.hypot(self.xy[:, 0] - x, self.xy[:, 1] - y) < r].sum())

    def mass_seen_from(self, x, y, lo, hi):
        """Probability that the patient stands where a look-out at (x, y) can see them."""
        p = self.prob()
        d = np.hypot(self.xy[:, 0] - x, self.xy[:, 1] - y)
        ok = (d >= lo * 0.6) & (d <= hi)
        if not ok.any():
            return 0.0
        clear = self.walls_from(x, y) == 0
        return float(p[ok & clear].sum())
