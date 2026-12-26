/* PS3Native stub: Darwin <mach/mach_time.h>. */
#pragma once
#include <stdint.h>
#include <mach/mach_types.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct { uint32_t numer; uint32_t denom; } mach_timebase_info_data_t;
typedef mach_timebase_info_data_t *mach_timebase_info_t;
kern_return_t mach_timebase_info(mach_timebase_info_t);
uint64_t mach_absolute_time(void);
uint64_t mach_continuous_time(void);
#ifdef __cplusplus
}
#endif
