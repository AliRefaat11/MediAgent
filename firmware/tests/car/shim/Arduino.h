#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <string>
#include <algorithm>
#include <functional>
using std::max; using std::min; inline uint32_t max(uint32_t a,uint32_t b){return a>b?a:b;} using std::abs; using std::fabs;
typedef uint8_t byte; typedef bool boolean;
#define IRAM_ATTR
#define PROGMEM
#define pgm_read_byte_near(p) (*(p))
#define HIGH 1
#define LOW 0
#define INPUT 0
#define OUTPUT 1
#define INPUT_PULLUP 2
#define CHANGE 3
#define PI 3.14159265358979f
#define constrain(x,a,b) ((x)<(a)?(a):((x)>(b)?(b):(x)))
#define digitalPinToInterrupt(p) (p)
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(x) ((void)(x))
#define portEXIT_CRITICAL(x) ((void)(x))
#define portENTER_CRITICAL_ISR(x) ((void)(x))
#define portEXIT_CRITICAL_ISR(x) ((void)(x))
uint32_t millis(); uint32_t micros(); void delay(uint32_t); void delayMicroseconds(uint32_t); inline void yield(){}
void pinMode(int,int); int digitalRead(int); void digitalWrite(int,int);
bool ledcAttach(int,int,int); void ledcWrite(int,uint32_t); void ledcWriteTone(int,int);
void attachInterrupt(int, void(*)(), int);
uint32_t esp_random();
class String { public: std::string s; String(){} String(const char*c):s(c?c:""){} String(const std::string&c):s(c){} String(int v):s(std::to_string(v)){}
 const char*c_str()const{return s.c_str();} size_t length()const{return s.size();} char operator[](int i)const{return s[i];} bool operator==(const char*c)const{return s==c;} bool operator==(const String&o)const{return s==o.s;}
 String& operator=(const char*c){s=c?c:"";return *this;} };
class Print { public: virtual size_t write(uint8_t)=0; virtual size_t write(const uint8_t*b,size_t n){size_t k=0;while(n--)k+=write(*b++);return k;} };
class Stream: public Print { public: virtual int available()=0; virtual int read()=0; virtual int peek()=0; virtual void flush(){} };
struct SerialT { void begin(int){} int available(); int read(); void println(const char*c=""){printf("%s\n",c);fflush(stdout);} void print(const char*c){printf("%s",c);} template<class...A> void printf(const char*f,A...a){::printf(f,a...);fflush(stdout);} };
extern SerialT Serial;
