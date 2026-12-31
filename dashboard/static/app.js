/* MediAgent — Single-Patient Profile & Classic Caregiver Dashboard Client */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const STAGES = {
  due: { step: 0, label: "Dispensing dose" },
  loading: { step: 0, label: "Loading pill chamber" },
  delivering: { step: 1, label: "In transit to patient" },
  arrived: { step: 2, label: "Alerting patient" },
  waiting_confirm: { step: 3, label: "Waiting for patient confirmation" },
  returning: { step: 4, label: "Returning to dock" },
  complete: { step: 4, label: "Cycle complete" },
  failed: { step: 1, label: "Delivery interrupted" },
};

const FAILED_AT_DUE = new Set(["empty_slot", "jam", "dispense_error", "no_stock"]);

const REASON_LABEL = {
  patient_confirmed: "Confirmed by patient",
  timeout: "Patient did not confirm in time",
  estop: "Emergency stop pressed",
  empty_slot: "Dispenser slot empty",
  lost_line: "Navigation path lost",
  low_battery: "Battery too low",
  offline: "Device offline",
  no_patient_photo: "No usable photo of the patient's face: add one on the Patient Profile tab",
  patient_not_found: "The car could not find the patient",
  dock_failed: "The car could not get back onto the dock",
  car_code_mismatch: "The car is running different software than expected",
  motion_timeout: "The car stopped answering",
  navigator_error: "Navigation error on the laptop",
  emergency_stop: "The car was stopped",
  path_blocked: "Something is blocking the car's way",
  robot_unavailable: "The car was not ready",
  robot_offline: "The car went offline",
  dispenser_offline: "The dispenser is offline",
  slot_empty: "Dispenser slot empty",
  load_failed: "The dispenser could not load the pill",
  no_robot: "The car was not on the dock",
  bad_slot: "The dispenser does not have this slot",
  double_drop: "Two pills may have dropped: check the cup",
  stray_pill: "A pill dropped at the wrong moment: check the cup",
  car_left: "The car left while the pill was dropping",
  interrupted: "The dispenser lost power while loading: check the cup",
  check_cup: "Check the cup, then press the dispenser's button",
  sensor_fault: "A dispenser sensor is not working",
  camera_offline: "The car's camera stopped sending pictures",
  car_stuck: "The car is stuck and could not free itself",
  car_tilted: "The car is tipped and could not free itself",
  car_sensor_fault: "The car's gyro or distance sensor is not working: see its small screen",
};

const DAY_SHORT = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };

let lastSnapshot = null;
let simNow = null;
let editingId = null;
let patientConfirmedAt = 0;
let patientProfile = null;
let allSchedules = [];
let allHistory = [];
let allUpcoming = [];
let historyStatusFilter = "all";
let historySearchTerm = "";

const known = new Map();
const prefs = {
  alerts: localStorage.getItem("mediagent_alerts") === "1",
};

function savePrefs() {
  localStorage.setItem("mediagent_alerts", prefs.alerts ? "1" : "0");
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) {
      node.setAttribute(key, value === true ? "" : value);
    }
  }
  for (const child of children) {
    if (child != null) node.append(child);
  }
  return node;
}

function setText(target, value) {
  const node = typeof target === "string" ? $(target) : target;
  if (node) node.textContent = value ?? "";
}

async function api(path, options = {}) {
  const init = { ...options, headers: { ...(options.headers || {}) } };
  if (options.json !== undefined) {
    init.body = JSON.stringify(options.json);
    init.headers["Content-Type"] = "application/json";
    delete init.json;
  }
  const response = await fetch(path, init);
  let data = null;
  try {
    data = await response.json();
  } catch {
    /* ignore non-JSON */
  }
  if (!response.ok) {
    const err = new Error(`${init.method || "GET"} ${path} failed (${response.status})`);
    err.status = response.status;
    err.errors = data?.errors ?? { server: err.message };
    throw err;
  }
  return data;
}

function formatTime(ts, withSeconds = true) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    ...(withSeconds ? { second: "2-digit" } : {}),
  });
}

function reasonText(code) {
  if (!code) return "";
  return REASON_LABEL[code] || code.replace(/_/g, " ");
}

function avatarNode(profile, sizeClass = "avatar-lg") {
  if (profile?.primary_photo) {
    return el("img", {
      src: profile.primary_photo,
      alt: profile.name || "Patient",
      class: `patient-avatar ${sizeClass}`,
    });
  }
  const letter = ((profile?.name || "P")[0] || "P").toUpperCase();
  return el("span", { class: `patient-avatar-fallback ${sizeClass}` }, letter);
}

// -------------------------------------------------------------------- tabs

function switchTab(tabId) {
  const tab = $(`#${tabId}`);
  if (!tab) return;
  $$('.nav-tabs [role="tab"]').forEach((btn) => {
    btn.setAttribute("aria-selected", String(btn.id === tabId));
  });
  $$(".tab-panel").forEach((panel) => {
    panel.hidden = panel.id !== tab.getAttribute("aria-controls");
  });
  if (tabId !== "tab-home") stopCamera();
}

function initTabs() {
  $$('.nav-tabs [role="tab"]').forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.id));
  });
  $("#jump-to-schedules")?.addEventListener("click", () => switchTab("tab-schedules"));
}

// --------------------------------------------------- single patient profile

async function loadPatientProfile() {
  try {
    patientProfile = await api("/patient-profile");
    renderPatientProfileUI();
  } catch (err) {
    console.error("Failed to load patient profile", err);
  }
}

