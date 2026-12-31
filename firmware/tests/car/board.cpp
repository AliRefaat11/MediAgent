// Fake ESP32 + fake car (motors, wheels with strips, gyro, sonar, room). Control lines arrive on stdin.
#include "WiFi.h"
#include "Wire.h"
#include "esp_now.h"
#include "LiquidCrystal_I2C.h"
#include <chrono>
#include <thread>
#include <mutex>
#include <vector>
#include <random>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <netdb.h>
#include <sys/ioctl.h>
SerialT Serial; WiFiT WiFi; WireT Wire; char lcdMem[2][17]={};
static auto T0=std::chrono::steady_clock::now();
static uint64_t us(){return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now()-T0).count();}
static int out[64]; static void(*isr[64])(); static std::string keys;
static std::mt19937 rng(1); static double gauss(double s){return s?std::normal_distribution<double>(0,s)(rng):0;}
// ---- the car's truth
struct Ob{double x,y,r;}; static std::vector<Ob> obs; static double box=50;                    // square room of +-box metres
static double X=0,Y=0,TH=0,v[2]={0,0},ph[2]={.3,.6},gain[2]={1,1},turnRate=0,tilt=0; static bool upside=false,wifi=true,cup=true,mpu=true,sonarWire=true,hold=false,crashed=false,sonarNoise=false;
static int miss[2]={0,0}; static bool strip[2]; static double late=0; static double onSince[2]={-1,-1};
static double echoAt=-1,echoEnd=-1; static bool echo=false;
static double ray(double a){double d=1e9,c=cos(a),s=sin(a),px=X+.10*cos(TH),py=Y+.10*sin(TH);
 if(c>1e-9)d=min(d,(box-px)/c);if(c<-1e-9)d=min(d,(-box-px)/c);if(s>1e-9)d=min(d,(box-py)/s);if(s<-1e-9)d=min(d,(-box-py)/s);
 for(auto&o:obs){double dx=o.x-px,dy=o.y-py,b=dx*c+dy*s,q=o.r*o.r-(dx*dx+dy*dy-b*b);if(q>0&&b>0)d=min(d,b-sqrt(q));}return max(d,.02);}
static double sonar(){double d=1e9;for(int i=-6;i<=6;i++)d=min(d,ray(TH+i*.022));return d+gauss(.004);}
esp_now_recv_cb_t bandCb=nullptr; static double band[3]={0,1,6};   // dBm (0 = off), id, channel the band sends on; the car's radio is on 6
static void bandAir(){static double next=0;static uint16_t n=0;double t=us()/1e6;if(t<next)return;next=t+.1;if(!band[0]||!bandCb||!wifi)return;
 uint8_t m[8]={'M','A','B','1',(uint8_t)band[1],(uint8_t)band[2],(uint8_t)n,(uint8_t)(n>>8)};n++;RxCtrl r{(int)lround(band[0]+gauss(3)),6};esp_now_recv_info_t i{nullptr,nullptr,&r};bandCb(&i,m,8);uint8_t junk[8]={};bandCb(&i,junk,8);bandCb(&i,m,3);}
static void command(std::string l){char w[32];double a=0,b=0,c=0;int n=sscanf(l.c_str(),"%31s %lf %lf %lf",w,&a,&b,&c);(void)n;std::string k=w;
 if(k=="ob")obs.push_back({a,b,c});else if(k=="clearob")obs.clear();else if(k=="box")box=a;else if(k=="gain"){gain[0]=a;gain[1]=b;}else if(k=="late")late=a;else if(k=="missL")miss[0]=a;else if(k=="missR")miss[1]=a;
 else if(k=="tilt")tilt=a;else if(k=="wifi")wifi=a;else if(k=="cup")cup=a;else if(k=="mpu")mpu=a;else if(k=="sonarwire")sonarWire=a;else if(k=="sonarnoise")sonarNoise=a;else if(k=="hold")hold=a;else if(k=="key")keys+=(char)a;
 else if(k=="band"){band[0]=a;band[1]=b;band[2]=c;}else if(k=="pose"){X=a;Y=b;TH=c;}else if(k=="hang"){std::this_thread::sleep_for(std::chrono::milliseconds((int)a));}}
