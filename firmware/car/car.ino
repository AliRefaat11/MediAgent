// =====================================================================
//  MediAgent DELIVERY CAR
//
//  Takes drive commands from the laptop (MQTT), keeps the speed and the heading
//  steady, works out its own position, and stops by itself for obstacles.
//  "goto" uses the driver that was trained in Webots (policy.h).
//
//  Edit config.h first. Setup steps and all commands: README.md
//
//  Board: ESP32 Dev Module (esp32 core 3.x or newer)
//  Libraries (Tools > Manage Libraries):
//    "PubSubClient" by Nick O'Leary,  "ArduinoJson" by Benoit Blanchon (7.x),
//    "LiquidCrystal I2C" by Frank de Brabander
//
//  Pins:  left motor ENA 25 IN1 26 IN2 27 | right motor ENB 14 IN3 32 IN4 33
//         sonar TRIG 4 ECHO 18 (divider)  | wheel IR left G35, right G34
//         cup IR G16 | camera servo G17   | buzzer G23 | LCD + MPU6050 G21/G22
//
//  Student prototype and assistive aid, not a certified medical device.
// =====================================================================
#include <WiFi.h>
#include <Wire.h>
#include <esp_timer.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <LiquidCrystal_I2C.h>
#include "config.h"
#include "policy.h"
#include "band.h"

const char *CODE_VERSION = "car-2026-12-30b";

// ---------- pins ----------
const int ENA = 25, IN1 = 26, IN2 = 27, ENB = 14, IN3 = 32, IN4 = 33;
const int TRIG = 4, ECHO = 18, IR_LEFT = 35, IR_RIGHT = 34, IR_CUP = 16;
const int SERVO_CAM = 17, BUZZER = 23;
const uint8_t MPU = 0x68;

// ---------- topics (same as backend/protocol.py and stage1/robot_link.py) ----------
const char *T_COMMAND = "mediagent/robot/command";
const char *T_MOTION  = "mediagent/robot/motion";
const char *T_EVENT   = "mediagent/robot/event";
const char *T_STATE   = "mediagent/robot/state";
const char *T_ODOM    = "mediagent/robot/odom";
const char *T_SONAR   = "mediagent/robot/sonar";
const char *T_BAND    = "mediagent/robot/band";

// ---------- numbers the learned driver was trained with (car_env.py): do not change ----------
const float RL_VMAX = 0.20, RL_WMAX = 2.0, RL_STEP_S = 0.096, RL_ARRIVED = 0.15, RL_MAX_START = 2.6;
const int   RL_MAX_STEPS = 200;

const float RAD = PI / 180.0;
const float M_PER_COUNT = PI * WHEEL_D / COUNTS_PER_TURN;
const uint32_t LOOP_US = 10000;               // the driving loop runs 100 times a second

enum Cmd : uint8_t { C_NONE, C_FORWARD, C_TURN, C_VELOCITY, C_GOTO };
const char *CMD_NAME[] = {"", "forward", "turn", "velocity", "goto"};
struct Motion {
  Cmd cmd;
  char id[24];
  float target, speed;                        // forward: metres, m/s.  turn: radians
  float v, w;                                 // velocity
  float x, y;                                 // goto: target.  forward: start point
  float heading, turned;                      // heading to hold, angle turned so far
  uint32_t start, ms;                         // start time, time limit
  uint32_t settle;                            // motors are off, waiting for the car to stand still
};
Motion m = {};

struct Wheel { int en, a, b; int power; uint32_t kickUntil; int dir; };
Wheel wl = {ENA, IN1, IN2, 0, 0, 1}, wr = {ENB, IN3, IN4, 0, 0, 1};

float x = 0, y = 0, theta = 0;                // position from wheels + gyro, start = 0, 0, 0
float gyroW = 0, gyroBias = 0, gyroSign = 1;  // rad/s, left turn = positive
bool  mpuOk = false;
float gRef[3] = {0, 0, 1}, gNow[3] = {0, 0, 1};
float tiltDeg = 0;
float speedNow = 0;                           // m/s, from the wheel counts
float trimV = 0, trimW = 0;                   // what the speed and turn control have learned so far
float cmdV = 0, cmdW = 0;                     // what the motors are asked to do now

float sonarCm = 400;                          // 400 = nothing seen
bool  sonarOk = false, blocked = false, blockedSent = false;

const char *state = "IDLE";
bool haveDose = false;
int64_t doseId = 0;
bool stateDirty = true, cupSeen = false;
String lastFault = "";
String lcdText[2] = {"MediAgent car", "starting"};
String patientText = "";                      // "Take Panadol" while the alert is on

WiFiClient net;
PubSubClient mqtt(net);
LiquidCrystal_I2C *lcd = nullptr;
double clockOffset = 0;
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

