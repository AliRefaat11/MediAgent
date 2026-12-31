#pragma once
#include "Arduino.h"
struct WireT{int addr=0,reg=0,pos=0;bool first=true;uint8_t buf[14];void begin(int,int){}void beginTransmission(int a){addr=a;first=true;}void write(int v){if(first){reg=v;first=false;}}int endTransmission(bool=true);int requestFrom(int,int);int read(){return buf[pos++];}};
extern WireT Wire;
