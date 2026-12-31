#pragma once
#include "Arduino.h"
extern char lcdMem[2][17];
struct LiquidCrystal_I2C{int c=0,r=0;LiquidCrystal_I2C(int,int,int){}void init(){clear();}void backlight(){}void clear(){memset(lcdMem[0],' ',16);memset(lcdMem[1],' ',16);}void setCursor(int a,int b){c=a;r=b;}void print(char k){if(c<16)lcdMem[r][c++]=k;delayMicroseconds(700);}void print(const char*s){while(*s)print(*s++);}};
