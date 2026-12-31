// Runs the real band.ino on a fake radio with a fast clock. Built by build.sh.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cassert>
#include <algorithm>
#include <string>
#include <vector>
#include <map>
using std::max;
#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define WIFI_STA 1
#define ESP_NOW_ROLE_CONTROLLER 1
#define ESP_NOW_ROLE_SLAVE 2
static uint32_t now=0; uint32_t millis(){return now;} void delay(uint32_t n){now+=n;} void pinMode(int,int){} void digitalWrite(int,int){}
struct{void begin(int){} template<class...A>void printf(const char*f,A...a){::printf(f,a...);} void println(const char*s=""){puts(s);}}Serial; struct{void restart(){assert(0);}}ESP;
struct Net{std::string n;int c;}; static std::vector<Net> air; static int radio=0; static std::map<int,int> sent; static uint16_t lastN=0; static uint32_t lastSentAt=0,maxGap=0;
struct{void persistent(bool){}void mode(int){}void disconnect(){}int scanNetworks(){now+=2100;radio=13;return air.size();}std::string SSID(int i){return air[i].n;}int channel(int i){return air[i].c;}void scanDelete(){}}WiFi;
void wifi_set_channel(uint8_t c){radio=c;} int esp_now_init(){return 0;} int esp_now_set_self_role(uint8_t){return 0;} int esp_now_add_peer(uint8_t*,uint8_t,uint8_t,uint8_t*,uint8_t){return 0;}
int esp_now_send(uint8_t*,uint8_t*d,int n){assert(n==8&&!memcmp(d,"MAB1",4)&&d[4]==1);assert(d[5]==radio);sent[radio]++;lastN=d[6]|d[7]<<8;maxGap=max(maxGap,now-lastSentAt);lastSentAt=now;return 0;}
#include "../../band/band.ino"
static void run(uint32_t ms){sent.clear();uint32_t e=now+ms;while(now<e)loop();}
int main(){
 assert(sameName("Sam’s iPhone","sam's Iphone")&&!sameName("Sam’s iPhone","Sam’s iPhone 2")&&!sameName("Sam’s iPhone","Sam")&&!sameName("","x"));
 air={{"other",1},{"your_wifi",6}};setup();run(10000);assert(sent.size()==1&&sent[6]>=95&&sent[6]<=100);
 air={{WIFI_NAME,11},{WIFI_NAME,11}};run(65000);run(5000);assert(sent.size()==1&&sent[11]>=48);          // router moved: follows within a minute
 air={{WIFI_NAME,1},{WIFI_NAME,11}};run(65000);run(10000);assert(sent.size()==2&&sent[1]>=90&&sent[11]>=90);   // two access points
 air={};run(65000);run(5000);assert(sent.size()==2);                                                          // Wi-Fi gone: keeps the last channels
 channelCount=0;findChannels();run(5000);assert(sent.size()==13);                                             // never found: all channels
 air={{WIFI_NAME,3}};run(12500);run(5000);assert(sent.size()==1&&sent.count(3));puts("ALL PASSED");}
