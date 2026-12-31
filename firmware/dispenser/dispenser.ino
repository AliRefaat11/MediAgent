// =====================================================================
//  MediAgent DISPENSER - 2 tubes, flat panel
//
//  Waits for a "load" command from the Scheduling Agent (MQTT), checks that
//  the car is parked, turns one wheel once, and reports the result.
//  USE_BEAMS = false: nothing is counted or checked. true: two IR beams check
//  that exactly one pill fell, and the refill button and pill counts work.
//
//  Edit config.h first. Run the dispenser_test sketch before this one.
//
//  Board: ESP32 Dev Module (esp32 core 3.x or newer)
//  Libraries (Tools > Manage Libraries):
//    "PubSubClient" by Nick O'Leary,  "ArduinoJson" by Benoit Blanchon (7.x)
//
//  Pins:  servo 1 G25, servo 2 G26 | IR LEDs G14 | beam A G32, beam B G16
//         hall G17 | green LED G18, red LED G19 | buzzer G23 | button G13
//
//  Button:  short press            = "I checked the cup": clears the error
//           hold 2 s               = refill mode, tube 1 (green blinks 1x)
//             short press          = other tube (green blinks 2x)
//             hold 2 s             = "this tube is now full", saves and leaves
//             nothing for 20 s     = leaves without saving
//  Green:   on = ready, slow blink = no Wi-Fi/MQTT, fast blink = dispensing
//  Red:     on = the last load failed
//  Serial (115200):  i = show status,  f = forget the last dose (tests only)
//
//  Student prototype and assistive aid, not a certified medical device.
// =====================================================================
#include <WiFi.h>
#include <Preferences.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include "config.h"
#include "beam_counter.h"

// ---------- pins ----------
const int SERVO[2] = {25, 26};
const int IR_LEDS = 14, BEAM_A = 32, BEAM_B = 16;
const int HALL = 17, GREEN = 18, RED = 19, BUZZER = 23, BUTTON = 13;

// ---------- topics (same as backend/protocol.py) ----------
const char *T_COMMAND = "mediagent/dispenser/command";
const char *T_STATUS  = "mediagent/dispenser/status";
const char *T_STATE   = "mediagent/dispenser/state";

// ---------- timing (ms). Worst case about 7 s; the backend waits 10 s ----------
const uint32_t CAR_WAIT = 2000, TURN = 700, WATCH = 1500, WIGGLE_STEP = 120;
const uint32_t WATCH_AGAIN = 1000, SETTLE = 500, HEARTBEAT = 1000;
const double SAME_DOSE_S = 20 * 60;   // the backend drops doses older than 15 min

// ---------- the last dose, kept in flash ----------
// This is what prevents a double dose: a repeated command for a dose that
// already dropped (or may have dropped) is answered without moving a wheel.
enum Outcome : uint8_t { NONE, STARTED, LOADED, DOUBLE_DROP, JAM, CAR_LEFT, INTERRUPTED };
const char *OUTCOME_ERROR[] = {"", "interrupted", "", "double_drop", "jam", "car_left", "interrupted"};
struct DoseRecord { int64_t id; double ts; uint8_t outcome; };
DoseRecord dose = {-1, 0, NONE};
int dosePills = 0;                    // pills seen for this dose, all attempts together

// ---------- current job ----------
enum Phase { IDLE, WAIT_CAR, TURN_DOWN, WATCHING, WIGGLING, WATCHING_AGAIN, TURN_UP, SETTLING };
Phase phase = IDLE;
uint32_t phaseSince = 0;
int jobSlot = 0, jobAttempt = 1, wiggles = 0;   // jobSlot is 0 or 1

bool errorState = false;
String lastError = "";
int stock[2] = {0, 0};
String lastMsgId = "";
// True after anything that may have left an unexpected pill in the cup. Nothing
// more is dispensed until a person checks the cup and presses the button.
bool cupLocked = false;

// ---------- replies waiting to be sent ----------
struct Reply { bool used; int64_t doseId; int slot, attempt; bool loaded; const char *error; };
Reply outbox[3] = {};

