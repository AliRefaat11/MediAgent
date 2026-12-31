// =====================================================================
//  MediAgent PATIENT BAND
//
//  The patient wears this board. It sends a tiny radio message 10 times a second.
//  The car measures how strong the message arrives: stronger = nearer.
//  It is only a helper for the search. The camera and the face check still decide
//  who the patient is.
//
//  It never joins the Wi-Fi and needs no password. It only looks up which radio channel
//  your Wi-Fi uses, because the car listens on that channel.
//
//  Boards:  NodeMCU 1.0 (ESP-12E Module)  = ESP8266
//           ESP32 Dev Module, ESP32-C3 ... = also work, same file
//  No extra libraries.
//
//  Blue light:  one short blink a second = working
//               fast blinking            = your Wi-Fi was not found (it still sends, but less often)
//
//  Student prototype and assistive aid, not a certified medical device.
// =====================================================================

// ---------- edit this ----------
const char *WIFI_NAME = "YOUR_WIFI";         // the same 2.4 GHz network as the car
const uint8_t BAND_ID = 1;                    // the same number as BAND_ID in the car's config.h

// ---------- board differences ----------
#ifdef ESP8266
  #include <ESP8266WiFi.h>
  #include <espnow.h>
  const int LED = 2, LED_ON = LOW;            // blue light on the NodeMCU
#else
  #include <WiFi.h>
  #include <esp_now.h>
  #include <esp_wifi.h>
  #ifdef CONFIG_IDF_TARGET_ESP32
    const int LED = 2, LED_ON = HIGH;
  #else
    const int LED = 8, LED_ON = LOW;          // most small ESP32-C3 boards
  #endif
#endif

const uint32_t SEND_MS = 100;                 // time between two messages
const uint32_t LOOK_AGAIN_MS = 60000;         // the router may change its channel
const uint32_t LOOK_AGAIN_LOST_MS = 10000;    // Wi-Fi not found: look more often

// The same in car/band.h and band_receiver_test.ino.
struct __attribute__((packed)) BandMessage {
  char mark[4];                               // "MAB1"
  uint8_t id;
  uint8_t channel;                            // channel it was sent on
  uint16_t number;                            // counts up, shows lost messages
};

uint8_t EVERYONE[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
uint8_t channels[13];                         // channels to send on
int channelCount = 0;
bool found = false;                           // the Wi-Fi was seen in the last search
uint32_t lastLook = 0;
uint16_t number = 0;

void setChannel(uint8_t c) {
#ifdef ESP8266
  wifi_set_channel(c);
#else
  esp_wifi_set_channel(c, WIFI_SECOND_CHAN_NONE);
#endif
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

// A house with several access points can use one name on several channels: send on all of them.
void findChannels() {
  uint8_t seen[13];
  int n = WiFi.scanNetworks(), k = 0;
  for (int i = 0; i < n; i++) {
    if (!sameName(WiFi.SSID(i).c_str(), WIFI_NAME)) continue;
    uint8_t c = WiFi.channel(i);
    bool known = c < 1 || c > 13;
    for (int j = 0; j < k; j++) known = known || seen[j] == c;
    if (!known) seen[k++] = c;
  }
  WiFi.scanDelete();
  found = k > 0;
  if (found) {
    channelCount = k;
    for (int i = 0; i < k; i++) channels[i] = seen[i];
  } else if (!channelCount) {                 // never seen: try every channel in turn
    channelCount = 13;
    for (int i = 0; i < 13; i++) channels[i] = i + 1;
  }                                           // seen before: keep the last known channels
  Serial.printf("Wi-Fi '%s' %s, sending on channel", WIFI_NAME, found ? "found" : "NOT found");
  for (int i = 0; i < channelCount; i++) Serial.printf(" %d", channels[i]);
  Serial.println();
  lastLook = millis();
}

void sendMessage() {
  static int at = 0;
  at = (at + 1) % channelCount;
  BandMessage msg = {{'M', 'A', 'B', '1'}, BAND_ID, channels[at], number++};
  setChannel(channels[at]);
  esp_now_send(EVERYONE, (uint8_t *)&msg, sizeof(msg));
}

void setup() {
  Serial.begin(115200);
  pinMode(LED, OUTPUT);
  digitalWrite(LED, !LED_ON);
  Serial.printf("\nMediAgent band %d\n", BAND_ID);
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();                          // forget a network from an older program
#ifdef ESP8266
  bool ok = esp_now_init() == 0;
  esp_now_set_self_role(ESP_NOW_ROLE_CONTROLLER);
  ok = ok && esp_now_add_peer(EVERYONE, ESP_NOW_ROLE_SLAVE, 0, NULL, 0) == 0;
#else
  bool ok = esp_now_init() == ESP_OK;
  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, EVERYONE, 6);        // channel 0 = the channel the radio is on now
  peer.ifidx = WIFI_IF_STA;
  ok = ok && esp_now_add_peer(&peer) == ESP_OK;
#endif
  if (!ok) { Serial.println("Radio did not start, restarting"); delay(2000); ESP.restart(); }
  findChannels();
}

void loop() {
  static uint32_t lastSend = 0;
  uint32_t t = millis();
  if (t - lastLook >= (found ? LOOK_AGAIN_MS : LOOK_AGAIN_LOST_MS)) findChannels();
  // With several channels it sends faster, so that each channel still gets about 10 a second.
  uint32_t gap = max((uint32_t)25, (uint32_t)(SEND_MS / channelCount));
  t = millis();
  if (t - lastSend >= gap) { lastSend = t; sendMessage(); }
  bool on = found ? t % 1000 < 60 : t % 200 < 100;
  digitalWrite(LED, on ? LED_ON : !LED_ON);
  delay(1);
}
