/* PS3Native stub: Darwin <sys/syscall.h>. syscall() exists in
 * libSystem (deprecated in the SDK); the runtime only references it
 * on its Linux branch, but includes the header unconditionally. */
#pragma once
#ifdef __cplusplus
extern "C" {
#endif
long syscall(int, ...);
#ifdef __cplusplus
}
#endif
