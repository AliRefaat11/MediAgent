// Counts pills that pass the two IR beams in the chute.
// One pill can break beam A, then beam B, and flicker while it tumbles, so
// breaks closer than GAP_US to the last one belong to the same pill.
#pragma once
#include <Arduino.h>

class BeamCounter {
 public:
  static const uint32_t GAP_US = 50000;   // clear time before a new pill can count
  static const uint32_t MIN_US = 500;     // shorter breaks are electrical noise

  // Call on every beam change and regularly from loop(). broken = A or B blocked.
  inline __attribute__((always_inline)) void update(bool broken, uint32_t now) {
    if (broken && !inBreak) {
      inBreak = true;
      real = false;
      start = now;
      isNew = !everClear || now - lastClear >= GAP_US;
    }
    if (inBreak && !real && now - start >= MIN_US) {
      real = true;
      if (isNew) pills = pills + 1;
    }
    if (!broken && inBreak) {
      inBreak = false;
      if (real) { lastClear = now; everClear = true; }   // noise does not hide the next pill
    }
  }

  volatile int pills = 0;

 private:
  volatile bool inBreak = false, real = false, isNew = false, everClear = false;
  volatile uint32_t start = 0, lastClear = 0;
};
