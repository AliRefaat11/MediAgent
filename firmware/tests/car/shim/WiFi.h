#pragma once
#include "Client.h"
#define WIFI_STA 1
#define WL_CONNECTED 3
struct WiFiT{void mode(int){} void begin(const char*,const char*){} int status(); void setSleep(bool){} int RSSI(){return -50;} IPAddress localIP(){return {};} };
extern WiFiT WiFi;
class WiFiClient: public Client{int fd=-1;public:int connect(IPAddress,uint16_t)override{return 0;}int connect(const char*,uint16_t)override;void stop()override;uint8_t connected()override;operator bool()override{return fd>=0;}int available()override;int read()override;int read(uint8_t*,size_t)override;int peek()override{return -1;}size_t write(uint8_t c)override{return write(&c,1);}size_t write(const uint8_t*,size_t)override;};