// =============================================================== wheel counters
volatile uint32_t countL = 0, countR = 0, lastL = 0, lastR = 0;
const uint32_t MIN_US = 6000;                 // 0.55 m/s = 22 ms per count, faster = flicker
void IRAM_ATTR onLeft()  { uint32_t t = micros(); if (t - lastL > MIN_US) { countL = countL + 1; lastL = t; } }
void IRAM_ATTR onRight() { uint32_t t = micros(); if (t - lastR > MIN_US) { countR = countR + 1; lastR = t; } }

// ======================================================================= sonar
// Measured with an interrupt, so the driving loop never waits for the echo.
// A real echo starts about 0.5 ms after the trigger and lasts at least 0.11 ms (2 cm, the sensor's
// shortest distance). Anything else on the wire is electrical noise: counted, not used.
volatile uint32_t echoUp = 0, echoDown = 0, echoUs = 0, trigAt = 0, noise = 0;
volatile bool echoStarted = false, echoDone = false;
void IRAM_ATTR onEcho() {
  uint32_t t = micros();
  if (digitalRead(ECHO)) {
    if (echoDone) {                           // up again at once = the same echo with a short gap
      if (t - echoDown < 150) echoDone = false; else noise = noise + 1;
    } else if (!echoStarted) {
      if (t - trigAt < 100 || t - trigAt > 5000) { noise = noise + 1; return; }
      echoUp = t; echoStarted = true;
    }
  } else if (echoStarted && !echoDone) {
    if (t - echoUp < 110) { echoStarted = false; noise = noise + 1; return; }
    echoUs = t - echoUp; echoDown = t; echoDone = true;
  }
}

void sonarReading(float cm) {
  static float last[5] = {400, 400, 400, 400, 400};
  for (int i = 4; i; i--) last[i] = last[i - 1];
  last[0] = cm;
  sonarCm = max(min(last[0], last[1]), min(max(last[0], last[1]), last[2]));   // the middle one of the last three
  // Three of the last five readings must be close. One or two wrong readings do not stop the car.
  int close = 0;
  for (float c : last) close += c < STOP_CM;
  blocked = close >= 3;
}

void sonarLoop() {
  static uint32_t sent = 0;
  static int silent = 0;
  uint32_t t = millis();
  if (t - sent < 60) return;
  if (digitalRead(ECHO) && t - sent < 250) return;       // some modules keep ECHO up for 0.2 s
  if (sent) {
    if (echoDone)         { silent = 0; sonarOk = true; sonarReading(echoUs > 23200 ? 400 : echoUs / 58.0); }
    else if (echoStarted) { silent = 0; sonarOk = true; sonarReading(400); }
    else if (++silent >= 4) sonarOk = false;             // ECHO never moves: a wire is off
  }
  echoStarted = false;
  echoDone = false;
  sent = t;
  digitalWrite(TRIG, LOW);  delayMicroseconds(2);
  digitalWrite(TRIG, HIGH); delayMicroseconds(10);
  digitalWrite(TRIG, LOW);
  trigAt = micros();
}

// ===================================================================== MPU6050
void mpuWrite(uint8_t reg, uint8_t v) { Wire.beginTransmission(MPU); Wire.write(reg); Wire.write(v); Wire.endTransmission(); }

bool mpuRead(float a[3], float &gz) {
  Wire.beginTransmission(MPU);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0 || Wire.requestFrom((int)MPU, 14) != 14) return false;
  int16_t r[7];
  for (int i = 0; i < 7; i++) { int hi = Wire.read(); r[i] = (int16_t)((hi << 8) | Wire.read()); }
  for (int i = 0; i < 3; i++) a[i] = r[i] / 16384.0;
  gz = r[6] / 65.5 * RAD;
  return true;
}

// The car must stand still. Finds the gyro error, which way is up, and so which way is left.
bool mpuStart() {
  mpuWrite(0x6B, 0);                          // wake up
  delay(50);
  mpuWrite(0x1A, 3);                          // filter motor vibration (44 Hz)
  mpuWrite(0x1B, 0x08);                       // 500 deg/s
  delay(50);
  float a[3], gz, sum[4] = {0, 0, 0, 0};
  for (int i = 0; i < 200; i++) {
    if (!mpuRead(a, gz)) return false;
    for (int k = 0; k < 3; k++) sum[k] += a[k] / 200;
    sum[3] += gz / 200;
    delay(4);
  }
  if (fabs(sum[2]) < 0.8) { Serial.println("MPU6050 is not lying flat: the car cannot measure turns"); return false; }
  gyroSign = sum[2] > 0 ? 1 : -1;             // mounted upside down = turns are mirrored
  gyroBias = sum[3];
  for (int k = 0; k < 3; k++) gRef[k] = gNow[k] = sum[k];
  Serial.printf("Gyro: error %.2f deg/s, mounted %s\n", gyroBias / RAD, gyroSign > 0 ? "right side up" : "upside down");
  return true;
}

