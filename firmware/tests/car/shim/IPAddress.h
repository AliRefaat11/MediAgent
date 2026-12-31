#pragma once
#include "Arduino.h"
class IPAddress{public:uint8_t b[4]={0};IPAddress(){}IPAddress(uint8_t a,uint8_t c,uint8_t d,uint8_t e){b[0]=a;b[1]=c;b[2]=d;b[3]=e;} String toString()const{return "127.0.0.1";}};
