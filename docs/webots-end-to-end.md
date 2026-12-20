# One full delivery in Webots, driven by the backend

The backend schedules the dose, the simulated dispenser loads it, and the
navigator drives the Webots car: out of the dock, search the flat for the
patient's face, park in front of them, wait for the cup to be emptied, then
back into the dock. Nothing in the old Webots `stage2/deliver.py` script is
used.

## What has to be ready

- Mosquitto running on the laptop (port 1883).
- The Webots project at `Desktop\MediAgent-webots-sim\mediagent_webots`, with
  car code `2026-12-20b` (it reads `action` and answers `robot/alert`).
- A map of the flat from Stage 1 (`maps\delivery_map.npy` in the Webots
  project, or run the mapping with `--map-home`).
- A photo of the patient's face. For Webots that is
  `worlds\textures\patient_face.jpg`.
- A Python with the vision packages (torch, ultralytics, onnxruntime,
  transformers) and Flask. On this laptop that is the Python 3.11 that Webots
  uses (`%LOCALAPPDATA%\Programs\Python\Python311`). The project venv does not
  have the vision packages.

## Steps

1. In Webots: **File > Reload World**, then press play. The car prints its
   camera address in the Webots console.
2. In PowerShell, in the backend folder:

   ```powershell
   cd C:\Users\aliah\OneDrive\Desktop\MediAgent
   $sim = "C:\Users\aliah\Desktop\MediAgent-webots-sim\mediagent_webots"
   $env:MEDIAGENT_MODELS = "$sim\vision\models"
   & "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe" -m backend.main --webots --dashboard --maps "$sim\maps" --patient-photos "$sim\worlds\textures\patient_face.jpg"
   ```

3. Open the two pages with sound always on (each in its own window):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\open-dashboard.ps1 caregiver
   powershell -ExecutionPolicy Bypass -File scripts\open-dashboard.ps1 patient
   ```

   and add a schedule two minutes from now on the caregiver page. In a normal
   browser window (or on a phone) the sound turns on by itself at the first
   touch or click anywhere on the page; browsers do not allow sound before
   that. Each browser remembers whether it is the caregiver's or the
   patient's, so use separate windows (the script does) for the two pages.
4. Watch it run:
   - the dispenser loads the dose and the car's cup gets the pill's weight,
   - the car leaves the dock and looks for the patient (the first delivery
     also loads the vision models, which takes a little longer),
   - when it parks, the patient page turns red, rings and asks the patient to
     take the medicine; it rings again with every reminder (every 15 s with
     `--dashboard`),
   - tap "I Took My Medicine": the dose turns to taken, the car drives home
     and reverses into the dock.

   Nothing confirms on its own in Webots. Without the tap, the dose is missed
   when the confirmation time runs out (2 minutes with `--dashboard`) and the
   caregiver gets a critical alert.

### When a dose is missed or fails

The caregiver page turns red, rings and asks: "Send the car again, or will you give it
yourself?". It rings again every minute (`--dashboard`) until answered:

- **Resend the dose**: the car goes out again as soon as it is back at the
  dock. If the pill is still in its cup (the Webots car reports the cup's
  weight) no new pill is dispensed. If the cup is empty a new pill is
  dispensed, and if the car had reached the patient the caregiver gets a
  warning that the patient may already have taken the first one.
- **I'll give it manually**: the car stays at the dock and the dose shows
  "Left for you to give by hand" in History, with a "Mark as given" button.

Every answer is saved in the events table (`decision`, `resend`).

To place the people first, send for example
`{"cmd": "move_patient", "room": "kitchen"}` on `mediagent/sim/control`.
To also test the cup weight backup, send `{"cmd": "auto_take", "on": true}`:
the patient in Webots then lifts the cup 5 s after the car arrives (if it is
within 1.2 m). If no one taps, the dose counts as taken by weight when the
confirmation time runs out, and the caregiver gets a warning that the patient
did not confirm.

## Mapping the flat from the backend

Add `--map-home` to the command above. The car maps the empty flat first and
saves the map in the `--maps` folder (as `explored_plan.npy`); doses wait until
it is back on the dock. The search uses `delivery_map.npy` when there is one,
so delete or rename it to use the new map.

## When something goes wrong

- `car_code_mismatch`: Webots is still running the old car code. Reload the
  world.
- `no_patient_photo`: the photo has no face the models can find.
- `patient_not_found`: the search ended without finding the patient. The
  pictures it took are in `backend\navigator\data\deliveries`.