// ====================================================================== motors
// Safety net: if the program hangs (for example inside the Wi-Fi code), a timer stops the motors.
volatile uint32_t loopAlive = 0;
volatile bool cutByTimer = false;
void watchdog(void *) {
  if (cutByTimer || millis() - loopAlive < 200 || (!wl.power && !wr.power)) return;
  cutByTimer = true;
  digitalWrite(IN1, LOW); digitalWrite(IN2, LOW); digitalWrite(IN3, LOW); digitalWrite(IN4, LOW);
}

void setWheel(Wheel &w, float power) {
  int p = constrain((int)lroundf(power), -255, 255);
  if (abs(p) < 40) p = 0;                     // too weak to turn the wheel, only makes noise
  uint32_t t = millis();
  if (p && (!w.power || (p > 0) != (w.power > 0))) w.kickUntil = t + 60;   // both wheels break loose together
  if (p) w.dir = p > 0 ? 1 : -1;
  w.power = p;
  if (p && (int32_t)(w.kickUntil - t) > 0) p = p > 0 ? max(p, 190) : min(p, -190);
  digitalWrite(w.a, p > 0);
  digitalWrite(w.b, p < 0);
  ledcWrite(w.en, abs(p));
}

float powerFor(float v) {                     // from the speed test
  float s = fabs(v), p;
  if (s < 0.005) return 0;
  if (s <= MAP_SPEED[0]) p = MAP_POWER[0];
  else {
    int i = 1;
    while (i < MAP_N - 1 && s > MAP_SPEED[i]) i++;
    p = MAP_POWER[i - 1] + (s - MAP_SPEED[i - 1]) / (MAP_SPEED[i] - MAP_SPEED[i - 1]) * (MAP_POWER[i] - MAP_POWER[i - 1]);
  }
  return v > 0 ? p : -p;
}

void motorsOff() { cmdV = cmdW = trimV = trimW = 0; setWheel(wl, 0); setWheel(wr, 0); }

// Drive at v (m/s) while turning at w (rad/s, left = +). The wheel counts correct the speed,
// the gyro corrects the turning, so unequal motors and a weaker battery do not matter.
void drive(float v, float w, float dt) {
  v = constrain(v, -MAX_SPEED, MAX_SPEED);
  w = constrain(w, -MAX_TURN, MAX_TURN);
  cmdV = v; cmdW = w;
  if (fabs(v) < 0.005 && fabs(w) < 0.02) { motorsOff(); return; }
  if (fabs(v) > 0.03) trimV = constrain(trimV + 250 * (v - speedNow) * dt, -60.0f, 60.0f);
  else trimV = 0;
  float e = w - gyroW;
  trimW = constrain(trimW + 90 * e * dt, -110.0f, 110.0f);
  float turn = 12 * e + trimW;
  setWheel(wl, powerFor(v - w * TRACK / 2) + trimV - turn);
  setWheel(wr, powerFor(v + w * TRACK / 2) + trimV + turn);
}

// ==================================================================== position
bool badL = false, badR = false;              // this wheel sensor is missing strips
uint32_t lastMove = 0;                        // last time the motors were on
int silentCounts = 0;

float wrapPi(float a) { return atan2f(sinf(a), cosf(a)); }

void positionLoop(float dt) {
  static uint32_t seenL = 0, seenR = 0;
  static float winL = 0, winR = 0, winTurn = 0;            // last second, fading
  static uint32_t lastCount = 0, mpuBad = 0;
  uint32_t t = millis();
  bool still = !wl.power && !wr.power && t - lastMove > 600;
  if (wl.power || wr.power) lastMove = t;

  float a[3], gz;
  if (mpuOk && mpuRead(a, gz)) {
    mpuBad = 0;
    if (still) gyroBias += 0.01f * (gz - gyroBias);        // standing still: what is left is error
    gyroW = still ? 0 : gyroSign * (gz - gyroBias);
    float dot = 0, n1 = 0, n2 = 0;
    for (int k = 0; k < 3; k++) {
      gNow[k] += 0.03f * (a[k] - gNow[k]);
      dot += gNow[k] * gRef[k]; n1 += gNow[k] * gNow[k]; n2 += gRef[k] * gRef[k];
    }
    tiltDeg = acosf(constrain(dot / sqrtf(n1 * n2 + 1e-9f), -1.0f, 1.0f)) / RAD;
  } else if (mpuOk && ++mpuBad > 10) { mpuOk = false; gyroW = 0; }
  float turned = gyroW * dt;
  theta = wrapPi(theta + turned);
  m.turned += turned;

  uint32_t nl = countL, nr = countR;
  float dl = (nl - seenL) * M_PER_COUNT * wl.dir, dr = (nr - seenR) * M_PER_COUNT * wr.dir;
  seenL = nl; seenR = nr;
  if (still) dl = dr = 0;                                  // flicker on the edge of a strip
  if (dl != 0 || dr != 0 || cmdV == 0) lastCount = t;

  // Both wheels and the gyro must tell the same story. If one wheel counts less than half of what
  // the other wheel and the gyro say, its sensor is missing strips: use the other wheel.
  float fade = 1 - dt;
  winL = winL * fade + dl; winR = winR * fade + dr; winTurn = winTurn * fade + turned;
  float wantL = winR - winTurn * TRACK, wantR = winL + winTurn * TRACK;
  if (fabs(winR) > 0.12) badL = fabs(wantL) > 0.10 && winL * (wantL > 0 ? 1 : -1) < 0.5f * fabs(wantL);
  if (fabs(winL) > 0.12) badR = fabs(wantR) > 0.10 && winR * (wantR > 0 ? 1 : -1) < 0.5f * fabs(wantR);
  float d = badL && !badR ? dr - turned * TRACK / 2 : badR && !badL ? dl + turned * TRACK / 2 : (dl + dr) / 2;

  x += d * cosf(theta);
  y += d * sinf(theta);
  // Wheel counts come in steps of 1.2 cm, so the speed is smoothed over about 0.2 s.
  speedNow += (d / dt - speedNow) * min(1.0f, dt / 0.2f);
  silentCounts = (cmdV != 0 && !still) ? t - max(lastCount, m.start) : 0;
}

