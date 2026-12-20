"""Find the dock marker in a camera picture and work out where the car really is.

Two printed ArUco markers (4x4 dictionary, ids 0 and 1, black squares MARKER_SIDE_M wide, centres
MARKER_GAP_M apart, id 0 on the left as you face the dock) are stuck on the wall at the back of the
dock bay, between the dispenser legs, facing the room. Two markers side by side give a much better
angle than one small marker. When the car
comes back, it stops ~0.9 m in front of the dock, faces it, and takes a picture. The marker's
position and angle in that picture give the car's true position, which replaces the drifted
odometry. Same code for the real car: print tools/dock_marker_0.png and _1.png so each black
square measures 10 cm, and stick them at the same place (centres 18 cm apart, 13 cm above the floor).

Odometry frame: (0, 0) = car centre when docked, x = the way the car faces when docked (out of
the dock), y = left.
"""
import math
import numpy as np

MARKER_IDS = (0, 1)
MARKER_SIDE_M = 0.10
MARKER_GAP_M = 0.18       # centre to centre
# centre of the pair in the odometry frame: behind the docked car, at the wall; it faces +x
MARKER_XY = (-0.345, 0.0)
MARKER_Z = 0.13
APPROACH_M = 0.9          # where the car stops to look at the marker (x in front of the dock)


def _detector():
    import cv2
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    p = cv2.aruco.DetectorParameters()
    p.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    return cv2.aruco.ArucoDetector(d, p)


def find(img, cam, odom_heading=None):
    """img: PIL image or HxWx3 RGB array. Returns (x, y, heading rad, info) or None."""
    import cv2
    a = np.asarray(img)
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY) if a.ndim == 3 else a
    corners, ids, _ = _detector().detectMarkers(gray)
    if ids is None:
        return None
    h, w = gray.shape
    fx = (w / 2) / math.tan(cam["hfov_rad"] / 2)
    K = np.array([[fx, 0, w / 2 - 0.5], [0, fx, h / 2 - 0.5], [0, 0, 1]])
    s = MARKER_SIDE_M / 2
    obj, imgp, sides = [], [], []
    for c, i in zip(corners, ids.ravel()):
        if i not in MARKER_IDS:
            continue
        # board frame: x = right as you face the dock (+y odometry), y = up, z = out of the wall
        cx = (-0.5 if i == MARKER_IDS[0] else 0.5) * MARKER_GAP_M
        obj += [[cx - s, s, 0], [cx + s, s, 0], [cx + s, -s, 0], [cx - s, -s, 0]]
        c = c.reshape(4, 2).astype(np.float64)
        imgp += list(c)
        sides.append(float(np.linalg.norm(c[0] - c[1])))
    if not obj:
        return None
    obj, imgp = np.array(obj, np.float64), np.array(imgp, np.float64)
    if len(obj) == 4:
        # one marker only: its own centre is not the board centre, so solve for it, then shift
        off = obj[:, 0].mean()
        ok, rvec, tvec = cv2.solvePnP(obj - [off, 0, 0], imgp, K, None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        if ok:
            R0, _ = cv2.Rodrigues(rvec)
            tvec = tvec - R0 @ np.array([[off], [0], [0]])
    else:
        ok, rvec, tvec = cv2.solvePnP(obj, imgp, K, None, flags=cv2.SOLVEPNP_IPPE)
        if ok:
            ok, rvec, tvec = cv2.solvePnP(obj, imgp, K, None, rvec, tvec, True, cv2.SOLVEPNP_ITERATIVE)
    if not ok:
        return None
    R, _ = cv2.Rodrigues(rvec)
    tx, ty, tz = tvec.ravel()                       # OpenCV camera: x right, y down, z forward
    n = R[:, 2]                                     # marker normal, pointing at the camera
    heading_pnp = -math.atan2(-n[0], n[2])          # marker faces +x, so this is the car heading
    heading = heading_pnp
    used = "marker"
    if odom_heading is not None and len(sides) < 2:
        # one small marker's angle can flip; odometry heading is good to a few degrees, so only
        # trust the marker's angle when it agrees
        d = math.atan2(math.sin(heading_pnp - odom_heading), math.cos(heading_pnp - odom_heading))
        if abs(d) > math.radians(15):
            heading, used = odom_heading, "odometry"
    # marker seen at (forward, left) from the camera; camera sits forward_m ahead of the car centre
    fwd, left = cam["forward_m"] + tz, -tx
    x = MARKER_XY[0] - (fwd * math.cos(heading) - left * math.sin(heading))
    y = MARKER_XY[1] - (fwd * math.sin(heading) + left * math.cos(heading))
    return x, y, heading, {"range_m": round(float(tz), 3), "side_px": round(min(sides), 1),
                           "markers": len(sides),
                           "heading_from": used, "heading_marker_deg": round(math.degrees(heading_pnp), 1)}


def marker_png(path, marker_id, cell_px=40):
    """8 x 8 cells: the 6 x 6 marker (with its black border) inside one white cell of margin."""
    import cv2
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    m = cv2.aruco.generateImageMarker(d, marker_id, 6 * cell_px)
    out = np.full((8 * cell_px, 8 * cell_px), 255, np.uint8)
    out[cell_px:7 * cell_px, cell_px:7 * cell_px] = m
    cv2.imwrite(path, out)