WiFiClient net;
PubSubClient mqtt(net);
Preferences flash;
BeamCounter beams;
portMUX_TYPE beamLock = portMUX_INITIALIZER_UNLOCKED;
volatile bool beamsArmed = false;
bool stateDirty = true;               // send dispenser/state now
double clockOffset = 0;               // backend time minus our uptime, from its messages

// ===================================================================== beams
// Pull-up wiring: LOW = the receiver sees the LED, HIGH = beam blocked.
bool IRAM_ATTR beamBlocked() { return USE_BEAMS && (digitalRead(BEAM_A) == HIGH || digitalRead(BEAM_B) == HIGH); }

void IRAM_ATTR onBeam() {
  portENTER_CRITICAL_ISR(&beamLock);
  if (beamsArmed) beams.update(beamBlocked(), micros());
  portEXIT_CRITICAL_ISR(&beamLock);
}

int takePills() {                     // pills since the last call
  portENTER_CRITICAL(&beamLock);
  if (beamsArmed) beams.update(beamBlocked(), micros());
  int n = beams.pills;
  beams.pills = 0;
  portEXIT_CRITICAL(&beamLock);
  return n;
}

// LEDs off: both receivers must go dark. LEDs on: both must see light.
// Catches a dead LED or receiver, sunlight, and a pill stuck in the chute.
bool beamSelfTest() {
  if (!USE_BEAMS) return true;
  beamsArmed = false;
  digitalWrite(IR_LEDS, LOW);  delay(5);
  bool dark = digitalRead(BEAM_A) == HIGH && digitalRead(BEAM_B) == HIGH;
  digitalWrite(IR_LEDS, HIGH); delay(5);
  bool light = !beamBlocked();
  if (!dark)  Serial.println("Beams: a receiver sees light with the IR LEDs off (sunlight? wiring?)");
  if (!light) Serial.println("Beams: blocked (pill in the chute? LED or receiver moved?)");
  beamsArmed = true;
  return dark && light;
}

bool carParked() { return !REQUIRE_CAR || digitalRead(HALL) == LOW; }

// ==================================================================== servos
int servoUs[2], servoTarget[2];
uint32_t servoIdleAt[2] = {0, 0}, servoStepAt = 0;
bool servoOn[2] = {false, false};

void servoPulse(int s, int us) {      // 50 Hz, 14 bit, as in the car sketches
  ledcWrite(SERVO[s], (uint32_t)us * 16383UL / 20000UL);
  servoUs[s] = us;
  servoOn[s] = true;
}
void servoGo(int s, int us) { servoTarget[s] = us; }

// Moves in small steps, which is gentler on the pill and on the 5 V buck.
void servoLoop() {
  uint32_t now = millis();
  if (now - servoStepAt < 10) return;
  servoStepAt = now;
  for (int s = 0; s < 2; s++) {
    if (servoUs[s] != servoTarget[s]) {
      int step = max(1, abs(NOTCH_DOWN_US[s] - NOTCH_UP_US[s]) * 10 / (int)(TURN - 200));
      int d = constrain(servoTarget[s] - servoUs[s], -step, step);
      servoPulse(s, servoUs[s] + d);
      servoIdleAt[s] = now + 600;
    } else if (servoOn[s] && phase == IDLE && (int32_t)(now - servoIdleAt[s]) > 0) {
      ledcWrite(SERVO[s], 0);         // stop the pulses: no buzzing while idle
      servoOn[s] = false;
    }
  }
}

// ============================================================ LEDs and buzzer
int beepsLeft = 0;
uint32_t beepMs = 0, beepAt = 0;
bool beepOn = false;

void beep(int times, uint32_t ms) { beepsLeft = times; beepMs = ms; beepAt = millis(); beepOn = false; }

void buzzerLoop() {
  if ((!beepsLeft && !beepOn) || (int32_t)(millis() - beepAt) < 0) return;
  beepOn = !beepOn;
  ledcWriteTone(BUZZER, beepOn ? 2000 : 0);
  if (beepOn) beepsLeft--;
  beepAt = millis() + (beepOn ? beepMs : 150);
}

bool refillMode = false;
int refillSlot = 0;
uint32_t refillSince = 0;

