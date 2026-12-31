#pragma once
#include <cstdint>
#define ESP_OK 0
struct RxCtrl{int rssi;unsigned channel;}; struct esp_now_recv_info_t{uint8_t*src_addr;uint8_t*des_addr;RxCtrl*rx_ctrl;};
typedef void(*esp_now_recv_cb_t)(const esp_now_recv_info_t*,const uint8_t*,int);
extern esp_now_recv_cb_t bandCb; inline int esp_now_init(){return 0;} inline int esp_now_register_recv_cb(esp_now_recv_cb_t f){bandCb=f;return 0;}