function renderPatientProfileUI() {
  if (!patientProfile) return;

  // Caregiver KPI & hero summary
  setText("#caregiver-patient-name", patientProfile.name);
  setText(
    "#hero-patient-summary",
    `${patientProfile.name} (${patientProfile.code}, Age ${patientProfile.age}) · Automated delivery, slots, and schedules.`
  );

  // Caregiver Profile Tab inputs & gallery
  setText("#profile-code-badge", patientProfile.code);
  const nameInput = $("#sp-name");
  const ageInput = $("#sp-age");
  if (nameInput && document.activeElement !== nameInput) nameInput.value = patientProfile.name;
  if (ageInput && document.activeElement !== ageInput) ageInput.value = String(patientProfile.age);

  const preview = $("#profile-avatar-preview");
  if (preview) {
    preview.replaceChildren(avatarNode(patientProfile, "avatar-lg"));
  }

  const gallery = $("#single-patient-gallery");
  if (gallery) {
    gallery.replaceChildren();
    if (!patientProfile.photos || patientProfile.photos.length === 0) {
      gallery.append(el("p", { class: "empty" }, "No photos uploaded yet. Click '+ Add Photos' above to add photos."));
    } else {
      for (const photo of patientProfile.photos) {
        gallery.append(
          el(
            "div",
            { class: `gallery-item ${photo.is_primary ? "is-primary" : ""}` },
            el("img", { src: photo.url, alt: `${patientProfile.name} photo` }),
            el(
              "div",
              { class: "gallery-actions" },
              photo.is_primary
                ? el("span", { class: "pill pill-good" }, "Main")
                : el(
                    "button",
                    {
                      type: "button",
                      class: "btn btn-secondary btn-tiny",
                      onclick: () => setPrimaryPhoto(photo.id),
                    },
                    "Set Main"
                  ),
              el(
                "button",
                {
                  type: "button",
                  class: "btn btn-ghost btn-tiny",
                  onclick: () => removePatientPhoto(photo.id),
                },
                "×"
              )
            )
          )
        );
      }
    }
  }

  // Live update on Patient Page if open
  setText("#patient-profile-code", patientProfile.code);
  setText("#patient-profile-name", patientProfile.name);
  setText("#patient-profile-age", `Age ${patientProfile.age}`);
  const pPhoto = $("#patient-profile-photo");
  if (pPhoto && patientProfile.primary_photo) {
    pPhoto.src = patientProfile.primary_photo;
  }
}

function initSingleProfileForm() {
  const form = $("#single-profile-form");
  if (form) {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = $("#profile-form-errors");
      errBox.hidden = true;
      const submit = $("#profile-submit");
      submit.disabled = true;

      try {
        const res = await api("/patient-profile", {
          method: "PUT",
          json: {
            name: $("#sp-name").value,
            age: $("#sp-age").value,
          },
        });
        patientProfile = res.patient;
        renderPatientProfileUI();
        setText("#profile-form-status", "Patient profile details saved.");
      } catch (err) {
        errBox.textContent = Object.values(err.errors || { err: "Could not save profile" }).join(" ");
        errBox.hidden = false;
      } finally {
        submit.disabled = false;
      }
    });
  }

  const fileInput = $("#sp-photos-input");
  const addBtn = $("#sp-add-photos-btn");
  if (fileInput && addBtn) {
    addBtn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", async () => {
      if (!fileInput.files?.length) return;
      const fd = new FormData();
      for (const f of fileInput.files) fd.append("photos", f);
      const res = await fetch("/patient-profile/photos", { method: "POST", body: fd });
      if (res.ok) {
        const data = await res.json();
        patientProfile = data.patient;
        renderPatientProfileUI();
        setText("#profile-form-status", "Photos added to patient profile.");
      }
      fileInput.value = "";
    });
  }
}

async function setPrimaryPhoto(photoId) {
  const res = await api(`/patient-profile/photos/${photoId}/primary`, { method: "POST" });
  patientProfile = res.patient;
  renderPatientProfileUI();
}

async function removePatientPhoto(photoId) {
  const res = await api(`/patient-profile/photos/${photoId}`, { method: "DELETE" });
  patientProfile = res.patient;
  renderPatientProfileUI();
}

// -------------------------------------------------------------------- state

function renderState(snapshot) {
  if (snapshot.now) simNow = snapshot.now;
  lastSnapshot = { ...(lastSnapshot || {}), ...snapshot };

  if (snapshot.patient_profile) {
    patientProfile = snapshot.patient_profile;
    renderPatientProfileUI();
  }

  const state = snapshot.robot_state || "IDLE";
  const cycle = snapshot.cycle;
  const cycleActive = cycle && STAGES[cycle.stage] && cycle.stage !== "complete";
  const code = patientProfile?.code || "PAT-001";

  setText("#caregiver-robot-state", `${code} · ${state.replace(/_/g, " ")}`);
  setText("#summary-dose", cycleActive ? cycle.medication : "None");
  setText(
    "#summary-next",
    cycleActive
      ? STAGES[cycle.stage].label
      : snapshot.next_dose
      ? `Next: ${snapshot.next_dose.medication} at ${formatTime(snapshot.next_dose.due_ts, false)}`
      : "Idle"
  );

  const estopBtn = $("#btn-estop");
  const releaseBtn = $("#btn-release-estop");
  if (estopBtn && releaseBtn) {
    const isStopped = Boolean(lastSnapshot.robot_held) || state === "EMERGENCY_STOP";
    estopBtn.hidden = isStopped;
    releaseBtn.hidden = !isStopped;
  }

  renderSlots(lastSnapshot.slots || []);
  renderMapping(lastSnapshot.mapping);
  renderPatient(snapshot);
  renderCycle(snapshot);
  if (snapshot.notifications) ingestNotifications(snapshot.notifications);
}

function renderSlots(slots) {
  renderSlotPicker(slots);
  const grid = $("#slot-grid");
  if (!grid) return;
  // Built once: the state arrives every second and must not wipe a number that is being typed.
  const key = slots.map((s) => s.slot).join();
  if (grid.dataset.key !== key) {
    grid.dataset.key = key;
    grid.replaceChildren(...slots.map(slotCard));
  }
  for (const s of slots) {
    const card = $(`#slot-card-${s.slot}`);
    const count = s.count;
    card.classList.toggle("is-assigned", Boolean(s.medication));
    setText($(".slot-med", card), s.medication || "No medicine scheduled");
    let note = "Pill count not entered yet";
    if (!s.in_dispenser) note = "The dispenser does not have this slot. Move this medicine to another slot.";
    else if (count === 0) note = "Empty: refill this slot";
    else if (count !== null) note = `${count} ${count === 1 ? "pill" : "pills"} left`;
    const meta = $(".slot-meta", card);
    setText(meta, note);
    meta.dataset.tone = !s.in_dispenser || count === 0 ? "bad" : count !== null && count <= 3 ? "warn" : "";
    const input = $("input", card);
    if (input && !input.dataset.typed) input.value = count ?? "";
  }
}

