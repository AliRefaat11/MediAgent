// The patient's band: measures how strong its radio messages arrive (band/band.ino).
#pragma once
#include <WiFi.h>
#include <esp_now.h>
#include "config.h"

struct __attribute__((packed)) BandMessage {  // the same as in band.ino
  char mark[4];                               // "MAB1"
  uint8_t id;
  uint8_t channel;
  uint16_t number;
};

const int BAND_KEEP = 16;
portMUX_TYPE bandMux = portMUX_INITIALIZER_UNLOCKED;
int8_t bandHeard[BAND_KEEP];                  // strengths since the last report, dBm
int bandCount = 0;
int bandRaw = 0;                              // middle value of the last report
uint32_t bandAt = 0;                          // when it was made, 0 = never heard

// Runs inside the Wi-Fi task: only note the number and leave.
void onBand(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  if (len != sizeof(BandMessage)) return;
  BandMessage b;
  memcpy(&b, data, sizeof(b));
  if (memcmp(b.mark, "MAB1", 4) || b.id != BAND_ID) return;
  // A message from the channel next door is heard too, but much too weak: it would mislead.
  if (b.channel != info->rx_ctrl->channel) return;
  portENTER_CRITICAL(&bandMux);
  if (bandCount < BAND_KEEP) bandHeard[bandCount++] = info->rx_ctrl->rssi;
  portEXIT_CRITICAL(&bandMux);
}

bool bandStart() {                            // after WiFi.mode()
  return esp_now_init() == ESP_OK && esp_now_register_recv_cb(onBand) == ESP_OK;
}

// Every 0.5 s: true when there is a new strength in bandRaw.
bool bandReading() {
  static uint32_t last = 0;
  if (millis() - last < 500) return false;
  last = millis();
  int8_t v[BAND_KEEP];
  portENTER_CRITICAL(&bandMux);
  int n = bandCount;
  memcpy(v, bandHeard, sizeof(v));
  bandCount = 0;
  portEXIT_CRITICAL(&bandMux);
  if (n < 2) return false;                    // one single message is not enough
  std::sort(v, v + n);
  bandRaw = v[n / 2];
  bandAt = millis();
  return true;
}

bool bandNear() { return bandAt && millis() - bandAt < 3000; }

// The laptop's search (stage2/band.py) was made for a band that gives -59 at 1 m. The real band
// is stronger, so the number is moved to that scale. BAND_AT_1M comes from the calibration.
int bandForLaptop() { return bandRaw - BAND_AT_1M - 59; }