// ==================================================================== messages
void addEnvelope(JsonDocument &doc) {
  char id[33];
  snprintf(id, sizeof(id), "%08lx%08lx%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random(),
           (unsigned long)esp_random(), (unsigned long)esp_random());
  doc["v"] = 1;
  doc["msg_id"] = id;
  doc["ts"] = clockOffset ? clockOffset + millis() / 1000.0 : 0;
  doc["source"] = "robot";
  if (haveDose) doc["dose_id"] = doseId; else doc["dose_id"] = nullptr;
}

bool publishJson(const char *topic, JsonDocument &doc, bool retain) {
  if (!mqtt.connected()) return false;
  static char buf[768];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  return mqtt.publish(topic, (const uint8_t *)buf, n, retain);
}

float r3(float v) { return roundf(v * 1000) / 1000; }

void sendEvent(const char *name) {
  JsonDocument doc;
  addEnvelope(doc);
  doc["event"] = name;
  if (!strcmp(name, "obstacle")) doc["distance_cm"] = (int)sonarCm;
  if (!strcmp(name, "confirmed")) doc["method"] = "cup";
  publishJson(T_EVENT, doc, false);
  Serial.printf("Event: %s\n", name);
}

void sendDone(const char *id, const char *cmd, const char *result) {
  JsonDocument doc;
  addEnvelope(doc);
  doc["event"] = "motion_done";
  doc["id"] = id;
  doc["cmd"] = cmd;
  doc["result"] = result;
  if (!strcmp(cmd, "forward")) doc["travelled_m"] = r3(hypotf(x - m.x, y - m.y));
  if (!strcmp(cmd, "turn")) doc["turned_deg"] = r3(m.turned / RAD);
  if (!strcmp(cmd, "goto")) doc["left_m"] = r3(hypotf(m.x - x, m.y - y));
  if (!strcmp(result, "obstacle")) doc["ahead_m"] = r3(sonarCm / 100);
  doc["odom"]["x"] = r3(x); doc["odom"]["y"] = r3(y); doc["odom"]["heading_deg"] = r3(theta / RAD);
  publishJson(T_EVENT, doc, false);
  Serial.printf("%s %s: %s | position %.2f %.2f %.0f deg\n", cmd, id, result, x, y, theta / RAD);
}

const char *faultNow() {                      // the first thing that is wrong, or ""
  if (!mpuOk) return "gyro";
  if (!sonarOk) return "sonar";
  if (badL) return "left_wheel_sensor";
  if (badR) return "right_wheel_sensor";
  return "";
}

void stateLoop() {
  static uint32_t lastState = 0, lastOdom = 0, lastSonar = 0;
  uint32_t t = millis();
  if (!mqtt.connected()) return;
  if (stateDirty || t - lastState >= 1000) {
    JsonDocument doc;
    addEnvelope(doc);
    doc["state"] = state;
    doc["battery"] = BATTERY_FIXED;
    doc["battery_measured"] = false;
    doc["moving"] = m.cmd != C_NONE;
    doc["code"] = CODE_VERSION;
    doc["cup"] = cupSeen;
    doc["tilt"] = r3(tiltDeg);
    doc["fault"] = faultNow();
    doc["wifi_dbm"] = WiFi.RSSI();
    if (bandNear()) doc["band_dbm"] = bandRaw; else doc["band_dbm"] = nullptr;
    doc["odom"]["x"] = r3(x); doc["odom"]["y"] = r3(y); doc["odom"]["heading_deg"] = r3(theta / RAD);
    if (publishJson(T_STATE, doc, true)) { stateDirty = false; lastState = t; }
  } else if (t - lastOdom >= 100) {
    lastOdom = t;
    JsonDocument doc;
    doc["x"] = r3(x); doc["y"] = r3(y); doc["heading_deg"] = r3(theta / RAD); doc["speed"] = r3(speedNow);
    publishJson(T_ODOM, doc, false);
  } else if (sonarOk && t - lastSonar >= 250) {
    lastSonar = t;
    JsonDocument doc;
    doc["angle_deg"] = 0; doc["cm"] = r3(sonarCm); doc["noise"] = noise;
    publishJson(T_SONAR, doc, false);
  }
}