function slotCard(s) {
  const card = el(
    "div",
    { class: "slot-card", id: `slot-card-${s.slot}` },
    el("span", { class: "slot-num" }, `Slot ${s.slot}`),
    el("div", { class: "slot-med" }),
    el("div", { class: "slot-meta" })
  );
  if (!s.in_dispenser) return card;
  const input = el("input", {
    id: `slot-count-${s.slot}`, type: "number", min: 0, max: 99, step: 1, inputmode: "numeric", autocomplete: "off",
  });
  const status = el("p", { class: "form-status", role: "status" });
  input.addEventListener("input", () => {
    input.dataset.typed = "1";
    setText(status, "");
  });
  const save = async (event) => {
    event.preventDefault();
    try {
      const res = await api(`/slots/${s.slot}/count`, { method: "PUT", json: { count: input.value } });
      delete input.dataset.typed;
      if (res.slots) lastSnapshot = { ...lastSnapshot, slots: res.slots };
      renderSlots(lastSnapshot.slots);
      status.dataset.tone = "";
      setText(status, "Saved");
    } catch (err) {
      status.dataset.tone = "bad";
      setText(status, errorText(err));
    }
  };
  card.append(
    el(
      "form",
      { class: "slot-count", novalidate: true, onsubmit: save },
      el("label", { for: input.id }, "Pills in slot"),
      input,
      el("button", { type: "submit", class: "btn btn-secondary btn-tiny" }, "Save")
    ),
    status
  );
  return card;
}

function renderSlotPicker(slots) {
  const picker = $("#slot-picker-buttons");
  const real = slots.filter((s) => s.in_dispenser);
  if (!picker || picker.children.length === real.length) return;
  picker.replaceChildren(
    ...real.map((s) =>
      el(
        "button",
        { type: "button", class: "slot-pick-btn", onclick: () => ($("#f-slot").value = String(s.slot)) },
        `Slot ${s.slot}`
      )
    )
  );
}

function errorText(err) {
  return Object.values(err.errors || {}).join(" ") || "The laptop did not answer. Try again.";
}

// ---------------------------------------------------------------- home map

let homeMap = null;       // the finished map and its rooms
let mapState = null;      // what the car was doing at the last update
let liveMapAt = 0;

function renderMapping(mapping) {
  if (!mapping || !$("#map-status")) return;
  const running = mapping.state === "running";
  const button = $("#map-start");
  button.disabled = running || Boolean(mapping.blocker);
  setText($("span", button), running ? "Mapping" : homeMap ? "Map Again" : "Start Mapping");

  const messages = {
    running: `The car is mapping the home. Started at ${formatTime(mapping.since, false)}. Keep doors open and the floor clear. Doses wait until it is back.`,
    done: mapping.docked
      ? "The map is ready and the car is back on its dock."
      : "The map is ready, but the car could not get back onto its dock. Put it back by hand.",
    failed: `Mapping did not finish: ${reasonText(mapping.reason) || "unknown problem"}. Put the car back on its dock.`,
    stopped: "Mapping was stopped before it finished.",
  };
  const parts = [messages[mapping.state]];
  if (!running) parts.push(mapping.blocker || (mapping.state === "idle" ? "The car is ready to map the home." : ""));
  const status = $("#map-status");
  setText(status, parts.filter(Boolean).join(" "));
  status.dataset.tone = mapping.state === "failed" ? "bad" : mapping.state === "done" ? "good" : "";

  if (mapState !== null && mapState !== mapping.state && !running) loadMap();
  if (mapState !== mapping.state && running) showLiveMap();
  mapState = mapping.state;
  if (running && Date.now() - liveMapAt > 5000 && !$("#panel-home").hidden) loadLiveMap();
}

function showLiveMap() {
  pickTool(null);
  $("#map-tools").hidden = true;
  setText("#map-tool-status", "");
  $("#room-form").hidden = true;
  $("#map-marks").replaceChildren();
  $("#map-layout").hidden = true;      // until the car's first look around
}

async function loadLiveMap() {
  liveMapAt = Date.now();
  const picture = new Image();
  picture.src = `/map/picture?live=${lastSnapshot.mapping.since}&t=${liveMapAt}`;
  try {
    await picture.decode();
  } catch {
    return;                            // no picture yet
  }
  if (mapState !== "running") return;
  $("#map-picture").src = picture.src;
  setText("#map-caption", "Being mapped now. White is floor, dark blue is walls and furniture.");
  $("#map-layout").hidden = false;
}

async function loadMap() {
  if (!$("#map-layout")) return;
  try {
    const data = await api("/map");
    homeMap = data.exists ? data : null;
  } catch (err) {
    console.error("Failed to load the map", err);
    return;
  }
  if (mapState === "running") return;
  $("#map-layout").hidden = !homeMap;
  if (homeMap) {
    $("#map-picture").src = `/map/picture?v=${homeMap.version}`;
    const made = new Date(homeMap.mapped_ts * 1000);
    setText("#map-caption", `Mapped on ${made.toLocaleDateString()} at ${formatTime(homeMap.mapped_ts, false)}. The dark dot is the car's dock.`);
    renderRooms();
  }
  if (lastSnapshot) renderMapping(lastSnapshot.mapping);
}

function renderRooms() {
  $("#room-form").hidden = false;
  $("#map-tools").hidden = false;
  $("#map-undo").disabled = $("#map-reset").disabled = !homeMap.edits;
  $("#map-straight").setAttribute("aria-pressed", String(homeMap.straight));
  const marks = homeMap.rooms.map((room) =>
    el(
      "span",
      { class: "map-mark", id: `map-mark-${room.id}`, style: `left:${room.left_pct}%;top:${room.top_pct}%` },
      el("b", {}, String(room.number)),
      el("span", {}, room.name)
    )
  );
  marks.push(el("span", { class: "map-dock", style: `left:${homeMap.dock.left_pct}%;top:${homeMap.dock.top_pct}%` }));
  $("#map-marks").replaceChildren(...marks);

  $("#room-list").replaceChildren(
    ...homeMap.rooms.map((room) => {
      const input = el("input", {
        id: `room-name-${room.id}`, value: room.name, maxlength: 40, list: "room-ideas",
        autocomplete: "off", placeholder: "Name this room",
      });
      input.dataset.id = room.id;
      input.addEventListener("input", () => {
        setText($(`#map-mark-${room.id} span`), input.value);
        setText("#room-status", "");
      });
      return el(
        "li",
        {},
        el("label", { for: input.id, class: "room-number", style: `background:${room.colour}`, "aria-label": `Room ${room.number}` }, String(room.number)),
        input,
        el("span", { class: "muted room-note" }, `${room.area_m2} m² · ${room.confirmed ? "saved" : room.name ? "not checked yet" : "no name"}`)
      );
    })
  );
  if (!homeMap.rooms.length) $("#room-list").append(el("li", { class: "empty" }, "No separate rooms were found."));
}

