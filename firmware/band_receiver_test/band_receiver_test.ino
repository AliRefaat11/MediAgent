// =====================================================================
//  Test for the patient band: shows how strong it arrives, and calibrates it.
//
//  Upload it to an ESP32 (best: the car's own board, because its antenna is what counts).
//  Car: battery switch OFF, USB only.
//  Board: ESP32 Dev Module.  Serial Monitor: 115200.
//
//  Type  c  = calibrate: keep the band 1 m away, it measures for 10 s
// =====================================================================
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>

// ---------- edit this ----------
const char *WIFI_NAME = "YOUR_WIFI";         // the same as in band.ino
const uint8_t BAND_ID = 1;

struct __attribute__((packed)) BandMessage { char mark[4]; uint8_t id; uint8_t channel; uint16_t number; };

portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
int heard = 0, sum = 0, lost = 0, lastNumber = -1;

void onBand(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  if (len != sizeof(BandMessage)) return;
  BandMessage b;
  memcpy(&b, data, sizeof(b));
  if (memcmp(b.mark, "MAB1", 4) || b.id != BAND_ID || b.channel != info->rx_ctrl->channel) return;
  portENTER_CRITICAL(&mux);
  heard++;
  sum += info->rx_ctrl->rssi;
  uint16_t gap = b.number - lastNumber - 1;
  if (lastNumber >= 0 && gap < 100) lost += gap;
  lastNumber = b.number;
  portEXIT_CRITICAL(&mux);
}

// Compares two Wi-Fi names. Capital or small letters and a curly or straight apostrophe
// do not matter, because an iPhone writes its name with a curly one.
bool sameName(const char *a, const char *b) {
  while (true) {
    char x = *a, y = *b;
    if (!strncmp(a, "\xE2\x80\x99", 3)) { x = '\''; a += 2; }
    if (!strncmp(b, "\xE2\x80\x99", 3)) { y = '\''; b += 2; }
    if (x >= 'A' && x <= 'Z') x += 32;
    if (y >= 'A' && y <= 'Z') y += 32;
    if (x != y) return false;
    if (!x) return true;
    a++; b++;
  }
}

int findChannel() {                           // the strongest access point with this name
  int n = WiFi.scanNetworks(), best = 0, power = -999;
  for (int i = 0; i < n; i++)
    if (sameName(WiFi.SSID(i).c_str(), WIFI_NAME) && WiFi.RSSI(i) > power) { power = WiFi.RSSI(i); best = WiFi.channel(i); }
  WiFi.scanDelete();
  return best;
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\nMediAgent band test");
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  int c;
  while (!(c = findChannel())) { Serial.printf("Wi-Fi '%s' not found. Check the name, and that it is 2.4 GHz.\n", WIFI_NAME); delay(3000); }
  esp_wifi_set_channel(c, WIFI_SECOND_CHAN_NONE);
  if (esp_now_init() != ESP_OK || esp_now_register_recv_cb(onBand) != ESP_OK) Serial.println("Radio did not start: press EN");
  Serial.printf("Listening on channel %d. Type c to calibrate at 1 m.\n", c);
}

void loop() {
  static uint32_t last = 0;
  static int calSeconds = 0, calHeard = 0;
  static long calSum = 0;
  if (Serial.available() && Serial.read() == 'c') {
    calSeconds = 10; calHeard = 0; calSum = 0;
    Serial.println("Calibrating: band 1 m away, stand still ...");
  }
  if (millis() - last < 1000) return;
  last = millis();
  portENTER_CRITICAL(&mux);
  int n = heard, s = sum, l = lost;
  heard = sum = lost = 0;
  portEXIT_CRITICAL(&mux);
  if (!n) Serial.println("band not heard");
  else {
    int dbm = s / n;
    char bar[41] = "";
    for (int i = 0; i < constrain((dbm + 95) * 40 / 70, 0, 40); i++) strcat(bar, "#");
    Serial.printf("%4d dBm  %-40s  heard %d, lost %d\n", dbm, bar, n, l);
  }
  if (calSeconds) {
    calHeard += n; calSum += s;
    if (!--calSeconds) {
      if (calHeard < 30) Serial.println("Too few messages. Is the band on, and 1 m away?");
      else Serial.printf("\n>>> In car/config.h write:  BAND_AT_1M = %ld\n\n", calSum / calHeard);
    }
  }
}
