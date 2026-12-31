"""The home map for the caregiver page: a picture, its rooms, and the names the caregiver gives them.

The names that the mapping run suggests come from furniture and can be wrong, so the caregiver
confirms or changes each one. Their names are kept in ``room_names.json`` next to the map, each
with a point inside its room. When the home is mapped again, a room that holds such a point gets
the old name as a suggestion. The same file keeps the caregiver's corrections (``map_edits``), which
belong to one mapping run and are dropped when the home is mapped again.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time

import numpy as np
from PIL import Image

from backend.navigator import map_edits
from backend.navigator import rooms as roomseg
from backend.navigator.search import load_grid, map_file

NAMES_FILE = "room_names.json"
MAX_NAME = 40
SCALE = 4                     # picture pixels per 5 cm map cell
PAD = 5                       # empty cells kept around the home
UNSEEN, FREE, WALL = (242, 246, 251, 0), (255, 255, 255, 255), (15, 36, 62, 255)
ROOM_COLOURS = [(191, 214, 243), (253, 224, 178), (190, 229, 200), (224, 204, 240),
                (250, 205, 212), (188, 230, 232), (238, 232, 176), (214, 219, 228)]


class NoMap(Exception):
    """There is no map yet."""


class MapChanged(Exception):
    """The home was mapped again since the caregiver opened the page."""


def _png(cells, box):
    r0, r1, c0, c1 = box
    image = Image.fromarray(cells[r0:r1, c0:c1][::-1])          # row 0 is the lowest y: flip
    out = io.BytesIO()
    image.resize(((c1 - c0) * SCALE, (r1 - r0) * SCALE), Image.NEAREST).save(out, "PNG")
    return out.getvalue()


def _box(seen):
    rows, cols = np.nonzero(seen)
    if rows.size == 0:
        raise NoMap("the map is empty")
    h, w = seen.shape
    return (max(int(rows.min()) - PAD, 0), min(int(rows.max()) + PAD + 1, h),
            max(int(cols.min()) - PAD, 0), min(int(cols.max()) + PAD + 1, w))


class HomeMap:
    """Reads the map in ``maps_dir``. Safe to use from several web requests at once."""

    def __init__(self, maps_dir):
        self.dir = str(maps_dir)
        self._lock = threading.Lock()
        self._cache = None

    # --------------------------------------------------------------- the map

    def _load(self):
        path = map_file(self.dir)
        if path is None:
            raise NoMap("the home has not been mapped yet")
        modified = os.stat(path).st_mtime_ns
        try:                      # a mapping run writes its rooms just after its map
            rooms_file = os.stat(os.path.join(self.dir, "explored_labels.npy")).st_mtime_ns
        except OSError:
            rooms_file = None
        stamp = f"{os.path.basename(path)}-{modified}"
        saved = self._saved()
        edits = saved.get("edits", []) if saved.get("stamp") == stamp else []
        straight = bool(saved.get("straight"))
        key = (path, modified, rooms_file, json.dumps(edits), straight)
        if self._cache and self._cache["key"] == key:
            return self._cache
        grid, name = load_grid(self.dir)
        state = np.load(path)
        state = np.where(state == 2, 0, state)                  # 2 = where the car drove
        labels, suggested = None, {}
        if name.startswith("explored_"):                        # the mapping run also saved its rooms
            try:
                labels = np.load(os.path.join(self.dir, "explored_labels.npy"))
                with open(os.path.join(self.dir, "explored_map.json"), encoding="utf-8") as f:
                    suggested = {int(r["id"]): r.get("suggested_name") or r["name"] for r in json.load(f)["rooms"]}
            except (OSError, ValueError, KeyError, TypeError):
                labels = None
        if labels is None or labels.shape != state.shape:
            labels, ids = roomseg.segment(state, grid.res)
            suggested = {int(i): "unknown" for i in ids}
        labels = np.where(np.isin(labels, list(suggested)), labels, 0)
        for edit in edits:
            labels = self._apply(labels, grid, edit)
        box = _box(state != -1)
        cells = np.zeros(state.shape + (4,), np.uint8)
        cells[:] = UNSEEN
        if straight:
            shown = map_edits.straighten(labels, grid.res)
            walls = map_edits.straight_walls(shown, state)
        else:
            shown, walls = labels, state == 1
            cells[state == 0] = FREE
        rooms = []
        for number, room_id in enumerate((int(i) for i in np.unique(labels) if i), start=1):
            inside = labels == room_id
            colour = ROOM_COLOURS[(number - 1) % len(ROOM_COLOURS)]
            cells[shown == room_id] = (*colour, 255)
            rows, cols = np.nonzero(inside)
            # the room's own cell nearest its middle: an L-shaped room's middle can lie outside it
            k = int(np.argmin((rows - rows.mean()) ** 2 + (cols - cols.mean()) ** 2))
            r, c = int(rows[k]), int(cols[k])
            x, y = grid.xy(r, c)
            guess = suggested.get(room_id, "unknown")
            rooms.append({
                "id": room_id, "number": number, "x": round(x, 2), "y": round(y, 2),
                "suggested": "" if guess == "unknown" else guess.replace("_", " ").capitalize(),
                "area_m2": round(float(inside.sum()) * grid.res ** 2, 1),
                "colour": "#%02x%02x%02x" % colour,
                "left_pct": round(100 * (c + 0.5 - box[2]) / (box[3] - box[2]), 2),
                "top_pct": round(100 * (box[1] - r - 0.5) / (box[1] - box[0]), 2),
            })
        cells[walls] = WALL
        dock_r, dock_c = grid.cell(0.0, 0.0)                    # the map starts at the dock
        dock = {"left_pct": round(100 * (dock_c + 0.5 - box[2]) / (box[3] - box[2]), 2),
                "top_pct": round(100 * (box[1] - dock_r - 0.5) / (box[1] - box[0]), 2)}
        self._cache = {"key": key, "stamp": stamp, "mapped_ts": modified / 1e9, "labels": labels, "grid": grid,
                       "rooms": rooms, "dock": dock, "png": _png(cells, box), "box": box,
                       "edits": edits, "straight": straight,
                       "version": hashlib.sha1(repr(key).encode()).hexdigest()[:12],
                       "width": (box[3] - box[2]) * SCALE, "height": (box[1] - box[0]) * SCALE}
        return self._cache

    @staticmethod
    def _apply(labels, grid, edit):
        a, b = (grid.cell(x, y) for x, y in edit["points"])
        if edit["action"] == "split":
            return map_edits.split(labels, a, b, grid.res)
        return map_edits.join(labels, int(labels[a]), int(labels[b]))

    def info(self) -> dict:
        with self._lock:
            return self._info()

    def _given(self, m):
        """The caregiver's names, ``{room id: name}``. After a join the first name in the file wins."""
        given = {}
        for item in self._saved().get("rooms", []):
            r, c = m["grid"].cell(item["x"], item["y"])
            if m["grid"].inside(r, c) and m["labels"][r, c]:
                given.setdefault(int(m["labels"][r, c]), item["name"])
        return given

    def _info(self):
        m = self._load()
        same_map = self._saved().get("stamp") == m["stamp"]
        given = self._given(m)
        rooms = [{**room, "name": given.get(room["id"], room["suggested"]),
                  "confirmed": same_map and room["id"] in given} for room in m["rooms"]]
        return {"stamp": m["stamp"], "version": m["version"], "mapped_ts": m["mapped_ts"], "rooms": rooms,
                "dock": m["dock"], "width": m["width"], "height": m["height"],
                "edits": len(m["edits"]), "straight": m["straight"]}

    def picture(self) -> bytes:
        with self._lock:
            return self._load()["png"]

    def live_picture(self, since: float = 0) -> bytes:
        """The unfinished map that a mapping run saves at every stop. ``since``: when that run
        started, so the picture of an earlier run is not shown."""
        path = os.path.join(self.dir, "explored_map.png")
        try:
            if os.path.getmtime(path) < since:
                raise NoMap("no picture yet")
            with Image.open(path) as image:
                grey = np.asarray(image.convert("L"))[::-1]
        except (OSError, SyntaxError) as exc:                    # missing, or being written right now
            raise NoMap("no picture yet") from exc
        cells = np.zeros(grey.shape + (4,), np.uint8)
        cells[:] = UNSEEN
        cells[grey == 255] = FREE
        cells[grey == 0] = WALL
        return _png(cells, _box(grey != 128))

    def newest_frame(self, since: float = 0) -> bytes | None:
        """The last picture that the mapping run started at ``since`` took."""
        try:
            files = [(e.stat().st_mtime, e.path) for e in os.scandir(os.path.join(self.dir, "frames"))
                     if e.name.endswith(".jpg")]
            files = [f for f in files if f[0] >= since and time.time() - f[0] > 0.3]      # not one being written
            with open(max(files)[1], "rb") as f:
                return f.read()
        except (OSError, ValueError):
            return None

    # ------------------------------------------- the names and corrections

    def _saved(self):
        try:
            with open(os.path.join(self.dir, NAMES_FILE), encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data):
        path = os.path.join(self.dir, NAMES_FILE)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        os.replace(path + ".tmp", path)

    def _check(self, stamp):
        m = self._load()
        if stamp != m["stamp"]:
            raise MapChanged
        return m

    def rename(self, stamp, names: dict) -> dict:
        """Save the caregiver's names, ``{room id: name}``. An empty name removes the label."""
        with self._lock:
            m = self._check(stamp)
            rooms = {room["id"]: room for room in m["rooms"]}
            now = {r["id"]: r["name"] for r in self._info()["rooms"] if r["confirmed"]}
            for room_id, name in names.items():
                if room_id in rooms:
                    now[room_id] = " ".join(name.split())[:MAX_NAME]
            self._save({"stamp": stamp, "straight": m["straight"], "edits": m["edits"], "rooms": [
                {"name": name, "x": rooms[i]["x"], "y": rooms[i]["y"]} for i, name in now.items() if name]})
            return self._info()

    def edit(self, stamp, action, points=(), on=False) -> dict:
        """One correction: ``split`` along a line, ``join`` the rooms at two points, ``straight``
        walls on or off, ``undo`` the last split or join, or ``reset`` them all.
        ``points`` are two ``(left, top)`` places in per cent of the picture."""
        with self._lock:
            m = self._check(stamp)
            saved = self._saved()
            names = saved.get("rooms", []) if saved.get("stamp") == stamp else [
                {"name": name, "x": room["x"], "y": room["y"]}
                for room in m["rooms"] if (name := self._given(m).get(room["id"]))]
            edits, straight = list(m["edits"]), m["straight"]
            if action in ("split", "join"):
                r0, r1, c0, c1 = m["box"]
                cells = [(r1 - 0.5 - top / 100 * (r1 - r0), c0 - 0.5 + left / 100 * (c1 - c0))
                         for left, top in points]
                cells = [(int(np.clip(round(r), r0, r1 - 1)), int(np.clip(round(c), c0, c1 - 1)))
                         for r, c in cells]
                edit = {"action": action,
                        "points": [[round(v, 3) for v in m["grid"].xy(r, c)] for r, c in cells]}
                self._apply(m["labels"], m["grid"], edit)       # raises BadEdit when it does not fit
                edits.append(edit)
                if action == "join":                            # the first room's name stays
                    first = m["labels"][cells[0]]
                    names = sorted(names, key=lambda n: m["labels"][m["grid"].cell(n["x"], n["y"])] != first)
            elif action == "undo":
                edits = edits[:-1]
            elif action == "reset":
                edits = []
            elif action == "straight":
                straight = bool(on)
            else:
                raise map_edits.BadEdit("unknown correction")
            self._save({"stamp": stamp, "straight": straight, "edits": edits, "rooms": names})
            return self._info()