// Correcting the map: split a room with a line, join two rooms, straight walls.

let mapTool = null;       // "split" | "join" | null
let mapPoints = [];

const TOOL_HELP = {
  split: "Drag a line across the room, from one wall to the other, where the two rooms should part.",
  join: "Tap the two rooms that are really one. The first one keeps its name.",
};

function toolStatus(text, tone = "") {
  $("#map-tool-status").dataset.tone = tone;
  setText("#map-tool-status", text);
}

function pickTool(tool) {
  mapTool = tool;
  mapPoints = [];
  $("#map-drawing line").setAttribute("hidden", "");
  $("#map-frame").classList.toggle("is-editing", Boolean(tool));
  $$("#map-tools [data-tool]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tool === tool)));
  toolStatus(TOOL_HELP[tool] || "");
}

function mapPoint(event) {
  const box = $("#map-picture").getBoundingClientRect();
  const pct = (value, size) => Math.min(100, Math.max(0, (100 * value) / size));
  return [pct(event.clientX - box.left, box.width), pct(event.clientY - box.top, box.height)];
}

function drawMapLine(a, b) {
  const line = $("#map-drawing line");
  line.removeAttribute("hidden");
  Object.entries({ x1: a[0], y1: a[1], x2: b[0], y2: b[1] }).forEach(([k, v]) => line.setAttribute(k, v));
}

async function editMap(change, done) {
  // names typed but not saved yet stay in their boxes
  const typed = $$("#room-list input").filter((i) => i.value !== i.defaultValue).map((i) => [i.id, i.value]);
  try {
    homeMap = await api("/map/edits", { method: "POST", json: { stamp: homeMap.stamp, ...change } });
    $("#map-picture").src = `/map/picture?v=${homeMap.version}`;
    renderRooms();
    for (const [id, value] of typed) {
      const input = $(`#${id}`);
      if (!input) continue;
      input.value = value;
      input.dispatchEvent(new Event("input"));
    }
    pickTool(null);
    toolStatus(done);
  } catch (err) {
    if (err.status === 409) await loadMap();
    pickTool(mapTool);                 // try the same thing again
    toolStatus(errorText(err), "bad");
  }
}

function initMapTools() {
  const frame = $("#map-frame");
  $$("#map-tools [data-tool]").forEach((b) =>
    b.addEventListener("click", () => pickTool(mapTool === b.dataset.tool ? null : b.dataset.tool))
  );
  $("#map-straight").addEventListener("click", () =>
    editMap({ action: "straight", on: !homeMap.straight }, homeMap.straight ? "Showing the map as the car measured it." : "Walls straightened.")
  );
  $("#map-undo").addEventListener("click", () => editMap({ action: "undo" }, "Last change undone."));
  $("#map-reset").addEventListener("click", () => {
    if (window.confirm("Remove every split and join, and go back to the rooms the car found?")) {
      editMap({ action: "reset" }, "Back to the rooms the car found.");
    }
  });
  frame.addEventListener("pointerdown", (e) => {
    if (!mapTool || !e.isPrimary) return;
    e.preventDefault();
    if (mapTool === "split") {
      frame.setPointerCapture(e.pointerId);
      mapPoints = [mapPoint(e)];
      return;
    }
    mapPoints.push(mapPoint(e));
    if (mapPoints.length === 1) toolStatus("Now tap the second room.");
    else if (mapPoints.length === 2) editMap({ action: "join", points: mapPoints }, "Rooms joined.");
  });
  frame.addEventListener("pointermove", (e) => {
    if (mapTool === "split" && mapPoints.length === 1) drawMapLine(mapPoints[0], mapPoint(e));
  });
  frame.addEventListener("pointerup", (e) => {
    if (mapTool !== "split" || mapPoints.length !== 1) return;
    mapPoints.push(mapPoint(e));
    editMap({ action: "split", points: mapPoints }, "Room split. Name the new room, then save.");
  });
  frame.addEventListener("pointercancel", () => mapTool && pickTool(mapTool));
}

async function saveRooms(event) {
  event.preventDefault();
  const button = $("#room-save");
  const status = $("#room-status");
  button.disabled = true;
  try {
    const rooms = $$("#room-list input").map((input) => ({ id: Number(input.dataset.id), name: input.value }));
    homeMap = await api("/map/rooms", { method: "PUT", json: { stamp: homeMap.stamp, rooms } });
    renderRooms();
    status.dataset.tone = "";
    setText(status, "Room names saved");
  } catch (err) {
    if (err.status === 409) await loadMap();
    status.dataset.tone = "bad";
    setText(status, errorText(err));
  } finally {
    button.disabled = false;
  }
}

async function startMapping() {
  if (!window.confirm("Send the car to map the whole home? It can take up to 40 minutes, and doses that become due wait until it is back.")) return;
  $("#map-start").disabled = true;
  try {
    await api("/mapping/start", { method: "POST" });
  } catch (err) {
    setText("#map-status", errorText(err));
    $("#map-status").dataset.tone = "bad";
    $("#map-start").disabled = false;
  }
}

// ----------------------------------------------------------------- camera
// One picture after another, only while the caregiver is watching.

const camera = { watching: 0, url: null };

async function watchCamera() {
  const run = Date.now();
  camera.watching = run;
  const picture = $("#camera-picture");
  $("#camera-toggle").setAttribute("aria-pressed", "true");
  setText("#camera-toggle", "Stop Watching");
  $("#camera-frame").hidden = false;
  setText("#camera-status", "Connecting to the car's camera");
  while (camera.watching === run) {
    let wait = 60;
    try {
      const reply = await fetch("/camera/picture");
      if (!reply.ok) throw new Error(reply.status);
      const url = URL.createObjectURL(await reply.blob());
      if (camera.watching !== run) {
        URL.revokeObjectURL(url);
        return;
      }
      picture.src = url;
      await picture.decode();
      if (camera.url) URL.revokeObjectURL(camera.url);
      camera.url = url;
      picture.hidden = false;
      $("#camera-live").hidden = false;
      setText("#camera-status", "Showing the car's camera now.");
    } catch {
      if (camera.watching !== run) return;
      picture.hidden = true;
      $("#camera-live").hidden = true;
      setText("#camera-status", "The car's camera does not answer. Check that it has power and is on the same Wi-Fi. Trying again.");
      wait = 2000;
    }
    await new Promise((done) => setTimeout(done, wait));
  }
}

function stopCamera() {
  if (!camera.watching) return;
  camera.watching = 0;
  $("#camera-toggle").setAttribute("aria-pressed", "false");
  setText("#camera-toggle", "Watch Camera");
  $("#camera-frame").hidden = true;
  $("#camera-picture").hidden = true;
  $("#camera-live").hidden = true;
  setText("#camera-status", "The camera is off. Press Watch Camera to see what the car sees.");
}

function initHome() {
  if (!$("#panel-home")) return;
  $("#map-start").addEventListener("click", startMapping);
  $("#room-form").addEventListener("submit", saveRooms);
  initMapTools();
  $("#camera-toggle").addEventListener("click", () => (camera.watching ? stopCamera() : watchCamera()));
  document.addEventListener("visibilitychange", () => document.hidden && stopCamera());
  loadMap();
}

// ---------------------------------------------------------- stop & release

async function carCommand(action, done) {
  const status = $("#car-status");
  try {
    await api(`/robot/${action}`, { method: "POST" });
    setText(status, done);
  } catch (err) {
    setText(status, errorText(err));
  }
}

function initStopButtons() {
  $("#btn-estop")?.addEventListener("click", () =>
    carCommand("stop", "Stop sent. The car stays where it is until you release it.")
  );
  $("#btn-release-estop")?.addEventListener("click", () => {
    if (!window.confirm("Release the car? Put it back on its dock first and check that nothing is in its way.")) return;
    carCommand("release", "Car released.");
  });
}

// ------------------------------------------------- alerts with sound
// Sound is always on. Browsers only let a page play sound once it has been
// touched or clicked, so the very first touch, click or key press anywhere on
// the page unlocks it silently. A browser started with
// --autoplay-policy=no-user-gesture-required (scripts/open-dashboard.ps1)
// plays sound straight away, with no touch at all.
const patientAlarm = {
  ctx: null,
  rungSeq: null,
  pending: false,     // a ring that came before the sound was unlocked

  unlocked() {
    return this.ctx !== null && this.ctx.state === "running";
  },

  async unlock() {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    if (!this.ctx) this.ctx = new Ctx();
    if (this.ctx.state !== "running") {
      try {
        await this.ctx.resume();
      } catch {
        return;
      }
    }
    if (this.unlocked() && this.pending) {
      this.pending = false;
      this.ring();          // play the alert that was missed while locked
    }
  },

  ring() {
    if (navigator.vibrate) navigator.vibrate([400, 200, 400, 200, 400]);
    if (!this.unlocked()) {
      this.pending = true;
      return;
    }
    // three rising chimes, twice
    const start = this.ctx.currentTime + 0.05;
    [0, 1].forEach((round) => {
      [660, 880, 1100].forEach((freq, i) => {
        const t = start + round * 1.2 + i * 0.3;
        const osc = this.ctx.createOscillator();
        const gain = this.ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.5, t + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.28);
        osc.connect(gain).connect(this.ctx.destination);
        osc.start(t);
        osc.stop(t + 0.3);
      });
    });
  },

  // Try at once (works when the browser allows autoplay), then on every
  // touch, click or key press until the sound is running.
  init() {
    this.unlock();
    const again = () => {
      this.unlock().then(() => {
        if (this.unlocked()) {
          ["pointerdown", "touchstart", "keydown"].forEach((e) => document.removeEventListener(e, again, true));
        }
      });
    };
    ["pointerdown", "touchstart", "keydown"].forEach((e) => document.addEventListener(e, again, true));
  },
};