void ledLoop() {
  uint32_t t = millis();
  bool green;
  if (refillMode) {                   // 1 or 2 blinks, then a pause
    uint32_t p = t % 1500;
    green = p < 150 || (refillSlot == 1 && p >= 350 && p < 500);
  } else if (phase != IDLE) green = t / 100 % 2;
  else if (!mqtt.connected()) green = t / 700 % 2;
  else green = true;
  digitalWrite(GREEN, green);
  digitalWrite(RED, errorState);
}

// ===================================================================== flash
void saveDose()  { flash.putBytes("dose", &dose, sizeof(dose)); }
void saveStock() { flash.putInt("tube1", stock[0]); flash.putInt("tube2", stock[1]); stateDirty = true; }

void setOutcome(Outcome o) { dose.outcome = o; saveDose(); }
void lockCup(bool on) { if (on != cupLocked) { cupLocked = on; flash.putBool("locked", on); } }

// ================================================================== messages
void addEnvelope(JsonDocument &doc) {
  char id[33];
  snprintf(id, sizeof(id), "%08lx%08lx%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random(),
           (unsigned long)esp_random(), (unsigned long)esp_random());
  doc["v"] = 1;
  doc["msg_id"] = id;
  doc["ts"] = clockOffset ? clockOffset + millis() / 1000.0 : 0;
  doc["source"] = "dispenser";
}

bool publishJson(const char *topic, JsonDocument &doc, bool retain) {
  char buf[512];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  return mqtt.publish(topic, (const uint8_t *)buf, n, retain);
}

void queueReply(int64_t doseId, int slot, int attempt, bool loaded, const char *error) {
  int k = 0;
  while (k < 2 && outbox[k].used) k++;
  outbox[k] = {true, doseId, slot, attempt, loaded, error};
}

void sendReplies() {
  for (Reply &r : outbox) {
    if (!r.used || !mqtt.connected()) continue;
    JsonDocument doc;
    addEnvelope(doc);
    doc["dose_id"] = r.doseId;
    doc["loaded"] = r.loaded;
    char slot[8];
    snprintf(slot, sizeof(slot), "%d", r.slot);
    doc["slot"] = slot;
    doc["attempt"] = r.attempt;
    if (!r.loaded) doc["error"] = r.error;
    if (publishJson(T_STATUS, doc, false)) {
      r.used = false;
      Serial.printf("Reply: dose %lld attempt %d -> %s\n", (long long)r.doseId, r.attempt,
                    r.loaded ? "loaded" : r.error);
    }
  }
}

void sendState() {
  static uint32_t last = 0;
  static bool lastCar = false;
  bool car = digitalRead(HALL) == LOW;
  if (car != lastCar) { lastCar = car; stateDirty = true; }
  if (!mqtt.connected() || (!stateDirty && millis() - last < HEARTBEAT)) return;
  JsonDocument doc;
  addEnvelope(doc);
  doc["dose_id"] = nullptr;
  doc["online"] = true;
  doc["state"] = phase != IDLE ? "LOADING" : errorState ? "ERROR" : "IDLE";
  if (USE_BEAMS) {                    // without beams we do not know the counts
    doc["slots"]["1"] = stock[0];
    doc["slots"]["2"] = stock[1];
  }
  doc["robot_present"] = car;
  if (errorState) doc["last_error"] = lastError;
  if (publishJson(T_STATE, doc, true)) { last = millis(); stateDirty = false; }
}

// ================================================================== the drop
void setPhase(Phase p) { phase = p; phaseSince = millis(); stateDirty = true; }

void fail(const char *error) {
  errorState = true;
  lastError = error;
  beep(strcmp(error, "double_drop") ? 2 : 1, strcmp(error, "double_drop") ? 150 : 1000);
}

void finish(bool loaded, const char *error) {
  queueReply(dose.id, jobSlot + 1, jobAttempt, loaded, error);
  if (loaded) { errorState = false; beep(1, 80); }
  else fail(error);
  setPhase(IDLE);
}

void usePills(int n) {                // pills left the tube of the current dose
  dosePills += n;
  stock[jobSlot] = max(0, stock[jobSlot] - n);
  saveStock();
}