// The patient's band. When it is not heard, nothing is sent.
void bandLoop() {
  if (!bandReading()) return;
  JsonDocument doc;
  doc["rssi"] = bandForLaptop(); doc["raw_dbm"] = bandRaw; doc["band"] = "patient";
  publishJson(T_BAND, doc, false);
}

// ============================================================== buzzer and LCD
int beepsLeft = 0;
uint32_t beepMs = 0, beepAt = 0;
bool beepOn = false;
void beep(int times, uint32_t ms) { beepsLeft = times; beepMs = ms; beepAt = millis(); }
void buzzerLoop() {
  if ((!beepsLeft && !beepOn) || (int32_t)(millis() - beepAt) < 0) return;
  beepOn = !beepOn;
  ledcWriteTone(BUZZER, beepOn ? 2000 : 0);
  if (beepOn) beepsLeft--;
  beepAt = millis() + (beepOn ? beepMs : 150);
}

// Writes one letter per round, so the slow LCD never holds up the driving.
void lcdLoop() {
  static char shown[32];
  static int at = 0, cursor = -1;
  if (!lcd) return;
  for (int i = 0; i < 32; i++) {
    int k = (at + i) % 32;
    const String &s = lcdText[k / 16];
    char want = k % 16 < (int)s.length() ? s[k % 16] : ' ';
    if (shown[k] == want) continue;
    if (cursor != k) lcd->setCursor(k % 16, k / 16);
    lcd->print(want);
    shown[k] = want;
    cursor = k % 16 == 15 ? -1 : k + 1;
    at = k;
    return;
  }
}

void screenLoop() {
  static uint32_t last = 0;
  if (millis() - last < 300) return;
  last = millis();
  char b[40];
  if (patientText.length()) lcdText[0] = patientText;
  else if (!strcmp(state, "EMERGENCY_STOP")) lcdText[0] = "STOPPED";
  else if (*faultNow()) { snprintf(b, sizeof(b), "Check %s", faultNow()); lcdText[0] = b; }
  else lcdText[0] = !strcmp(state, "WAITING_CONFIRM") ? "Take your pill" : state;
  if (WiFi.status() != WL_CONNECTED) lcdText[1] = "no Wi-Fi";
  else if (!mqtt.connected()) lcdText[1] = "no laptop (MQTT)";
  else {
    snprintf(b, sizeof(b), "%dcm x%.1f y%.1f", (int)sonarCm, x, y);
    lcdText[1] = b;
  }
}

// ====================================================================== motions
void finish(const char *result) {
  motorsOff();
  Cmd c = m.cmd;
  m.cmd = C_NONE;
  m.settle = 0;
  if (c != C_NONE) sendDone(m.id, CMD_NAME[c], result);
  stateDirty = true;
}

float son[4], act[2];
int rlStep = 0;
uint32_t rlNext = 0;
float rlV = 0, rlDriveV = 0, rlDriveW = 0;

void gotoStart() {
  for (float &s : son) s = sonarCm / 100;
  act[0] = act[1] = rlV = rlDriveV = rlDriveW = 0;
  rlStep = 0;
  rlNext = millis();
}

// The learned driver: every 0.096 s it gets 12 numbers and answers with a speed and a turn.
void gotoLoop() {
  if ((int32_t)(millis() - rlNext) < 0) return;
  rlNext += (uint32_t)(RL_STEP_S * 1000);
  float dx = m.x - x, dy = m.y - y, left = hypotf(dx, dy), e = atan2f(dy, dx) - theta;
  if (left < RL_ARRIVED) { finish("done"); return; }
  if (rlStep >= RL_MAX_STEPS) { finish("timeout"); return; }
  if (rlStep) {                               // the same smoothing as in the training
    son[3] = son[2]; son[2] = son[1]; son[1] = son[0]; son[0] = min(4.0f, sonarCm / 100);
    rlV = speedNow;
  }
  float o[12] = {left / 2, sinf(e), cosf(e), son[0] / 2, son[1] / 2, son[2] / 2, son[3] / 2,
                 act[0], act[1], rlV / RL_VMAX, gyroW / RL_WMAX, rlStep / (float)RL_MAX_STEPS};
  policy(o, act);
  rlDriveV = (act[0] + 1) / 2 * RL_VMAX;
  rlDriveW = act[1] * RL_WMAX;
  rlStep++;
}

