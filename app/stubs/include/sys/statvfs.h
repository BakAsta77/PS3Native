/* PS3Native stub: Darwin <sys/statvfs.h> (arm64).
 * fsblkcnt_t/fsfilcnt_t are 32-bit on Darwin: the old unsigned-long
 * counts shifted every field after f_frsize by 4 bytes each, so
 * f_bfree/f_bavail (the free-space numbers the runtime consumes)
 * were read from the wrong offsets. Layout asserted below. */
#pragma once
#include <stddef.h>
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef unsigned int fsblkcnt_t;
typedef unsigned int fsfilcnt_t;
struct statvfs {
  unsigned long f_bsize;
  unsigned long f_frsize;
  fsblkcnt_t f_blocks;
  fsblkcnt_t f_bfree;
  fsblkcnt_t f_bavail;
  fsfilcnt_t f_files;
  fsfilcnt_t f_ffree;
  fsfilcnt_t f_favail;
  unsigned long f_fsid;
  unsigned long f_flag;
  unsigned long f_namemax;
};
#define ST_RDONLY 0x00000001
#define ST_NOSUID 0x00000002
_Static_assert(sizeof(struct statvfs) == 64, "statvfs size");
_Static_assert(offsetof(struct statvfs, f_blocks) == 16, "f_blocks off");
_Static_assert(offsetof(struct statvfs, f_bavail) == 24, "f_bavail off");
_Static_assert(offsetof(struct statvfs, f_fsid) == 40, "f_fsid off");
_Static_assert(offsetof(struct statvfs, f_namemax) == 56, "f_namemax off");
int statvfs(const char *, struct statvfs *);
int fstatvfs(int, struct statvfs *);
#ifdef __cplusplus
}
#endif
