"""Stage 1 planner: frontiers (edge of the explored area) and A* paths on the grid."""
import heapq
import math

import numpy as np

TRAIL = 2                    # Grid.plan_state(): floor the car centre has driven over
ROBOT_RADIUS = 0.17          # car half-diagonal 0.15 m + 2 cm margin
COMFORT_M = 0.30             # try to keep this much room from walls (doorways, furniture)
CLEAR_PENALTY = 4.0          # how strongly paths keep to the middle of free space
MIN_FRONTIER = 10            # ignore frontier clusters smaller than this many cells (0.5 m)
VIEW_FROM_M = 0.6            # stop at most this far from a frontier to look at it


def inflate(occ, cells):
    """Grow obstacles by a disc of `cells` radius (pure numpy, no scipy needed)."""
    out = occ.copy()
    n = occ.shape[0]
    for dr in range(-cells, cells + 1):
        for dc in range(-cells, cells + 1):
            if dr * dr + dc * dc > cells * cells:
                continue
            src = occ[max(0, -dr):n - max(0, dr), max(0, -dc):n - max(0, dc)]
            out[max(0, dr):n - max(0, -dr), max(0, dc):n - max(0, -dc)] |= src
    return out


def traversable(state, res):
    """Cells the car centre may be on: known free and away from obstacles AND unknown."""
    blocked = inflate(state == 1, int(math.ceil(ROBOT_RADIUS / res)))
    near_unknown = inflate(state == -1, 1)
    free = (state == 0) | (state == TRAIL)
    # where the car has already driven it can drive again, even if the map later grew a
    # (wrong) wall next to it: this keeps the way home and doorways it passed open
    trail = state == TRAIL
    return (free & ~blocked & ~near_unknown) | trail, (free & ~blocked) | trail


def frontier_clusters(state):
    """Free cells next to unknown cells, grouped into connected clusters."""
    free, unk = (state == 0) | (state == TRAIL), state == -1
    nb = np.zeros_like(unk)
    nb[1:, :] |= unk[:-1, :]
    nb[:-1, :] |= unk[1:, :]
    nb[:, 1:] |= unk[:, :-1]
    nb[:, :-1] |= unk[:, 1:]
    front = free & nb
    seen = np.zeros_like(front)
    clusters = []
    for r, c in zip(*np.nonzero(front)):
        if seen[r, c]:
            continue
        stack, cl = [(r, c)], []
        seen[r, c] = True
        while stack:
            a, b = stack.pop()
            cl.append((a, b))
            for da in (-1, 0, 1):
                for db in (-1, 0, 1):
                    x, y = a + da, b + db
                    if 0 <= x < front.shape[0] and 0 <= y < front.shape[1] and front[x, y] and not seen[x, y]:
                        seen[x, y] = True
                        stack.append((x, y))
        if len(cl) >= MIN_FRONTIER:
            clusters.append(cl)
    return clusters


def _neighbours():
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                yield dr, dc, math.hypot(dr, dc)


NB = list(_neighbours())


def clearance_cost(state, res):
    """Extra step cost near obstacles, so routes go through the middle of doorways
    instead of scraping the frame (the car only has a sonar at the front)."""
    base = inflate(state == 1, int(math.ceil(ROBOT_RADIUS / res)))
    extra = max(1, int(round((COMFORT_M - ROBOT_RADIUS) / res)))
    cost = np.zeros(state.shape, np.float32)
    for i in range(1, extra + 1):
        ring = inflate(base, i) & ~base & (cost == 0)
        cost[ring] = CLEAR_PENALTY * (extra - i + 1) / extra
    return cost


def comfortable(state, res):
    """Free cells with COMFORT_M of room: straight legs must stay inside these."""
    return (((state == 0) | (state == TRAIL)) & ~inflate(state == 1, int(math.ceil(COMFORT_M / res)))) \
        | (state == TRAIL)


def dijkstra_from(start, ok, limit=200000, cost=None):
    """Path cost (cells) from start to every reachable cell, and parents."""
    n = ok.shape[0]
    dist = {start: 0.0}
    parent = {start: None}
    pq = [(0.0, start)]
    while pq and len(dist) < limit:
        d, (r, c) = heapq.heappop(pq)
        if d > dist[(r, c)]:
            continue
        for dr, dc, w in NB:
            x, y = r + dr, c + dc
            if 0 <= x < n and 0 <= y < n and ok[x, y]:
                nd = d + w * (1.0 + (cost[x, y] if cost is not None else 0.0))
                if nd < dist.get((x, y), 1e18):
                    dist[(x, y)] = nd
                    parent[(x, y)] = (r, c)
                    heapq.heappush(pq, (nd, (x, y)))
    return dist, parent


