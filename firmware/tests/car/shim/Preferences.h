#pragma once
#include "Arduino.h"
#include <map>
class Preferences{std::map<std::string,std::string> m;void save();public:bool begin(const char*);
int getInt(const char*k,int d){return m.count(k)?atoi(m[k].c_str()):d;} void putInt(const char*k,int v){m[k]=std::to_string(v);save();}
bool getBool(const char*k,bool d){return getInt(k,d);} void putBool(const char*k,bool v){putInt(k,v);}
size_t getBytesLength(const char*k){return m[k].size();} void getBytes(const char*k,void*p,size_t n){memcpy(p,m[k].data(),n);} void putBytes(const char*k,const void*p,size_t n){m[k]=std::string((const char*)p,n);save();}};
