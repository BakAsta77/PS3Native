/* PS3Native stub: Darwin <mach-o/loader.h> (64-bit subset). */
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
struct mach_header_64 {
  uint32_t magic, cputype, cpusubtype, filetype;
  uint32_t ncmds, sizeofcmds, flags, reserved;
};
struct mach_header {
  uint32_t magic, cputype, cpusubtype, filetype;
  uint32_t ncmds, sizeofcmds, flags;
};
struct load_command { uint32_t cmd, cmdsize; };
struct segment_command_64 {
  uint32_t cmd, cmdsize;
  char segname[16];
  uint64_t vmaddr, vmsize, fileoff, filesize;
  int32_t maxprot, initprot;
  uint32_t nsects, flags;
};
#define LC_SEGMENT_64 0x19
#ifdef __cplusplus
}
#endif