void motionLoop(float dt) {
  if (cutByTimer) { cutByTimer = false; finish("program_hung"); return; }
  if (m.cmd == C_NONE) return;
  uint32_t t = millis(), run = t - m.start;

  if (m.settle) {                             // forward and turn: report after the car has stopped
    if (t - m.settle > 350) finish("done");
    return;
  }
  bool ahead = m.cmd == C_GOTO || (m.cmd == C_FORWARD && m.target > 0) || (m.cmd == C_VELOCITY && m.v > 0);
  if (!mpuOk)                         { finish("sensor_fault"); return; }
  if (ahead && !sonarOk)              { finish("sensor_fault"); return; }
  if (tiltDeg > TILT_DEG)             { finish("tilted"); beep(2, 300); return; }
  if (silentCounts > 1500)            { finish("stuck"); beep(2, 300); return; }
  if (run > m.ms)                     { finish(m.cmd == C_VELOCITY ? "done" : "timeout"); return; }
  if (!mqtt.connected() && m.id[0] != '#') { finish("connection_lost"); return; }
  if (blocked && ahead && m.cmd != C_GOTO) { finish("obstacle"); return; }

  switch (m.cmd) {
    case C_FORWARD: {
      float gone = (x - m.x) * cosf(m.heading) + (y - m.y) * sinf(m.heading);
      float left = m.target > 0 ? m.target - gone : m.target < 0 ? gone - m.target : 0;
      if (left <= fabs(speedNow) * 0.06f + M_PER_COUNT / 2) { motorsOff(); m.settle = t; return; }
      float v = left < 0.10 ? min(m.speed, 0.12f) : m.speed;
      drive(m.target > 0 ? v : -v, constrain(3 * wrapPi(m.heading - theta), -0.8f, 0.8f), dt);
      break;
    }
    case C_TURN: {
      float left = m.target - m.turned;
      if (fabs(left) <= fabs(gyroW) * 0.09f + 0.5f * RAD || (left > 0) != (m.target > 0)) { motorsOff(); m.settle = t; return; }
      float w = constrain(2.5f * fabs(left), 0.7f, 1.6f);
      drive(0, left > 0 ? w : -w, dt);
      break;
    }
    case C_VELOCITY: drive(m.v, m.w, dt); break;
    case C_GOTO:
      gotoLoop();
      if (m.cmd == C_GOTO) drive(blocked || sonarCm < STOP_CM ? 0 : rlDriveV, rlDriveW, dt);
      break;
    default: break;
  }
}

// Reports an obstacle once, and once more when the way is free again.
void obstacleLoop() {
  bool driving = m.cmd != C_NONE;
  if (blocked && !blockedSent && driving) { blockedSent = true; sendEvent("obstacle"); }
  else if (!blocked && blockedSent) { blockedSent = false; sendEvent("path_clear"); }
}

bool sameAsBefore(const char *id) {           // MQTT may deliver a message twice
  static char seen[8][24];
  static int k = 0;
  if (!*id) return false;
  for (auto &s : seen) if (!strncmp(s, id, 23)) return true;
  strncpy(seen[k], id, 23);
  k = (k + 1) % 8;
  return false;
}