void startLoad(int64_t id, double ts, int slot, int attempt) {
  if (phase != IDLE) {
    // The backend asks again for the dose we are working on: answer that attempt.
    if (id == dose.id && slot == jobSlot + 1) jobAttempt = attempt;
    else queueReply(id, slot, attempt, false, "busy");
    return;
  }
  if (refillMode) { queueReply(id, slot, attempt, false, "refill_mode"); return; }
  if (slot < 1 || slot > 2) { queueReply(id, slot, attempt, false, "bad_slot"); fail("bad_slot"); stateDirty = true; return; }

  bool same = id == dose.id && fabs(ts - dose.ts) < SAME_DOSE_S;
  if (same && dose.outcome != NONE && dose.outcome != JAM) {
    Serial.printf("Dose %lld was already handled, no second pill.\n", (long long)id);
    queueReply(id, slot, attempt, dose.outcome == LOADED, OUTCOME_ERROR[dose.outcome]);
    if (dose.outcome == LOADED) { lockCup(false); errorState = false; stateDirty = true; }
    return;
  }
  if (cupLocked) { queueReply(id, slot, attempt, false, "check_cup"); fail("check_cup"); stateDirty = true; return; }
  if (!same) { dose = {id, ts, NONE}; dosePills = 0; }
  jobSlot = slot - 1;
  jobAttempt = attempt;
  Serial.printf("Load: dose %lld, tube %d, attempt %d\n", (long long)id, slot, attempt);
  if (USE_BEAMS && stock[jobSlot] <= 0) { finish(false, "slot_empty"); return; }
  setPhase(WAIT_CAR);
}

void dispenseLoop() {
  int fell = takePills();
  uint32_t t = millis() - phaseSince;

  if (phase == IDLE || phase == WAIT_CAR) {
    if (!fell) { if (phase == IDLE) return; }
    else {
      // A pill came down late, after we reported a jam. Remember it, so the
      // next attempt for this dose does not drop another one.
      Serial.println("A pill fell while no wheel was turning!");
      delay(100);                     // a falling pill is gone by now, a dead LED is not
      fell += takePills();
      if (dose.outcome == JAM && !beamBlocked()) {
        usePills(fell);
        setOutcome(dosePills > 1 ? DOUBLE_DROP : LOADED);
        if (phase == WAIT_CAR) { lockCup(dosePills > 1); finish(dosePills == 1, "double_drop"); return; }
      }
      lockCup(true);
      fail("stray_pill");
      stateDirty = true;
      if (phase == IDLE) return;
      finish(false, "stray_pill");
      return;
    }
  }

  if (fell && phase != WAIT_CAR) { usePills(fell); Serial.printf("Pill seen (%d)\n", dosePills); }

  switch (phase) {
    case WAIT_CAR:
      if (!carParked()) {
        if (t >= CAR_WAIT) finish(false, "no_robot");
        return;
      }
      if (!beamSelfTest()) { finish(false, "sensor_fault"); return; }
      setOutcome(STARTED);            // saved BEFORE moving, in case the power fails now
      wiggles = 0;
      servoGo(jobSlot, NOTCH_DOWN_US[jobSlot]);
      setPhase(TURN_DOWN);
      break;
    case TURN_DOWN:
      if (t >= TURN) setPhase(WATCHING);
      break;
    case WATCHING:
      if (dosePills || t >= (USE_BEAMS ? WATCH : SETTLE)) {
        if (dosePills || !USE_BEAMS) { servoGo(jobSlot, NOTCH_UP_US[jobSlot]); setPhase(TURN_UP); }
        else setPhase(WIGGLING);
      }
      break;
    case WIGGLING: {                  // shake a sticky pill loose: 3 small moves
      if (t < WIGGLE_STEP) break;
      int down = NOTCH_DOWN_US[jobSlot], back = down + (NOTCH_UP_US[jobSlot] - down) / 12;
      servoGo(jobSlot, wiggles % 2 ? down : back);
      if (++wiggles > 6) { servoGo(jobSlot, down); setPhase(WATCHING_AGAIN); }
      else phaseSince = millis();
      break;
    }
    case WATCHING_AGAIN:
      if (dosePills || t >= WATCH_AGAIN) { servoGo(jobSlot, NOTCH_UP_US[jobSlot]); setPhase(TURN_UP); }
      break;
    case TURN_UP:
      if (t >= TURN) setPhase(SETTLING);
      break;
    case SETTLING:
      if (t < SETTLE) break;
      if (USE_BEAMS && dosePills == 0) { setOutcome(JAM);         finish(false, "jam"); }
      else if (dosePills > 1)  { setOutcome(DOUBLE_DROP); lockCup(true); finish(false, "double_drop"); }
      else if (!carParked())   { setOutcome(CAR_LEFT);    lockCup(true); finish(false, "car_left"); }
      else                     { setOutcome(LOADED);      finish(true, ""); }
      break;
    default: break;
  }
}