function renderPatient(snapshot) {
  const card = $("#patient-card");
  if (!card) return;

  const cycle = snapshot.cycle;
  // The old robot reports WAITING_CONFIRM itself; with the navigator the car
  // only parks, and the cycle turns "waiting" when the reminder alert starts.
  const waiting = snapshot.robot_state === "WAITING_CONFIRM" || cycle?.stage === "waiting";
  const recent = cycle && simNow != null && simNow - cycle.since < 120;
  const fresh = (c) => c.stage !== "complete" || recent;
  const medication = cycle?.medication ?? snapshot.active_dose?.medication ?? "";

  let mode = "idle";
  if (waiting) mode = "waiting";
  else if (cycle && ["due", "loading"].includes(cycle.stage)) mode = "preparing";
  else if (cycle && ["delivering", "arrived"].includes(cycle.stage)) mode = "coming";
  else if (cycle?.result === "taken" && fresh(cycle)) mode = "done";
  else if (cycle?.result === "missed" && fresh(cycle)) mode = "missed";
  else if (cycle?.result === "failed" && (cycle.stage !== "failed" || recent) && fresh(cycle)) mode = "delayed";
  if (mode === "waiting" && patientConfirmedAt && Date.now() - patientConfirmedAt < 5000) mode = "done";

  const copy = {
    idle: ["No Medicine Due", "You are all caught up. We will alert you when it is time for your next dose."],
    preparing: ["Getting Your Medicine Ready", "Your medication is being prepared now."],
    coming: ["Medicine On The Way", "Your scheduled dose is arriving shortly."],
    waiting: ["Time To Take Your Medicine", "Please take your medicine and tap the button below to confirm."],
    done: ["Thank You!", "Your dose has been recorded."],
    missed: ["Caregiver Notified", "Your caregiver has been alerted and will check in with you."],
    delayed: ["Medicine Delayed", "Your caregiver has been notified and will assist you."],
  }[mode];

  card.dataset.mode = mode;
  setText("#patient-title", copy[0]);
  setText("#patient-message", copy[1]);

  const med = $("#patient-med");
  if (med) {
    med.hidden = !["waiting", "coming", "preparing"].includes(mode) || !medication;
    setText(med, medication);
  }

  const btn = $("#patient-confirm");
  if (btn) {
    btn.hidden = mode !== "waiting";
    btn.disabled = !waiting || mode === "done";
  }

  // Ring when the medicine arrives and again with every reminder.
  if (mode === "waiting" && snapshot.alert_on && snapshot.alert_seq !== patientAlarm.rungSeq) {
    patientAlarm.rungSeq = snapshot.alert_seq;
    patientAlarm.ring();
  }

  const nextDose = allUpcoming[0] || snapshot.next_dose;
  setText(
    "#patient-next",
    nextDose ? `Next medicine: ${nextDose.medication} at ${formatTime(nextDose.due_ts, false)}` : ""
  );
}