def free_start(cell, ok, search=8):
    """The car may sit in an 'inflated' cell (e.g. under the dispenser): use the nearest ok cell."""
    r, c = cell
    if ok[r, c]:
        return cell
    best = None
    for dr in range(-search, search + 1):
        for dc in range(-search, search + 1):
            x, y = r + dr, c + dc
            if 0 <= x < ok.shape[0] and 0 <= y < ok.shape[1] and ok[x, y]:
                d = dr * dr + dc * dc
                if best is None or d < best[0]:
                    best = (d, (x, y))
    return best[1] if best else None


def choose_goal(state, res, robot_cell, visited, min_gain_m=0.4):
    """Nearest reachable frontier cluster. Returns (goal cell, path cells) or (None, None)."""
    ok_strict, ok_loose = traversable(state, res)
    clusters = frontier_clusters(state)
    if not clusters:
        return None, None
    # the goal itself only needs to be free and clear of obstacles (it borders unknown)
    start = free_start(robot_cell, ok_loose)
    if start is None:
        return None, None
    dist, parent = dijkstra_from(start, ok_loose, cost=clearance_cost(state, res))
    best = None
    near = int(round(VIEW_FROM_M / res))
    for cl in clusters:
        # the frontier itself often hugs a wall: drive to the nearest reachable cell that is
        # within VIEW_FROM_M of it, and look from there
        reach = []
        for (r, c) in cl[::2]:
            for dr in range(-near, near + 1, 2):
                for dc in range(-near, near + 1, 2):
                    q = (r + dr, c + dc)
                    if q in dist and dr * dr + dc * dc <= near * near:
                        reach.append((dist[q], q))
        if not reach:
            continue
        d, p = min(reach)
        # skip frontiers right where we already scanned (they did not open up)
        if any(math.hypot(p[0] - v[0], p[1] - v[1]) * res < min_gain_m for v in visited):
            continue
        score = d - 0.5 * len(cl)            # prefer near and big
        if best is None or score < best[0]:
            best = (score, p)
    if best is None:
        return None, None
    goal = best[1]
    path, node = [], goal
    while node is not None:
        path.append(node)
        node = parent[node]
    return goal, path[::-1]


def choose_unvisited(state, res, robot_cell, visited, min_m=1.5):
    """Free floor far from every place we already scanned (a room seen only through its
    doorway has no frontier left, but the car still has to go in: furniture names, faces).
    Returns (goal cell, path cells) or (None, None)."""
    _strict, ok = traversable(state, res)
    roomy = comfortable(state, res) & ok
    start = free_start(robot_cell, ok)
    if start is None or not visited:
        return None, None
    dist, parent = dijkstra_from(start, ok, cost=clearance_cost(state, res))
    cells = np.array([q for q in dist if roomy[q]])
    if not len(cells):
        return None, None
    v = np.array(visited, float)
    far = np.sqrt(((cells[:, None, :] - v[None, :, :]) ** 2).sum(-1)).min(1) * res
    i = int(np.argmax(far))
    if far[i] < min_m:
        return None, None
    goal = tuple(int(x) for x in cells[i])
    path, node = [], goal
    while node is not None:
        path.append(node)
        node = parent[node]
    return goal, path[::-1]


def path_to(state, res, robot_cell, goal_cell, near_cells=4):
    """Path to goal_cell (or the reachable cell nearest to it, within near_cells).
    Returns (goal cell, path cells) or (None, None)."""
    _strict, ok = traversable(state, res)
    start = free_start(robot_cell, ok)
    if start is None:
        return None, None
    dist, parent = dijkstra_from(start, ok, cost=clearance_cost(state, res))
    best = None
    gr, gc = goal_cell
    for dr in range(-near_cells, near_cells + 1):
        for dc in range(-near_cells, near_cells + 1):
            q = (gr + dr, gc + dc)
            if q in dist:
                d = dr * dr + dc * dc
                if best is None or d < best[0]:
                    best = (d, q)
    if best is None:
        return None, None
    goal = best[1]
    path, node = [], goal
    while node is not None:
        path.append(node)
        node = parent[node]
    return goal, path[::-1]


def simplify(path, ok, max_leg_cells):
    """Keep only the turning points of a cell path (straight legs with line of sight)."""
    if len(path) <= 2:
        return path[1:]
    out, i = [], 0
    while i < len(path) - 1:
        j = min(len(path) - 1, i + max_leg_cells)
        while j > i + 1 and not line_ok(path[i], path[j], ok):
            j -= 1
        out.append(path[j])
        i = j
    return out


def line_ok(a, b, ok):
    k = max(abs(b[0] - a[0]), abs(b[1] - a[1]), 1)
    for t in np.linspace(0, 1, k + 1):
        r, c = int(round(a[0] + t * (b[0] - a[0]))), int(round(a[1] + t * (b[1] - a[1])))
        if not ok[r, c]:
            return False
    return True
