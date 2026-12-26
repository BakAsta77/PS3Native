/* PS3Native stub: Darwin (arm64 iOS) <sys/types.h>. ABI sizes match
 * the real SDK; this is not a copy of Apple headers. */
#pragma once
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef int32_t dev_t;
typedef uint16_t mode_t;
typedef uint16_t nlink_t;
typedef uint64_t ino_t;
typedef uint32_t uid_t;
typedef uint32_t gid_t;
typedef int32_t pid_t;
typedef int64_t off_t;
typedef int32_t blksize_t;
typedef int64_t blkcnt_t;
typedef long ssize_t;
typedef uint32_t socklen_t;
typedef long time_t;
typedef uint32_t useconds_t;
typedef int32_t suseconds_t;
typedef unsigned long clock_t;
typedef uint32_t id_t;
typedef int64_t quad_t;
typedef uint64_t uquad_t;
typedef unsigned char u_char;
typedef unsigned short u_short;
typedef unsigned int u_int;
typedef unsigned long u_long;
typedef uint8_t u_int8_t;
typedef uint16_t u_int16_t;
typedef uint32_t u_int32_t;
typedef uint64_t u_int64_t;
typedef char *caddr_t;
typedef int64_t key_t;
typedef long clockid_t;
typedef void *timer_t;
#ifdef __cplusplus
}
#endif