function renderCycle(snapshot) {
  const status = $("#cycle-status");
  if (!status) return;
  const cycle = snapshot.cycle;
  const stage = cycle ? STAGES[cycle.stage] : null;
  let failedAt = null;
  if (cycle?.result === "failed") failedAt = FAILED_AT_DUE.has(cycle.reason) ? 0 : 1;
  if (cycle?.result === "missed") failedAt = 3;
  let current = stage ? stage.step : -1;
  if (cycle?.stage === "failed") current = failedAt ?? 1;

  if (!cycle || !stage) {
    setText(status, "Ready for next dose");
  } else {
    const reason =
      cycle.result === "failed" || cycle.result === "missed" ? ` (${reasonText(cycle.reason)})` : "";
    setText(status, `${stage.label}${reason} · ${cycle.medication} · since ${formatTime(cycle.since)}`);
  }
  status.dataset.tone =
    cycle?.result === "failed" || cycle?.result === "missed"
      ? "bad"
      : cycle?.result === "taken"
      ? "good"
      : "";

  $$(".stepper li").forEach((item) => {
    const index = Number(item.dataset.step);
    let label = "Waiting";
    let kind = "upcoming";
    if (failedAt !== null && index === failedAt) {
      kind = "failed";
      label = "Failed";
    } else if (failedAt !== null && index > failedAt && index < 4) {
      kind = "skipped";
      label = "Skipped";
    } else if (index < current) {
      kind = "done";
      label = "Done";
    } else if (index === current) {
      kind = "current";
      label = "Active";
    }
    item.className = kind;
    setText(item.querySelector(".step-state"), label);
  });

  const failurePath = $("#failure-path");
  if (failurePath) {
    const alerted = failedAt !== null;
    failurePath.classList.toggle("active", alerted);
    setText(failurePath.querySelector(".step-state"), alerted ? "Triggered" : "Standby");
  }
}

// ---------------------------------------------------------------- schedules

async function loadSchedules() {
  try {
    allSchedules = await api("/schedules");
  } catch (err) {
    console.error("Failed to load schedules", err);
  }
  const activeCount = allSchedules.filter((s) => s.enabled).length;
  const pill = $("#schedule-count-pill");
  if (pill) {
    pill.textContent = `${activeCount} active`;
    pill.className = `pill ${activeCount > 0 ? "pill-good" : "pill-off"}`;
  }

  const list = $("#schedule-list");
  if (list) {
    list.replaceChildren();
    if (allSchedules.length === 0) {
      list.append(el("li", { class: "empty" }, "No schedules configured yet."));
    } else {
      for (const s of allSchedules) {
        const dayStr =
          s.days.length === 7 ? "Every day" : s.days.map((d) => DAY_SHORT[d] || d).join(", ");
        list.append(
          el(
            "li",
            { class: `schedule-card ${s.enabled ? "" : "is-disabled"}` },
            el("span", { class: "schedule-time" }, s.time_hhmm),
            el(
              "div",
              { class: "schedule-info" },
              el("strong", {}, s.medication),
              el("span", { class: "muted" }, `Slot ${s.slot} · ${dayStr}`)
            ),
            el(
              "div",
              { class: "schedule-actions" },
              el("button", { type: "button", class: "btn btn-secondary btn-tiny", onclick: () => startEdit(s) }, "Edit"),
              el(
                "button",
                { type: "button", class: "btn btn-secondary btn-tiny", onclick: () => toggleSchedule(s) },
                s.enabled ? "Pause" : "Resume"
              ),
              el("button", { type: "button", class: "btn btn-ghost btn-tiny", onclick: () => deleteSchedule(s) }, "Delete")
            )
          )
        );
      }
    }
  }
}

function resetScheduleForm() {
  const form = $("#schedule-form");
  if (!form) return;
  editingId = null;
  form.reset();
  $("#f-enabled").checked = true;
  const errBox = $("#form-errors");
  if (errBox) errBox.hidden = true;
  setText("#form-heading", "New Dose");
  setText("#form-submit", "Save");
  const cancel = $("#form-cancel");
  if (cancel) cancel.hidden = true;
}

function startEdit(schedule) {
  resetScheduleForm();
  editingId = schedule.id;
  $("#f-medication").value = schedule.medication;
  $("#f-slot").value = schedule.slot;
  $("#f-time").value = schedule.time_hhmm;
  $("#f-enabled").checked = schedule.enabled;
  $$('#schedule-form input[name="days"]').forEach((box) => {
    box.checked = schedule.days.includes(box.value);
  });
  setText("#form-heading", `Edit: ${schedule.medication}`);
  setText("#form-submit", "Save Changes");
  $("#form-cancel").hidden = false;
  $("#schedule-form").scrollIntoView({ behavior: "smooth", block: "start" });
}

function initScheduleForm() {
  const form = $("#schedule-form");
  if (!form) return;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errBox = $("#form-errors");
    if (errBox) errBox.hidden = true;

    const body = {
      medication: $("#f-medication").value,
      slot: $("#f-slot").value,
      time_hhmm: $("#f-time").value.slice(0, 5),
      days: $$('input[name="days"]:checked', form).map((b) => b.value),
      enabled: $("#f-enabled").checked,
    };

    const real = (lastSnapshot?.slots || []).filter((s) => s.in_dispenser).length;
    if (real && Number(body.slot) > real) {
      errBox.textContent = `The dispenser has slots 1 to ${real}.`;
      errBox.hidden = false;
      return;
    }

    const submit = $("#form-submit");
    submit.disabled = true;
    try {
      const editing = editingId !== null;
      const res = await api(editing ? `/schedules/${editingId}` : "/schedules", {
        method: editing ? "PUT" : "POST",
        json: body,
      });
      resetScheduleForm();
      setText("#form-status", res?.pending ? "Saved; applying schedule." : `Schedule ${editing ? "updated" : "added"}.`);
      await Promise.all([loadSchedules(), loadDoses()]);
    } catch (err) {
      if (errBox) {
        errBox.textContent = Object.values(err.errors || { err: "Invalid schedule" }).join(" · ");
        errBox.hidden = false;
      }
    } finally {
      submit.disabled = false;
    }
  });

  $("#form-cancel")?.addEventListener("click", () => {
    resetScheduleForm();
    setText("#form-status", "Edit cancelled.");
  });
}