// ====================================================================== MQTT
int readSlot(JsonVariant v) { return v.is<const char *>() ? atoi(v.as<const char *>()) : (v | 0); }

void onMessage(char * /*topic*/, uint8_t *payload, unsigned int length) {
  JsonDocument msg;
  if (deserializeJson(msg, (const char *)payload, length)) { Serial.println("Ignoring a message that is not JSON"); return; }
  if ((msg["v"] | 0) != 1) return;
  String msgId = msg["msg_id"] | "";
  if (msgId == "" || msgId == lastMsgId) return;     // MQTT may deliver a message twice
  lastMsgId = msgId;
  double ts = msg["ts"] | 0.0;
  if (ts > 0) clockOffset = ts - millis() / 1000.0;

  String action = msg["action"] | "";
  int slot = readSlot(msg["slot"]);
  if (action == "load") {
    if (!msg["dose_id"].is<int64_t>()) { Serial.println("Load without a dose_id: ignored"); return; }
    startLoad(msg["dose_id"].as<int64_t>(), ts, slot, msg["attempt"] | 1);
  } else if (action == "refill" && slot >= 1 && slot <= 2 && msg["count"].is<int>()) {
    stock[slot - 1] = constrain(msg["count"].as<int>(), 0, 99);
    saveStock();
    Serial.printf("Tube %d now has %d pills\n", slot, stock[slot - 1]);
    beep(1, 80);
  }
}

void networkLoop() {
  static uint32_t lastTry = 0;
  static bool wasConnected = false;
  if (mqtt.connected()) { mqtt.loop(); return; }
  if (wasConnected) { wasConnected = false; Serial.println("MQTT connection lost"); }
  // Connecting can block for a few seconds, so never do it while a wheel is turning.
  if (phase != IDLE || WiFi.status() != WL_CONNECTED) return;
  if (lastTry && millis() - lastTry < 3000) return;
  lastTry = millis();

  JsonDocument will;                  // the broker sends this if we disappear
  addEnvelope(will);
  will["dose_id"] = nullptr;
  will["state"] = "OFFLINE";
  will["online"] = false;
  char buf[256];
  serializeJson(will, buf, sizeof(buf));
  Serial.printf("Wi-Fi OK (%s), connecting to MQTT %s ... ", WiFi.localIP().toString().c_str(), MQTT_HOST);
  if (mqtt.connect("mediagent-dispenser", nullptr, nullptr, T_STATE, 1, true, buf)) {
    mqtt.subscribe(T_COMMAND, 1);
    wasConnected = true;
    stateDirty = true;
    Serial.println("connected");
  } else Serial.printf("failed (%d)\n", mqtt.state());
}

// ==================================================================== button
void shortPress() {
  if (refillMode) { refillSlot = 1 - refillSlot; refillSince = millis(); }
  else if (errorState && phase == IDLE) {
    errorState = false; stateDirty = true;
    lockCup(false);
    Serial.println("Error cleared");
  }
}

void longPress() {
  if (!USE_BEAMS) return;             // no counts, so no refill mode
  if (!refillMode) {
    if (phase != IDLE) return;
    refillMode = true; refillSlot = 0; refillSince = millis();
    Serial.println("Refill mode: tube 1. Short press = other tube, hold = full");
  } else {
    stock[refillSlot] = TUBE_FULL[refillSlot];
    saveStock();
    refillMode = false;
    errorState = cupLocked;           // a refill does not replace checking the cup
    Serial.printf("Tube %d set to %d pills\n", refillSlot + 1, stock[refillSlot]);
  }
  beep(1, 80);
}