static void world(){
 bandAir();
 static std::string buf;char b[512];int n;while((n=read(0,b,512))>0){buf.append(b,n);size_t p;while((p=buf.find('\n'))!=std::string::npos){command(buf.substr(0,p));buf.erase(0,p+1);}}
 static uint64_t last=0;static double report=0;uint64_t now=us();
 while(now-last>=500){last+=500;double dt=.0005,t=last/1e6;
  for(int i=0;i<2;i++){int en=i?14:25,f=i?32:26,r=i?33:27;double p=out[en]*(out[f]-out[r]);
   if(p==0)onSince[i]=-1;else if(onSince[i]<0)onSince[i]=t;
   if(p&&i&&t-onSince[i]<late)p=0;
   bool spin=(out[26]-out[27])*(out[32]-out[33])<0; double dead=spin?72:58,k=spin?.0025:.00245;       // steady speed for this power, about as in the real car's speed tests
   double goal=fabs(p)>(fabs(v[i])>.02?dead:dead+15)?(p>0?1:-1)*k*(fabs(p)-dead)*gain[i]:0;v[i]+=(goal-v[i])*dt/.10;if(hold)v[i]=0;}
  double fw=(v[0]+v[1])/2;turnRate=(v[1]-v[0])/.130;double nx=X+fw*cos(TH)*dt,ny=Y+fw*sin(TH)*dt;
  bool hit=fabs(nx)>box-.11||fabs(ny)>box-.11;for(auto&o:obs)if(hypot(o.x-nx,o.y-ny)<o.r+.10)hit=true;
  if(hit){if(!crashed){printf("[world] CRASH\n");fflush(stdout);}crashed=true;}else{X=nx;Y=ny;crashed=false;} TH+=turnRate*dt;
  for(int i=0;i<2;i++){ph[i]+=(hit?0:1)*v[i]*dt/(M_PI*.063/16);bool s=((int)floor(ph[i]))&1;if(s!=strip[i]){strip[i]=s;bool skip=(rng()%100)<(unsigned)miss[i];if(!skip&&isr[i?34:35])isr[i?34:35]();}}
  if(t-report>.05){report=t;printf("[pose] %.4f %.4f %.4f\n",X,Y,TH);fflush(stdout);}
 }
 static uint64_t nz=0;if(sonarNoise&&!echo&&now>nz&&isr[18]){echo=true;isr[18]();uint64_t e=us()+5+rng()%60;while(us()<e);echo=false;isr[18]();nz=us()+rng()%15000;}   // short false pulses on ECHO, as on Dec 30
 if(echoAt>0&&now>=echoAt){echoAt=-1;echo=true;if(isr[18])isr[18]();} if(echo&&now>=echoEnd){echo=false;if(isr[18])isr[18]();}
}
uint32_t millis(){return us()/1000;} uint32_t micros(){return us();}
void delay(uint32_t ms){uint64_t e=us()+ms*1000ull;do{world();std::this_thread::sleep_for(std::chrono::microseconds(100));}while(us()<e);}
void delayMicroseconds(uint32_t n){uint64_t e=us()+n;while(us()<e);}
void pinMode(int,int){} void digitalWrite(int p,int v){if(p==4&&out[4]&&!v&&sonarWire){double d=sonar();echoAt=us()+450;echoEnd=echoAt+(d>4?38000:d*5800);} out[p]=v;}
int digitalRead(int p){if(p==18)return echo;if(p==16)return cup?LOW:HIGH;return LOW;}
bool ledcAttach(int,int,int){return true;} void ledcWrite(int p,uint32_t v){out[p]=v;} void ledcWriteTone(int p,int v){out[p]=v;}
void attachInterrupt(int p,void(*f)(),int){isr[p]=f;}
uint32_t esp_random(){static FILE*f=fopen("/dev/urandom","rb");uint32_t v;if(fread(&v,4,1,f)!=1)abort();return v;}
int WireT::endTransmission(bool){return addr==0x68?(mpu?0:2):addr==0x27?0:2;}
int WireT::requestFrom(int,int n){if(!mpu)return 0;delayMicroseconds(1500);double s=upside?-1:1,a=tilt*M_PI/180;double r[7]={sin(a)*16384+gauss(300),gauss(300),s*cos(a)*16384+gauss(300),0,0,0,(s*turnRate*180/M_PI+1.3)*65.5+gauss(8)};for(int i=0;i<7;i++){int16_t q=lround(r[i]);buf[2*i]=q>>8;buf[2*i+1]=q&255;}pos=0;return n;}
int SerialT::available(){return keys.size();} int SerialT::read(){int c=keys[0];keys.erase(0,1);return c;}
int WiFiT::status(){return wifi?WL_CONNECTED:0;}
int WiFiClient::connect(const char*,uint16_t p){addrinfo hi{},*r;hi.ai_family=AF_INET;hi.ai_socktype=SOCK_STREAM;const char*o=getenv("BROKER_PORT");if(getaddrinfo("127.0.0.1",o?o:std::to_string(p).c_str(),&hi,&r))return 0;fd=socket(AF_INET,SOCK_STREAM,0);if(::connect(fd,r->ai_addr,r->ai_addrlen)){close(fd);fd=-1;return 0;}return 1;}
void WiFiClient::stop(){if(fd>=0)close(fd);fd=-1;}
uint8_t WiFiClient::connected(){if(fd<0)return 0;if(!wifi){stop();return 0;}char c;int n=recv(fd,&c,1,MSG_PEEK|MSG_DONTWAIT);if(n==0){stop();return 0;}return 1;}
int WiFiClient::available(){if(fd<0)return 0;int n=0;ioctl(fd,FIONREAD,&n);return n;}
int WiFiClient::read(){uint8_t c;return recv(fd,&c,1,0)==1?c:-1;} int WiFiClient::read(uint8_t*b,size_t n){return recv(fd,b,n,0);}
size_t WiFiClient::write(const uint8_t*b,size_t n){if(fd<0)return 0;int k=send(fd,b,n,MSG_NOSIGNAL);return k<0?0:k;}
void setup();void loop();
int main(){upside=getenv("UPSIDE");fcntl(0,F_SETFL,O_NONBLOCK);setup();printf("[ready]\n");fflush(stdout);double shown=0;for(;;){world();loop();std::this_thread::sleep_for(std::chrono::microseconds(60));if(us()/1e6-shown>.5){shown=us()/1e6;printf("[lcd] %.16s|%.16s\n",lcdMem[0],lcdMem[1]);fflush(stdout);}}}