void startMotion(JsonDocument &msg) {
  const char *cmd = msg["cmd"] | "";
  char id[24];
  snprintf(id, sizeof(id), "%s", msg["id"] | "");
  if (sameAsBefore(id)) return;

  if (!strcmp(cmd, "stop")) { finish("stopped"); return; }
  if (!strcmp(cmd, "reset_odom")) { if (m.cmd != C_NONE) finish("replaced"); x = y = theta = 0; sendDone(id, cmd, "done"); return; }
  if (!strcmp(cmd, "set_odom")) {             // the laptop saw the dock papers and knows the real position
    if (m.cmd != C_NONE) finish("replaced");
    x = msg["x"] | x; y = msg["y"] | y;
    theta = wrapPi((msg["heading_deg"] | (theta / RAD)) * RAD);
    sendDone(id, cmd, "done");
    return;
  }
  if (!strcmp(cmd, "camera_tilt")) {
    float up = constrain(msg["angle_deg"] | 0.0f, -30.0f, 45.0f);
    ledcWrite(SERVO_CAM, (uint32_t)((CAM_LEVEL_US + up * CAM_US_PER_DEG) * 16383 / 20000));
    delay(m.cmd == C_NONE ? 600 : 0);         // give the servo time, the laptop takes a picture next
    sendDone(id, cmd, "done");
    return;
  }
  if (!strcmp(cmd, "scanner")) { sendDone(id, cmd, "unsupported"); return; }   // the sonar is fixed
  if (!strcmp(cmd, "call_patient")) { beep(4, 300); sendDone(id, cmd, "done"); return; }
  if (!strcmp(cmd, "report")) {               // the laptop decides when the car has arrived or docked
    const char *e = msg["event"] | "";
    if (!strcmp(e, "arrived"))     { state = "WAITING_CONFIRM"; sendEvent(e); }
    else if (!strcmp(e, "docked")) { state = "IDLE"; patientText = ""; sendEvent(e); haveDose = false; }
    stateDirty = true;
    sendDone(id, cmd, *e ? "done" : "bad_command");
    return;
  }

  Motion n = {};
  snprintf(n.id, sizeof(n.id), "%s", id);
  n.heading = theta;
  n.start = millis();
  if (!strcmp(cmd, "forward")) {
    n.cmd = C_FORWARD;
    n.target = constrain(msg["distance_m"] | 0.3f, -5.0f, 5.0f);
    n.speed = constrain(fabsf(msg["speed"] | 0.20f), 0.10f, MAX_SPEED);
    n.x = x; n.y = y;
    n.ms = 3000 + fabs(n.target) / n.speed * 2000;
  } else if (!strcmp(cmd, "turn")) {
    n.cmd = C_TURN;
    n.target = constrain(msg["angle_deg"] | 90.0f, -720.0f, 720.0f) * RAD;
    n.ms = 3000 + fabs(n.target) * 2000;
  } else if (!strcmp(cmd, "velocity")) {
    n.cmd = C_VELOCITY;
    n.v = msg["v"] | 0.0f; n.w = msg["w"] | 0.0f;
    n.ms = constrain(msg["duration_s"] | 1.0f, 0.0f, 10.0f) * 1000;
  } else if (!strcmp(cmd, "goto")) {
    n.cmd = C_GOTO;
    n.x = msg["x"] | x; n.y = msg["y"] | y;
    n.ms = RL_MAX_STEPS * RL_STEP_S * 1000 + 2000;
  } else { sendDone(id, cmd, "bad_command"); return; }

  if (m.cmd != C_NONE) finish("replaced");
  const char *refuse = nullptr;
  if (!strcmp(state, "EMERGENCY_STOP")) refuse = "emergency_stop";
  else if (n.cmd == C_GOTO && hypotf(n.x - x, n.y - y) > RL_MAX_START) refuse = "too_far";   // never trained for it
  if (refuse) { sendDone(id, cmd, refuse); return; }
  m = n;
  silentCounts = 0;
  if (m.cmd == C_GOTO) gotoStart();
  stateDirty = true;
}

void onCommand(JsonDocument &msg) {
  if (msg["msg_id"].is<const char *>() && sameAsBefore(msg["msg_id"])) return;
  double ts = msg["ts"] | 0.0;
  if (ts > 0) clockOffset = ts - millis() / 1000.0;
  const char *a = msg["action"] | (msg["command"] | "");
  bool stopped = !strcmp(state, "EMERGENCY_STOP");
  if (!strcmp(a, "deliver")) {
    if (strcmp(state, "IDLE")) return;
    haveDose = msg["dose_id"].is<int64_t>();
    doseId = msg["dose_id"] | (int64_t)0;
    state = "DELIVERING";
  } else if (!strcmp(a, "return")) {
    if (stopped) return;
    state = "RETURNING"; patientText = "";
  } else if (!strcmp(a, "alert")) {
    bool on = msg["on"] | true;
    patientText = on ? String(msg["text"] | "Medicine time") : String("");
    if (on) beep(5, 400); else beepsLeft = 0;
  } else if (!strcmp(a, "stop")) {
    finish("stopped");
    state = "EMERGENCY_STOP"; patientText = "";
  } else if (!strcmp(a, "release")) {
    if (stopped) { state = "IDLE"; haveDose = false; }
  } else return;
  Serial.printf("Command: %s -> %s\n", a, state);
  stateDirty = true;
}

void onMessage(char *topic, uint8_t *payload, unsigned int length) {
  JsonDocument msg;
  if (deserializeJson(msg, (const char *)payload, length)) { Serial.println("Ignoring a message that is not JSON"); return; }
  if (!strcmp(topic, T_MOTION)) startMotion(msg); else onCommand(msg);
}

// The patient takes the cup out: the dose counts as taken when it stays away for 2 s.
void cupLoop() {
  static uint32_t since = 0;
  bool now = CUP_SENSOR && digitalRead(IR_CUP) == LOW;
  if (now == cupSeen) { since = millis(); return; }
  if (millis() - since < 2000) return;
  cupSeen = now;
  stateDirty = true;
  if (!cupSeen && !strcmp(state, "WAITING_CONFIRM")) sendEvent("confirmed");
}