async function toggleSchedule(schedule) {
  await api(`/schedules/${schedule.id}`, { method: "PUT", json: { enabled: !schedule.enabled } });
  await Promise.all([loadSchedules(), loadDoses()]);
}

async function deleteSchedule(schedule) {
  if (!window.confirm(`Delete schedule for ${schedule.medication}?`)) return;
  await api(`/schedules/${schedule.id}`, { method: "DELETE" });
  if (editingId === schedule.id) resetScheduleForm();
  await Promise.all([loadSchedules(), loadDoses()]);
}

// ------------------------------------------------------------------- doses

async function loadDoses() {
  try {
    const [history, upcoming] = await Promise.all([
      api("/doses?status=taken,missed,failed&limit=100"),
      api("/doses?status=pending,active&order=asc&limit=15"),
    ]);
    allHistory = history;
    allUpcoming = upcoming;
  } catch (err) {
    console.error("Failed to load doses", err);
  }

  const today = new Date((simNow ?? Date.now() / 1000) * 1000).toDateString();
  const counts = { taken: 0, missed: 0, failed: 0 };
  for (const d of allHistory) {
    if (new Date(d.due_ts * 1000).toDateString() === today && counts[d.status] !== undefined) {
      counts[d.status] += 1;
    }
  }
  setText("#summary-today", `${counts.taken} taken`);
  setText("#summary-today-sub", `${counts.missed} missed · ${counts.failed} failed`);

  const totalAll = allHistory.length;
  const takenAll = allHistory.filter((d) => d.status === "taken").length;
  const missedAll = allHistory.filter((d) => d.status === "missed").length;
  const failedAll = allHistory.filter((d) => d.status === "failed").length;
  setText("#adh-rate", totalAll ? `${Math.round((takenAll / totalAll) * 100)}%` : "—");
  setText("#adh-total", `${totalAll} total`);
  setText("#adh-taken", String(takenAll));
  setText("#adh-missed", String(missedAll));
  setText("#adh-failed", String(failedAll));

  renderUpcomingList();
  renderHistoryTable();
  if (lastSnapshot) renderPatient(lastSnapshot);
}

function renderUpcomingList() {
  const list = $("#upcoming-list");
  if (!list) return;
  list.replaceChildren();
  if (allUpcoming.length === 0) {
    list.append(el("li", { class: "empty" }, "No upcoming doses queued."));
    return;
  }
  for (const d of allUpcoming) {
    list.append(
      el(
        "li",
        {},
        el("span", { class: "upcoming-time" }, formatTime(d.due_ts, false)),
        el("strong", {}, d.medication),
        el("span", { class: "muted" }, `Slot ${d.slot}`)
      )
    );
  }
}

function renderHistoryTable() {
  const rows = $("#history-rows");
  if (!rows) return;
  rows.replaceChildren();

  const filtered = allHistory.filter((d) => {
    if (historyStatusFilter !== "all" && d.status !== historyStatusFilter) return false;
    if (historySearchTerm && !d.medication.toLowerCase().includes(historySearchTerm)) return false;
    return true;
  });

  if (filtered.length === 0) {
    rows.append(el("tr", {}, el("td", { colspan: 5 }, "No matching dose records.")));
    return;
  }

  for (const d of filtered.slice(0, 50)) {
    rows.append(
      el(
        "tr",
        {},
        el("td", {}, formatTime(d.due_ts)),
        el("td", {}, el("strong", {}, d.medication)),
        el("td", {}, `Slot ${d.slot}`),
        el("td", {}, el("span", { class: `pill status-${d.status}` }, d.status)),
        el("td", {}, historyNote(d))
      )
    );
  }
}

// The note column: the reason, and for a failed or missed dose what the
// caregiver decided (or the buttons to decide).
function historyNote(d) {
  const reason = reasonText(d.reason);
  if (d.status === "taken" && d.decision === "given") return "Given by the caregiver";
  if (d.status !== "failed" && d.status !== "missed") return reason || "—";
  const box = el("div", {}, reason || "—");
  if (d.decision === "manual") {
    box.append(
      el("div", { class: "muted" }, "Left for you to give by hand. "),
      el(
        "button",
        { type: "button", class: "btn btn-secondary btn-tiny", onclick: () => decideDose(null, "given", d.id) },
        "Mark as given"
      )
    );
  } else {
    if (d.decision === "resend") box.append(el("div", { class: "muted" }, "Sent again with the car"));
    box.append(el("div", {}, decisionButtons(d.id)));
  }
  return box;
}

function initHistoryFilters() {
  $$(".filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".filter-pill").forEach((b) => b.classList.remove("is-active"));
      btn.classList.add("is-active");
      historyStatusFilter = btn.dataset.statusFilter || "all";
      renderHistoryTable();
    });
  });
  $("#history-search")?.addEventListener("input", (e) => {
    historySearchTerm = e.target.value.trim().toLowerCase();
    renderHistoryTable();
  });
}

// ----------------------------------------------------------- notifications

function ingestNotifications(items) {
  for (const n of items) {
    known.set(n.id, n);
  }
  renderNotifications();
}

