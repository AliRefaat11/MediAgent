// MediAgent DISPENSER TEST - no Wi-Fi needed
// Board: ESP32 Dev Module. Serial Monitor 115200, type a letter and press Enter:
//   v = live sensors on / off       b = LEDs and buzzer
//   l / r = LEFT or RIGHT servo     u = notch up      d = notch down
//   + / - = adjust                  s = show the numbers for config.h
//   p = drop one pill               t = ten drops, then count the cup
//
// LEFT servo G25, RIGHT servo G26 | ultrasonic TRIG G27, ECHO G32 (through 1k and 2k)
// magnet switch (door contact) G17 to GND | switch G13 | green LED G18, red LED G19 | buzzer G23
// The servos and the ultrasonic need the 12 V charger ON.
const int SERVO[2] = {25, 26};       // LEFT, RIGHT (seen from the front)
const char *NAME[2] = {"LEFT", "RIGHT"};
const int TRIG = 27, ECHO = 32, HALL = 17, SWITCH = 13;
const int GREEN = 18, RED = 19, BUZZER = 23;

int upUs[2] = {2500, 500}, downUs[2] = {500, 2500};   // RIGHT is upside down, so swapped
int nowUs[2] = {2500, 500};
int tube = 0;
bool atDown = false, live = false;

void pulse(int s, int us) { ledcWrite(SERVO[s], (uint32_t)us * 16383UL / 20000UL); nowUs[s] = us; }

void moveTo(int s, int us) {          // half a second for the full turn
  int step = max(1, abs(downUs[s] - upUs[s]) / 50);
  while (nowUs[s] != us) { pulse(s, nowUs[s] + constrain(us - nowUs[s], -step, step)); delay(10); }
  delay(200);
}

void dropOne() {
  moveTo(tube, downUs[tube]);
  delay(1000);
  moveTo(tube, upUs[tube]);
  delay(500);
}

float distanceCm() {                  // -1 = no echo
  digitalWrite(TRIG, LOW);  delayMicroseconds(2);
  digitalWrite(TRIG, HIGH); delayMicroseconds(10);
  digitalWrite(TRIG, LOW);
  uint32_t us = pulseIn(ECHO, HIGH, 12000);   // looks up to 2 m away
  return us ? us / 58.0 : -1;
}

void showSensors() {
  float cm = distanceCm();
  if (cm < 0) Serial.print("distance: no echo | ");
  else        Serial.printf("distance %.1f cm | ", cm);
  Serial.printf("car %s | switch %s\n", digitalRead(HALL) == LOW ? "PARKED" : "no", digitalRead(SWITCH) == LOW ? "ON" : "OFF");
}

void adjust(int by) {
  int &v = atDown ? downUs[tube] : upUs[tube];
  v = constrain(v + by, 400, 2600);
  pulse(tube, v);
  Serial.printf("%s servo, notch %s: %d us\n", NAME[tube], atDown ? "down" : "up", v);
}

void setup() {
  Serial.begin(115200);
  delay(300);
  pinMode(TRIG, OUTPUT); digitalWrite(TRIG, LOW);
  pinMode(ECHO, INPUT);
  pinMode(HALL, INPUT_PULLUP); pinMode(SWITCH, INPUT_PULLUP);
  pinMode(GREEN, OUTPUT); pinMode(RED, OUTPUT);
  for (int s = 0; s < 2; s++) ledcAttach(SERVO[s], 50, 14);
  ledcAttach(BUZZER, 2000, 8);
  ledcWriteTone(BUZZER, 0);
  for (int s = 0; s < 2; s++) { pulse(s, upUs[s]); delay(700); }
  Serial.println("\n===== DISPENSER TEST =====");
  Serial.println("v sensors | b LEDs+buzzer | l left | r right | u up | d down | +/- adjust | s numbers | p one pill | t ten pills");
}

void loop() {
  static uint32_t lastPrint = 0;
  if (live && millis() - lastPrint > 400) { lastPrint = millis(); showSensors(); }
  if (!Serial.available()) return;
  char c = Serial.read();
  switch (c) {
    case 'l': case 'r': tube = c == 'l' ? 0 : 1; atDown = false; Serial.printf("Now using the %s servo\n", NAME[tube]); break;
    case 'u': atDown = false; moveTo(tube, upUs[tube]);   Serial.println("Notch up"); break;
    case 'd': atDown = true;  moveTo(tube, downUs[tube]); Serial.println("Notch down"); break;
    case '+': adjust(20); break;
    case '-': adjust(-20); break;
    case 's':
      Serial.printf("const int NOTCH_UP_US[2]   = {%d, %d};\n", upUs[0], upUs[1]);
      Serial.printf("const int NOTCH_DOWN_US[2] = {%d, %d};\n", downUs[0], downUs[1]);
      break;
    case 'v': live = !live; break;
    case 'b':
      digitalWrite(GREEN, HIGH); Serial.println("Green on"); delay(1000); digitalWrite(GREEN, LOW);
      digitalWrite(RED, HIGH);   Serial.println("Red on");   delay(1000); digitalWrite(RED, LOW);
      Serial.println("Buzzer");
      ledcWriteTone(BUZZER, 2000); delay(300); ledcWriteTone(BUZZER, 0);
      break;
    case 'p': dropOne(); Serial.println("Done. Look: exactly 1 pill?"); break;
    case 't':
      for (int i = 1; i <= 10; i++) { dropOne(); Serial.printf("Drop %d done\n", i); }
      Serial.println("Count the pills in the cup: there must be 10");
      break;
    default: break;
  }
}
