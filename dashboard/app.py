from contextlib import closing
import json
import queue
import re
import sqlite3
import sys
import os
import time
import urllib.request
import uuid
from pathlib import Path

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    stream_with_context,
    url_for,
)
from werkzeug.utils import secure_filename

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import db  # noqa: E402
from backend.validation import ValidationError, validate_schedule  # noqa: E402

NOTIFICATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FINAL_STATUSES = ("taken", "missed", "failed")
ALL_STATUSES = ("pending", "active", *FINAL_STATUSES)
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
SINGLE_PATIENT_ID = 1


def _init_patient_tables(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(db_path), timeout=5)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS patients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                age INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS patient_photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                is_primary INTEGER NOT NULL DEFAULT 0,
                uploaded_at REAL NOT NULL
            );
            """
        )
        row = conn.execute(
            "SELECT id FROM patients WHERE id = ?", (SINGLE_PATIENT_ID,)
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO patients (id, name, age, created_at) VALUES (?, ?, ?, ?)",
                (SINGLE_PATIENT_ID, "Sarah Jenkins", 72, time.time()),
            )
        conn.commit()


def create_app(
    snapshot_getter,
    control_queue,
    db_path,
    broadcaster=None,
    reply_timeout=5.0,
    keepalive=15.0,
    maps_dir=None,
):
    """Build the dashboard app for a single patient with profile & role isolation."""
    app = Flask(__name__)
    app.secret_key = "mediagent-device-role-lock"
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB max photo upload

    path = Path(db_path).resolve()
    upload_dir = Path(__file__).resolve().parent / "static" / "uploads" / "patients"
    upload_dir.mkdir(parents=True, exist_ok=True)
    _init_patient_tables(path)

    def read_only():
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        return closing(connection)

    def read_write():
        connection = sqlite3.connect(str(path), timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return closing(connection)

    def error(status, errors):
        return jsonify({"ok": False, "errors": errors}), status

    def send_command(command):
        reply = queue.Queue(maxsize=1)
        control_queue.put({**command, "reply": reply})
        try:
            result = reply.get(timeout=reply_timeout)
        except queue.Empty:
            return jsonify({"ok": True, "pending": True}), 202
        status = result.pop("status", 200)
        return jsonify(result), status

    def json_body():
        data = request.get_json(silent=True)
        if data is None:
            raise ValidationError({"body": "request body must be JSON (Content-Type: application/json)"})
        return data

    def fetch_single_patient(conn):
        row = conn.execute(
            "SELECT id, name, age, created_at FROM patients WHERE id = ?",
            (SINGLE_PATIENT_ID,),
        ).fetchone()
        photo_rows = conn.execute(
            "SELECT id, url, is_primary, uploaded_at "
            "FROM patient_photos WHERE patient_id = ? ORDER BY is_primary DESC, id ASC",
            (SINGLE_PATIENT_ID,),
        ).fetchall()
        photos = [
            {
                "id": pr["id"],
                "url": pr["url"],
                "is_primary": bool(pr["is_primary"]),
                "uploaded_at": pr["uploaded_at"],
            }
            for pr in photo_rows
        ]
        primary_url = photos[0]["url"] if photos else None
        return {
            "id": SINGLE_PATIENT_ID,
            "code": f"PAT-{SINGLE_PATIENT_ID:03d}",
            "name": row["name"] if row else "Patient",
            "age": row["age"] if row else 0,
            "created_at": row["created_at"] if row else time.time(),
            "primary_photo": primary_url,
            "photos": photos,
        }

    def save_uploaded_photos(conn, files, make_first_primary: bool = False):
        now = time.time()
        for idx, file_storage in enumerate(files):
            if not file_storage or not file_storage.filename:
                continue
            ext = Path(secure_filename(file_storage.filename)).suffix.lower()
            if ext not in ALLOWED_IMAGE_EXTS:
                continue
            fname = f"pat_{SINGLE_PATIENT_ID}_{uuid.uuid4().hex[:10]}{ext}"
            file_storage.save(upload_dir / fname)
            url = f"/static/uploads/patients/{fname}"
            is_prim = 1 if (make_first_primary and idx == 0) else 0
            conn.execute(
                "INSERT INTO patient_photos (patient_id, url, is_primary, uploaded_at) VALUES (?, ?, ?, ?)",
                (SINGLE_PATIENT_ID, url, is_prim, now),
            )

    # ------------------------------------------------- role-isolated pages

    @app.get("/")
    def index():
        if session.get("role") == "caregiver":
            return redirect(url_for("caregiver_page"))
        session["role"] = "patient"
        return redirect(url_for("patient_page"))

    @app.get("/caregiver")
    def caregiver_page():
        if session.get("role") == "patient":
            return redirect(url_for("patient_page"))
        session["role"] = "caregiver"
        return render_template("caregiver.html", page="caregiver")

    @app.get("/patient")
    def patient_page():
        if session.get("role") == "caregiver":
            return redirect(url_for("caregiver_page"))
        session["role"] = "patient"
        with read_only() as conn:
            patient = fetch_single_patient(conn)
        return render_template("patient.html", page="patient", patient=patient)

    @app.get("/robot")
    def robot_page():
        if session.get("role") == "caregiver":
            return redirect(url_for("caregiver_page"))
        return redirect(url_for("patient_page"))

    # ------------------------------------- the car: stop, map, camera, pills

    def caregiver_only():
        """The camera and the map show the inside of the home: not for the patient's screen."""
        if session.get("role") != "caregiver":
            return error(403, {"role": "only the caregiver page can use this"})
        return None

    @app.post("/robot/stop")
    def robot_stop():
        return send_command({"type": "robot_stop"})

    @app.post("/robot/release")
    def robot_release():
        return caregiver_only() or send_command({"type": "robot_release"})

    @app.post("/mapping/start")
    def mapping_start():
        return caregiver_only() or send_command({"type": "map_start"})

    @app.put("/slots/<int:slot>/count")
    def set_pill_count(slot):
        body = request.get_json(silent=True)
        count = body.get("count") if isinstance(body, dict) else None
        return caregiver_only() or send_command({"type": "pill_count", "slot": slot, "count": count})

    home_map = []

    def the_map():
        if not home_map:                    # numpy and Pillow load only when the map is opened
            from backend.navigator.home_map import HomeMap

            default = ROOT / "backend" / "navigator" / "data" / "maps"
            home_map.append(HomeMap(maps_dir or os.environ.get("MEDIAGENT_MAPS") or default))
        return home_map[0]

    @app.get("/map")
    def map_info():
        denied = caregiver_only()
        if denied:
            return denied
        from backend.navigator.home_map import NoMap

        try:
            return jsonify({"exists": True, **the_map().info()})
        except NoMap as exc:
            return jsonify({"exists": False, "why": str(exc)})

    @app.get("/map/picture")
    def map_picture():
        denied = caregiver_only()
        if denied:
            return denied
        from backend.navigator.home_map import NoMap

        try:
            since = request.args.get("live", type=float)
            data = the_map().picture() if since is None else the_map().live_picture(since)
        except NoMap as exc:
            return error(404, {"map": str(exc)})
        return Response(data, mimetype="image/png", headers={"Cache-Control": "no-store"})

    @app.put("/map/rooms")
    def map_rooms():
        denied = caregiver_only()
        if denied:
            return denied
        from backend.navigator.home_map import MapChanged, NoMap

        body = request.get_json(silent=True)
        rooms = body.get("rooms") if isinstance(body, dict) else None
        try:
            names = {int(room["id"]): room["name"] for room in rooms}
            if not all(isinstance(name, str) for name in names.values()):
                raise TypeError
        except (KeyError, TypeError, ValueError):
            return error(400, {"rooms": "send a list of rooms, each with an id and a name"})
        try:
            return jsonify({"ok": True, "exists": True, **the_map().rename(body.get("stamp"), names)})
        except MapChanged:
            return error(409, {"map": "The home was mapped again. Check the new map, then name its rooms."})
        except NoMap as exc:
            return error(404, {"map": str(exc)})

    @app.post("/map/edits")
    def map_edit():
        denied = caregiver_only()
        if denied:
            return denied
        from backend.navigator.home_map import MapChanged, NoMap
        from backend.navigator.map_edits import BadEdit

        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        action = body.get("action")
        points = []
        try:
            if action in ("split", "join"):
                points = [(float(left), float(top)) for left, top in body["points"]]
                if len(points) != 2 or not all(0 <= v <= 100 for point in points for v in point):
                    raise ValueError
        except (KeyError, TypeError, ValueError):
            return error(400, {"points": "send two points, each as [left, top] in per cent of the map"})
        try:
            info = the_map().edit(body.get("stamp"), action, points, on=body.get("on") is True)
        except BadEdit as exc:
            return error(400, {"map": str(exc)})
        except MapChanged:
            return error(409, {"map": "The home was mapped again. Check the new map first."})
        except NoMap as exc:
            return error(404, {"map": str(exc)})
        return jsonify({"ok": True, "exists": True, **info})

    @app.get("/camera/picture")
    def camera_picture():
        """One picture from the car's camera. The page asks for the next one as soon as it has this
        one, so nothing is read from the camera when nobody watches."""
        denied = caregiver_only()
        if denied:
            return denied
        from backend.navigator.car import camera_address

        mapping = snapshot_getter().get("mapping") or {}
        if mapping.get("state") == "running":
            # the mapping run needs the slow camera for itself: show the picture it took last
            data = the_map().newest_frame(mapping["since"])
            if data is None:
                return error(503, {"camera": "The car is mapping. Its first picture is not here yet."})
            return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

        try:
            with urllib.request.urlopen(f"{camera_address()}/capture", timeout=4) as reply:
                data = reply.read(2_000_000)
        except (OSError, ValueError):
            return error(502, {"camera": "The car's camera does not answer."})
        return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    # ----------------------------------------------- single patient profile

    @app.get("/patient-profile")
    def get_patient_profile():
        with read_only() as conn:
            return jsonify(fetch_single_patient(conn))

    @app.put("/patient-profile")
    def update_patient_profile():
        data = request.get_json(silent=True) or {}
        name = str(data.get("name") or "").strip()
        try:
            age = int(data.get("age"))
        except (TypeError, ValueError):
            age = -1

        errors = {}
        if not name or len(name) > 80:
            errors["name"] = "Patient name is required (max 80 characters)."
        if age < 0 or age > 130:
            errors["age"] = "Enter a valid age between 0 and 130."
        if errors:
            return error(400, errors)

        with read_write() as conn:
            conn.execute(
                "UPDATE patients SET name = ?, age = ? WHERE id = ?",
                (name, age, SINGLE_PATIENT_ID),
            )
            conn.commit()
            patient = fetch_single_patient(conn)
        return jsonify({"ok": True, "patient": patient})

    @app.post("/patient-profile/photos")
    def upload_patient_photos():
        files = request.files.getlist("photos")
        if not files:
            return error(400, {"photos": "Select at least one image file."})
        with read_write() as conn:
            has_primary = conn.execute(
                "SELECT 1 FROM patient_photos WHERE patient_id = ? AND is_primary = 1",
                (SINGLE_PATIENT_ID,),
            ).fetchone()
            save_uploaded_photos(conn, files, make_first_primary=(has_primary is None))
            conn.commit()
            patient = fetch_single_patient(conn)
        return jsonify({"ok": True, "patient": patient})

    @app.post("/patient-profile/photos/<int:photo_id>/primary")
    def set_primary_photo(photo_id):
        with read_write() as conn:
            conn.execute(
                "UPDATE patient_photos SET is_primary = 0 WHERE patient_id = ?",
                (SINGLE_PATIENT_ID,),
            )
            conn.execute(
                "UPDATE patient_photos SET is_primary = 1 WHERE id = ? AND patient_id = ?",
                (photo_id, SINGLE_PATIENT_ID),
            )
            conn.commit()
            patient = fetch_single_patient(conn)
        return jsonify({"ok": True, "patient": patient})

    @app.delete("/patient-profile/photos/<int:photo_id>")
    def delete_patient_photo(photo_id):
        with read_write() as conn:
            row = conn.execute(
                "SELECT url, is_primary FROM patient_photos WHERE id = ? AND patient_id = ?",
                (photo_id, SINGLE_PATIENT_ID),
            ).fetchone()
            if not row:
                return error(404, {"photo": "Photo not found."})
            conn.execute("DELETE FROM patient_photos WHERE id = ?", (photo_id,))
            if row["is_primary"]:
                next_ph = conn.execute(
                    "SELECT id FROM patient_photos WHERE patient_id = ? ORDER BY id ASC LIMIT 1",
                    (SINGLE_PATIENT_ID,),
                ).fetchone()
                if next_ph:
                    conn.execute(
                        "UPDATE patient_photos SET is_primary = 1 WHERE id = ?",
                        (next_ph["id"],),
                    )
            conn.commit()
            patient = fetch_single_patient(conn)
        fpath = upload_dir / Path(row["url"]).name
        if fpath.exists():
            fpath.unlink(missing_ok=True)
        return jsonify({"ok": True, "patient": patient})

    # ---------------------------------------------------------------- state

    @app.get("/state")
    def state():
        snap = dict(snapshot_getter())
        with read_only() as conn:
            snap["patient_profile"] = fetch_single_patient(conn)
        return jsonify(snap)

    @app.get("/events")
    def events():
        with read_only() as connection:
            rows = connection.execute(
                "SELECT id, ts, dose_id, kind, detail FROM events "
                "WHERE kind != 'state' ORDER BY id DESC LIMIT 30"
            ).fetchall()
        return jsonify([dict(row) for row in rows])

    # ------------------------------------------------------------ schedules

    @app.get("/schedules")
    def schedules():
        with read_only() as connection:
            rows = db.list_schedules(connection)
        return jsonify([db.schedule_to_dict(row) for row in rows])

    @app.post("/schedules")
    def create_schedule():
        try:
            data = validate_schedule(json_body())
        except ValidationError as exc:
            return error(400, exc.errors)
        return send_command({"type": "schedule_create", "data": data})

    @app.put("/schedules/<int:schedule_id>")
    def update_schedule(schedule_id):
        try:
            data = validate_schedule(json_body(), partial=True)
        except ValidationError as exc:
            return error(400, exc.errors)
        return send_command({"type": "schedule_update", "id": schedule_id, "data": data})

    @app.delete("/schedules/<int:schedule_id>")
    def delete_schedule(schedule_id):
        return send_command({"type": "schedule_delete", "id": schedule_id})

    # ---------------------------------------------------------------- doses

    @app.get("/doses")
    def doses():
        try:
            limit = int(request.args.get("limit", 50))
        except ValueError:
            return error(400, {"limit": "limit must be an integer"})
        limit = max(1, min(limit, 500))
        status_arg = request.args.get("status", "")
        statuses = [s.strip() for s in status_arg.split(",") if s.strip()]
        bad = [s for s in statuses if s not in ALL_STATUSES]
        if bad:
            return error(400, {"status": f"unknown status: {', '.join(bad)}"})
        order = "asc" if request.args.get("order") == "asc" else "desc"
        with read_only() as connection:
            rows = db.recent_doses(connection, limit, statuses or None, order)
        return jsonify(rows)

    @app.post("/doses/<int:dose_id>/decision")
    def dose_decision(dose_id):
        """The caregiver's answer for a failed or missed dose: resend, manual or given."""
        body = request.get_json(silent=True) or {}
        decision = body.get("decision") or request.form.get("decision")
        return send_command({"type": "decision", "dose_id": dose_id, "decision": decision})

    # -------------------------------------------------------- notifications

    @app.get("/notifications")
    def notifications():
        with read_only() as connection:
            return jsonify(db.recent_notifications(connection, 50))

    @app.post("/notifications/<notification_id>/ack")
    def ack_notification(notification_id):
        if not NOTIFICATION_ID_RE.match(notification_id):
            return error(400, {"id": "invalid notification id"})
        return send_command({"type": "ack_notification", "id": notification_id})

    # --------------------------------------------------------- live updates

    @app.get("/stream")
    def stream():
        if broadcaster is None:
            return error(503, {"stream": "live updates are not available"})
        client = broadcaster.subscribe()

        def generate():
            try:
                yield "retry: 3000\n\n"
                yield _sse("state", snapshot_getter())
                while True:
                    try:
                        event, data = client.get(timeout=keepalive)
                    except queue.Empty:
                        yield ": keepalive\n\n"
                        continue
                    yield _sse(event, data)
            finally:
                broadcaster.unsubscribe(client)

        return Response(
            stream_with_context(generate()),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/confirm")
    def confirm():
        control_queue.put("confirm")
        return jsonify({"ok": True})

    @app.post("/sim/<device>/<action>")
    def sim_control(device, action):
        body = request.get_json(silent=True) or {}
        extra = {k: body[k] for k in ("value", "slot", "count") if k in body}
        return send_command({"type": "sim", "device": device, "action": action, **extra})

    return app


def _sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"