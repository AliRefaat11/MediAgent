// MediAgent dispenser - the only file you need to edit.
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

// ---------- wheels (get these numbers from the dispenser_test sketch) ----------
// Servo pulse in microseconds, for LEFT (tube 1, G25) and RIGHT (tube 2, G26).
const int NOTCH_UP_US[2]   = {2500, 500};        // notch under the tube, a pill falls in
const int NOTCH_DOWN_US[2] = {500, 2500};      // notch over the funnel, the pill falls out

// ---------- tubes (used only with USE_BEAMS = true) ----------
const int TUBE_FULL[2] = {15, 15};              // pills in a full tube (set after you fill one)

// ---------- pill counting ----------
// false = the dispenser counts nothing. It turns the wheel once and reports
//         "loaded". The pill numbers are kept by hand on the web page.
//         It cannot notice a jam, an empty tube or two pills.
// true  = two IR beams count the pill (G14, G32, G16 must be wired).
const bool USE_BEAMS = false;

// ---------- car ----------
// true  = never drop a pill unless the hall sensor sees the car's magnet.
// false = only for bench tests without the car. The pill falls on the table!
const bool REQUIRE_CAR = true;