function renderNotifications() {
  const list = $("#notification-list");
  const badge = $("#bell-badge");
  const all = [...known.values()].sort((a, b) => (b.ts || 0) - (a.ts || 0));
  const unacked = all.filter((n) => !n.acked);

  if (badge) {
    badge.hidden = unacked.length === 0;
    badge.textContent = String(unacked.length);
    const hasCrit = unacked.some((n) => n.level === "critical");
    badge.dataset.level = hasCrit ? "critical" : unacked.length ? "warning" : "";
  }

  setText("#summary-alerts", unacked.length ? `${unacked.length} active` : "Clear");

  // A dose that failed or was missed asks the caregiver what to do: that
  // question comes first, rings, and rings again with every repeat.
  const question = unacked.find((n) => n.ask === "resend_or_manual");
  const banner = $("#escalation-banner");
  const latestCrit = question || unacked[0];
  if (banner) {
    banner.hidden = !latestCrit;
    if (latestCrit) {
      banner.dataset.level = latestCrit.level || "critical";
      setText("#escalation-banner-msg", latestCrit.message);
      const asking = latestCrit === question;
      const resend = $("#escalation-banner-resend");
      const manual = $("#escalation-banner-manual");
      if (resend) {
        resend.hidden = !asking;
        resend.onclick = () => decideDose(latestCrit, "resend");
      }
      if (manual) {
        manual.hidden = !asking;
        manual.onclick = () => decideDose(latestCrit, "manual");
      }
      $("#escalation-banner-ack").hidden = asking;
      $("#escalation-banner-ack").onclick = () => ackNotification(latestCrit.id);
    }
  }
  if (question && $("#escalation-banner")) {
    const key = `${question.id}:${question.repeat || 0}`;
    if (key !== rungQuestion) {
      rungQuestion = key;
      patientAlarm.ring();
    }
  }

  if (!list) return;
  list.replaceChildren();
  if (all.length === 0) {
    list.append(el("li", { class: "empty" }, "No alerts yet."));
    return;
  }
  for (const n of all.slice(0, 30)) {
    list.append(
      el(
        "li",
        { class: `notification level-${n.level || "info"} ${n.acked ? "" : "unread"}` },
        el("span", { class: "level-badge" }, n.level || "alert"),
        el("span", { class: "notification-time" }, formatTime(n.ts)),
        el("p", { class: "notification-message" }, n.message),
        n.acked
          ? el("span", { class: "acked" }, n.ask ? "Answered" : "Acknowledged")
          : n.ask === "resend_or_manual"
            ? decisionButtons(n.dose_id, n)
            : el(
                "button",
                { type: "button", class: "btn btn-secondary btn-tiny", onclick: () => ackNotification(n.id) },
                "Acknowledge"
              )
      )
    );
  }
}

let rungQuestion = null;

function decisionButtons(doseId, notification = null) {
  return el(
    "span",
    { class: "decision-actions" },
    el(
      "button",
      { type: "button", class: "btn btn-crimson btn-tiny", onclick: () => decideDose(notification, "resend", doseId) },
      "Resend the dose"
    ),
    el(
      "button",
      { type: "button", class: "btn btn-secondary btn-tiny", onclick: () => decideDose(notification, "manual", doseId) },
      "I'll give it manually"
    )
  );
}

async function decideDose(notification, decision, doseId = notification?.dose_id) {
  if (doseId == null) return;
  if (decision === "given" && !window.confirm("Mark this dose as given by you?")) return;
  try {
    await api(`/doses/${doseId}/decision`, { method: "POST", json: { decision } });
  } catch (err) {
    window.alert(Object.values(err.errors || {}).join("\n") || "Could not save the answer.");
    return;
  }
  // the answer also acknowledges the question
  for (const [id, n] of known) {
    if (n.dose_id === doseId && n.ask && !n.acked) known.set(id, { ...n, acked: true });
  }
  renderNotifications();
  await loadDoses();
}

async function ackNotification(id) {
  await api(`/notifications/${encodeURIComponent(id)}/ack`, { method: "POST" });
  const item = known.get(id);
  if (item) known.set(id, { ...item, acked: true });
  renderNotifications();
}

function initNotificationPopup() {
  const bell = $("#notif-bell");
  const panel = $("#notif-panel");
  if (!bell || !panel) return;
  const toggle = (open) => {
    const show = open ?? panel.hidden;
    panel.hidden = !show;
    bell.setAttribute("aria-expanded", String(show));
  };
  bell.addEventListener("click", () => toggle());
  $("#notif-close")?.addEventListener("click", () => toggle(false));
  $("#summary-open-notifs")?.addEventListener("click", () => toggle(true));
  $("#escalation-banner-open")?.addEventListener("click", () => toggle(true));
  $("#ack-all")?.addEventListener("click", async () => {
    for (const [id, n] of known) {
      if (!n.acked && !n.ask) await ackNotification(id);   // questions need an answer, not an ack
    }
  });
}

// -------------------------------------------------------- SSE & controls

function setConnection(mode, label) {
  const box = $("#conn-status");
  if (box) box.dataset.mode = mode;
  setText("#conn-text", label);
}

let pollTimer = null;
function startPolling() {
  setConnection("polling", "Polling");
  if (pollTimer) return;
  pollTimer = setInterval(async () => {
    try {
      const snap = await api("/state");
      renderState(snap);
    } catch {
      setConnection("offline", "Offline");
    }
  }, 2500);
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function connectStream() {
  if (!("EventSource" in window)) {
    startPolling();
    return;
  }
  const source = new EventSource("/stream");
  source.addEventListener("open", () => {
    stopPolling();
    setConnection("live", "Live");
  });
  source.addEventListener("error", () => startPolling());
  source.addEventListener("state", (e) => renderState(JSON.parse(e.data)));
  source.addEventListener("notification", (e) => ingestNotifications([JSON.parse(e.data)]));
  source.addEventListener("schedules", () => loadSchedules());
  source.addEventListener("doses", () => loadDoses());
}

function initControls() {
  $$(".js-trigger").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api("/trigger", { method: "POST" });
        $$(".js-trigger-status").forEach((n) => setText(n, "Test dose triggered."));
      } finally {
        setTimeout(() => (btn.disabled = false), 1500);
      }
    });
  });

  // the patient and caregiver pages ring: sound is always on
  if ($("#patient-card") || $("#escalation-banner")) patientAlarm.init();

  $("#patient-confirm")?.addEventListener("click", async () => {
    await api("/confirm", { method: "POST" });
    patientConfirmedAt = Date.now();
    if (lastSnapshot) renderPatient(lastSnapshot);
  });

  const alertsToggle = $("#alerts-toggle");
  if (alertsToggle) {
    alertsToggle.checked = prefs.alerts;
    alertsToggle.addEventListener("change", () => {
      prefs.alerts = alertsToggle.checked;
      savePrefs();
    });
  }
}

(async function start() {
  initTabs();
  initSingleProfileForm();
  initScheduleForm();
  initHistoryFilters();
  initControls();
  initStopButtons();
  initHome();
  initNotificationPopup();

  await Promise.all([loadPatientProfile(), loadSchedules(), loadDoses()]);
  try {
    const notifs = await api("/notifications");
    ingestNotifications(notifs);
  } catch {
    /* ignore */
  }
  try {
    const snap = await api("/state");
    renderState(snap);
  } catch {
    /* ignore */
  }
  connectStream();
})();