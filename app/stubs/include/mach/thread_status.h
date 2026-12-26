/* PS3Native stub: Darwin <mach/thread_status.h> arm64 thread state.
 * arm_thread_state64_t is 272 bytes; accessors are macros here (the
 * SDK's PAC-stripping inline functions reduce to field access for the
 * values this runtime reads/writes). */
#pragma once
#include <stdint.h>
#include <mach/mach_types.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
  uint64_t __x[29];
  uint64_t __fp;
  uint64_t __lr;
  uint64_t __sp;
  uint64_t __pc;
  uint32_t __cpsr;
  uint32_t __pad;
} arm_thread_state64_t;
typedef struct {
  uint64_t __far;
  uint32_t __esr;
  uint32_t __exception;
} arm_exception_state64_t;
typedef struct {
  uint64_t __v[64];
  uint32_t __fpsr;
  uint32_t __fpcr;
} arm_neon_state64_t;
#define ARM_THREAD_STATE64 6
#define ARM_THREAD_STATE64_COUNT \
  ((mach_msg_type_number_t)(sizeof(arm_thread_state64_t) / sizeof(uint32_t)))
#define arm_thread_state64_get_pc(s) ((s).__pc)
#define arm_thread_state64_get_sp(s) ((s).__sp)
#define arm_thread_state64_get_fp(s) ((s).__fp)
#define arm_thread_state64_get_lr(s) ((s).__lr)
#define arm_thread_state64_set_pc_fptr(s, v) ((s).__pc = (uint64_t)(uintptr_t)(v))
#define arm_thread_state64_set_sp(s, v) ((s).__sp = (uint64_t)(v))
#define arm_thread_state64_set_fp(s, v) ((s).__fp = (uint64_t)(v))
#define arm_thread_state64_set_lr_fptr(s, v) ((s).__lr = (uint64_t)(uintptr_t)(v))
#define __darwin_arm_thread_state64_get_pc(s) ((s).__pc)
#define __darwin_arm_thread_state64_get_sp(s) ((s).__sp)
#define __darwin_arm_thread_state64_get_fp(s) ((s).__fp)
#define __darwin_arm_thread_state64_get_lr(s) ((s).__lr)
#ifdef __cplusplus
}
#endif