void buttonLoop() {
  static bool down = false, longDone = false;
  static uint32_t changed = 0;
  bool now = digitalRead(BUTTON) == LOW;
  if (now != down && millis() - changed > 30) {
    down = now;
    if (!down && !longDone) shortPress();
    changed = millis();
    longDone = false;
  }
  if (down && !longDone && millis() - changed > 2000) { longDone = true; longPress(); }
  if (refillMode && millis() - refillSince > 20000) { refillMode = false; Serial.println("Refill mode off"); }
}

void serialLoop() {
  if (!Serial.available()) return;
  char c = Serial.read();
  if (c == 'i') {
    if (!USE_BEAMS) Serial.print("(pills are not counted) ");
    Serial.printf("Tube 1: %d pills, tube 2: %d | car %s | beams %s | Wi-Fi %s | MQTT %s | last error: %s\n",
                  stock[0], stock[1], digitalRead(HALL) == LOW ? "parked" : "absent",
                  !USE_BEAMS ? "not used" : beamBlocked() ? "BLOCKED" : "clear", WiFi.status() == WL_CONNECTED ? "ok" : "no",
                  mqtt.connected() ? "ok" : "no", lastError.c_str());
  } else if (c == 'f' && phase == IDLE) {
    dose = {-1, 0, NONE}; dosePills = 0; saveDose();
    Serial.println("Last dose forgotten");
  }
}

// ============================================================= setup and loop
void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n===== MediAgent dispenser =====");

  pinMode(IR_LEDS, OUTPUT); digitalWrite(IR_LEDS, USE_BEAMS);
  pinMode(BEAM_A, INPUT_PULLUP); pinMode(BEAM_B, INPUT_PULLUP);
  pinMode(HALL, INPUT_PULLUP); pinMode(BUTTON, INPUT_PULLUP);
  pinMode(GREEN, OUTPUT); pinMode(RED, OUTPUT);

  flash.begin("dispenser");
  stock[0] = flash.getInt("tube1", 0);         // 0 until the first refill
  stock[1] = flash.getInt("tube2", 0);
  if (flash.getBytesLength("dose") == sizeof(dose)) flash.getBytes("dose", &dose, sizeof(dose));
  cupLocked = flash.getBool("locked", false);
  if (dose.outcome == STARTED) {
    Serial.printf("Power was lost during dose %lld. It will not be repeated.\n", (long long)dose.id);
    lockCup(true);
    setOutcome(INTERRUPTED);
  }

  // Servos first and buzzer last, so the two servos share one PWM timer.
  for (int s = 0; s < 2; s++) ledcAttach(SERVO[s], 50, 14);
  ledcAttach(BUZZER, 2000, 8);
  ledcWriteTone(BUZZER, 0);
  for (int s = 0; s < 2; s++) {                // one at a time, to go easy on the 5 V buck
    servoPulse(s, NOTCH_UP_US[s]);
    servoTarget[s] = NOTCH_UP_US[s];
    delay(700);
  }

  if (USE_BEAMS) {
    attachInterrupt(digitalPinToInterrupt(BEAM_A), onBeam, CHANGE);
    attachInterrupt(digitalPinToInterrupt(BEAM_B), onBeam, CHANGE);
  }
  if (!beamSelfTest()) fail("sensor_fault");
  else if (cupLocked) fail("check_cup");

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(768);
  mqtt.setKeepAlive(5);
  mqtt.setSocketTimeout(3);
  if (USE_BEAMS) Serial.printf("Tube 1: %d pills, tube 2: %d pills\n", stock[0], stock[1]);
  else Serial.println("Pills are not counted here (USE_BEAMS = false)");
}

void loop() {
  networkLoop();
  dispenseLoop();
  servoLoop();
  sendReplies();
  sendState();
  buttonLoop();
  buzzerLoop();
  ledLoop();
  serialLoop();
  delay(1);
}
