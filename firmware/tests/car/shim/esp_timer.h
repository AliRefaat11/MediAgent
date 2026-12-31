#pragma once
#include <thread>
#include <chrono>
struct esp_timer_create_args_t{void(*callback)(void*);void*arg;const char*name;};
typedef void(*esp_timer_handle_t)(void*);
inline int esp_timer_create(const esp_timer_create_args_t*a,esp_timer_handle_t*h){*h=a->callback;return 0;}
inline int esp_timer_start_periodic(esp_timer_handle_t h,uint64_t us){std::thread([=]{for(;;){std::this_thread::sleep_for(std::chrono::microseconds(us));h(nullptr);}}).detach();return 0;}