// ===================================================================== network
void networkLoop() {
  static uint32_t lastTry = 0;
  static bool was = false;
  if (mqtt.connected()) { mqtt.loop(); return; }
  if (was) { was = false; Serial.println("Connection to the laptop lost"); }
  // Connecting can take seconds, so never while driving.
  if (m.cmd != C_NONE || WiFi.status() != WL_CONNECTED || (lastTry && millis() - lastTry < 3000)) return;
  lastTry = millis();
  JsonDocument will;
  addEnvelope(will);
  will["state"] = "OFFLINE";
  char buf[256];
  serializeJson(will, buf, sizeof(buf));
  Serial.printf("Wi-Fi OK (%s), connecting to MQTT %s ... ", WiFi.localIP().toString().c_str(), MQTT_HOST);
  if (mqtt.connect("mediagent-car", nullptr, nullptr, T_STATE, 1, true, buf)) {
    mqtt.subscribe(T_COMMAND, 1);
    mqtt.subscribe(T_MOTION, 1);
    was = true;
    stateDirty = true;
    Serial.println("connected");
  } else Serial.printf("failed (%d)\n", mqtt.state());
}

// Bench test without a laptop broker: type a letter in the Serial Monitor.
void serialLoop() {
  if (!Serial.available()) return;
  static int n = 0;
  int c = Serial.read();
  JsonDocument d;
  if (c == 'f')      { d["cmd"] = "forward"; d["distance_m"] = 0.5; }
  else if (c == 'l') { d["cmd"] = "turn"; d["angle_deg"] = 90; }
  else if (c == 'r') { d["cmd"] = "turn"; d["angle_deg"] = -90; }
  else if (c == 's') { d["cmd"] = "stop"; }
  else if (c == 'i') {
    Serial.printf("%s | sonar %.0f cm | wheels L%lu R%lu | tilt %.1f | position %.2f %.2f %.0f deg | cup %d | fault '%s'\n",
                  state, sonarCm, (unsigned long)countL, (unsigned long)countR, tiltDeg, x, y, theta / RAD, cupSeen, faultNow());
    if (bandNear()) Serial.printf("band %d dBm\n", bandRaw); else Serial.println("band not heard");
    return;
  } else return;
  char id[16]; snprintf(id, sizeof(id), "#%d", ++n);       // '#' = may run without a connection
  d["id"] = id;
  startMotion(d);
}

// ======================================================================= start
void setup() {
  for (int p : {IN1, IN2, IN3, IN4}) { pinMode(p, OUTPUT); digitalWrite(p, LOW); }     // motors off first
  Serial.begin(115200);
  pinMode(TRIG, OUTPUT); pinMode(ECHO, INPUT);
  pinMode(IR_LEFT, INPUT); pinMode(IR_RIGHT, INPUT); pinMode(IR_CUP, INPUT_PULLUP);
  ledcAttach(ENA, 1000, 8); ledcAttach(ENB, 1000, 8);
  ledcAttach(BUZZER, 2000, 8); ledcWriteTone(BUZZER, 0);
  ledcAttach(SERVO_CAM, 50, 14);
  ledcWrite(SERVO_CAM, CAM_LEVEL_US * 16383 / 20000);
  Serial.printf("\nMediAgent car %s\n", CODE_VERSION);

  Wire.begin(21, 22);
  for (uint8_t a : {0x27, 0x3F}) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) { lcd = new LiquidCrystal_I2C(a, 16, 2); lcd->init(); lcd->backlight(); break; }
  }
  if (lcd) { lcd->setCursor(0, 0); lcd->print("Keep me still"); delay(1500); lcd->clear(); } else delay(1500);
  mpuOk = mpuStart();
  if (!mpuOk) Serial.println("MPU6050 not found or not flat: check SDA 21, SCL 22, 3V3, then restart");

  attachInterrupt(digitalPinToInterrupt(IR_LEFT), onLeft, CHANGE);
  attachInterrupt(digitalPinToInterrupt(IR_RIGHT), onRight, CHANGE);
  attachInterrupt(digitalPinToInterrupt(ECHO), onEcho, CHANGE);

  esp_timer_create_args_t args = {};
  args.callback = watchdog;
  args.name = "motors";
  esp_timer_handle_t timer;
  loopAlive = millis();
  esp_timer_create(&args, &timer);
  esp_timer_start_periodic(timer, 50000);

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);                       // commands arrive faster
  if (!bandStart()) Serial.println("Band receiver did not start");
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(1024);
  mqtt.setKeepAlive(5);
  mqtt.setSocketTimeout(2);
  beep(1, 100);
}

void loop() {
  static uint32_t last = micros();
  networkLoop();
  serialLoop();
  sonarLoop();
  uint32_t t = micros();
  if (t - last < LOOP_US) return;
  float dt = min((t - last) / 1e6f, 0.1f);
  last = t;
  loopAlive = millis();
  positionLoop(dt);
  obstacleLoop();
  motionLoop(dt);
  cupLoop();
  stateLoop();
  bandLoop();
  buzzerLoop();
  screenLoop();
  lcdLoop();
}
