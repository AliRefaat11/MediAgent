// MediAgent car - the only file you need to edit.
#pragma once

// ---------- network ----------
// Put the real values in a file named secrets.h next to this one (copy these three lines
// into it). Git ignores secrets.h, so the password never reaches GitHub.
#if __has_include("secrets.h")
#include "secrets.h"
#else
const char *WIFI_NAME     = "YOUR_WIFI";        // 2.4 GHz network, same one as the laptop
const char *WIFI_PASSWORD = "YOUR_PASSWORD";
const char *MQTT_HOST     = "192.168.1.10";     // the laptop's IP address (ipconfig)
#endif
const int   MQTT_PORT     = 1883;

// ---------- car sizes (measured 29 Dec) ----------
const float WHEEL_D = 0.063;                    // m, wheel diameter
const float TRACK   = 0.130;                    // m, between the middles of the two tyres
const int   COUNTS_PER_TURN = 16;               // 8 white strips = 16 changes

// ---------- motors: speed (m/s) that each power gives (speed test 29 Dec, wheel counts) ----------
const int   MAP_N = 5;
const float MAP_SPEED[MAP_N] = {0.05, 0.195, 0.297, 0.415, 0.55};
const float MAP_POWER[MAP_N] = {80,   105,   140,   200,   255};
const float MAX_SPEED = 0.30;                   // m/s, faster commands are cut to this
const float MAX_TURN  = 2.0;                    // rad/s

// ---------- safety ----------
const float STOP_CM  = 20;                      // never drives forward closer than this
const float TILT_DEG = 8;                       // tipped more than this while driving = stop

// ---------- camera servo ----------
const int   CAM_LEVEL_US = 1450;                // pulse where the camera looks straight ahead
const float CAM_US_PER_DEG = 10.5;              // use -10.5 if "up" moves it down

// ---------- cup ----------
const bool CUP_SENSOR = true;                   // cup infrared on G16: LOW = cup is there

// ---------- patient band ----------
const int BAND_ID = 1;                          // the same number as in band.ino
const int BAND_AT_1M = -45;                     // GUESS: replace with the calibration result (band_receiver_test)

// ---------- battery ----------
// No wire measures the battery yet. The backend refuses to start a delivery below 30 %, so
// the car reports this fixed number together with "battery_measured": false.
const int BATTERY_FIXED = 100;
