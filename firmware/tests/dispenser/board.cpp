// Fake ESP32 + fake wheels, tubes, beams, car. Control lines arrive on stdin.
#include "WiFi.h"
#include "Preferences.h"
#include <chrono>
#include <thread>
#include <vector>
#include <fstream>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <netdb.h>
#include <sys/ioctl.h>
#include <poll.h>
SerialT Serial; WiFiT WiFi;
static auto T0=std::chrono::steady_clock::now();
static uint64_t us(){return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now()-T0).count();}
static int out[64]; static void(*isr[64])();
// world
static bool car=true,button=false,wifi=true,deadbeam=false,sun=false; static int jam=0,dbl=0,late=0; static int real[2]={15,15}; static bool notch[2]={true,true};
static int crashAt=0; static int dropped=0; static std::string keys;
static std::vector<std::pair<uint64_t,uint64_t>> falls; static bool lastBlock=false;
static double angle[2]={0,0};
static bool blockedNow(uint64_t t){for(auto&f:falls)if(t>=f.first&&t<f.second)return true;return false;}
static void drop(int n,uint64_t delayUs){for(int i=0;i<n;i++){uint64_t a=us()+delayUs+i*90000;falls.push_back({a,a+4000});falls.push_back({a+7000,a+10000});dropped++;} printf("[world] %d pill(s) fall\n",n);fflush(stdout);}
static void command(std::string l){char w[32];int v=0;sscanf(l.c_str(),"%31s %d",w,&v);std::string c=w;
 if(c=="car")car=v;else if(c=="button")button=v;else if(c=="wifi")wifi=v;else if(c=="jam")jam=v;else if(c=="double")dbl=v;else if(c=="deadbeam")deadbeam=v;else if(c=="sun")sun=v;else if(c=="stray")drop(v,1000);else if(c=="crash")crashAt=v;else if(c=="late")late=v;else if(c=="key")keys+=(char)v;}
static void world(){
 static std::string buf;char b[256];int n;while((n=read(0,b,256))>0){buf.append(b,n);size_t p;while((p=buf.find('\n'))!=std::string::npos){command(buf.substr(0,p));buf.erase(0,p+1);}}
 for(int s=0;s<2;s++){int pin=s?26:25;if(!out[pin])continue;double puls=out[pin]*20000.0/16383;angle[s]=(s?puls-500:2500-puls)/2000*180; /* RIGHT is upside down */
  if(angle[s]>170&&notch[s]){ if(crashAt){printf("[world] power cut\n");fflush(stdout);_exit(9);} notch[s]=false; if(jam>0){jam--;if(late)drop(1,late*1000);} else if(real[s]>0){real[s]--;drop(1+(dbl>0?(dbl--,1):0),80000);} }
  if(angle[s]<10)notch[s]=true;}
 bool k=blockedNow(us()); if(k!=lastBlock){lastBlock=k;if(isr[32])isr[32]();}
}
uint32_t millis(){return us()/1000;} uint32_t micros(){return us();}
void delay(uint32_t ms){uint64_t e=us()+ms*1000ull;do{world();std::this_thread::sleep_for(std::chrono::microseconds(150));}while(us()<e);}
void delayMicroseconds(uint32_t n){uint64_t e=us()+n;while(us()<e);world();}
void pinMode(int,int){} void digitalWrite(int p,int v){out[p]=v;}
int digitalRead(int p){ if(p==32||p==16){ if(sun)return LOW; if(!out[14])return HIGH; if(deadbeam&&p==16)return HIGH; return blockedNow(us())?HIGH:LOW;} if(p==17)return car?LOW:HIGH; if(p==13)return button?LOW:HIGH; return LOW;}
bool ledcAttach(int,int,int){return true;} void ledcWrite(int p,uint32_t v){out[p]=v;} void ledcWriteTone(int p,int v){out[p]=v;}
void attachInterrupt(int p,void(*f)(),int){isr[p]=f;}
uint32_t esp_random(){static FILE*f=fopen("/dev/urandom","rb");uint32_t v;if(fread(&v,4,1,f)!=1)abort();return v;}
int SerialT::available(){return keys.size();} int SerialT::read(){int c=keys[0];keys.erase(0,1);return c;}
int WiFiT::status(){return wifi?WL_CONNECTED:0;}
int WiFiClient::connect(const char*h,uint16_t p){addrinfo hi{},*r;hi.ai_family=AF_INET;hi.ai_socktype=SOCK_STREAM;const char*o=getenv("BROKER_PORT");if(getaddrinfo("127.0.0.1",o?o:std::to_string(p).c_str(),&hi,&r))return 0;fd=socket(AF_INET,SOCK_STREAM,0);if(::connect(fd,r->ai_addr,r->ai_addrlen)){close(fd);fd=-1;return 0;}return 1;}
void WiFiClient::stop(){if(fd>=0)close(fd);fd=-1;}
uint8_t WiFiClient::connected(){if(fd<0)return 0;if(!wifi){stop();return 0;}char c;int n=recv(fd,&c,1,MSG_PEEK|MSG_DONTWAIT);if(n==0){stop();return 0;}return 1;}
int WiFiClient::available(){if(fd<0)return 0;int n=0;ioctl(fd,FIONREAD,&n);return n;}
int WiFiClient::read(){uint8_t c;return recv(fd,&c,1,0)==1?c:-1;} int WiFiClient::read(uint8_t*b,size_t n){return recv(fd,b,n,0);}
size_t WiFiClient::write(const uint8_t*b,size_t n){if(fd<0)return 0;int k=send(fd,b,n,MSG_NOSIGNAL);return k<0?0:k;}
static const char*FP(){return getenv("FLASH_FILE");}
bool Preferences::begin(const char*){std::ifstream f(FP(),std::ios::binary);std::string k;size_t n;while(f>>k>>n){f.get();std::string v(n,0);f.read(&v[0],n);m[k]=v;}return true;}
void Preferences::save(){std::ofstream f(FP(),std::ios::binary);for(auto&p:m)if(p.second.size())f<<p.first<<' '<<p.second.size()<<' '<<p.second<<'\n';}
void setup();void loop();
int main(){fcntl(0,F_SETFL,O_NONBLOCK);setup();for(;;)loop();}
uint32_t pulseIn(int,int,uint32_t){return 580;}
