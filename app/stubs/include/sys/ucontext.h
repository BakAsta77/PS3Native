/* PS3Native stub: Darwin <sys/ucontext.h> (arm64).
 * Always exposes the embedded machine-state area (816 bytes) that the
 * real header only shows with _XOPEN_SOURCE: getcontext() writes
 * uc_mcsize bytes through uc_mcontext, so a header-only struct would
 * overflow. Total sizeof(ucontext_t)=880. The get/set/swap/make
 * context symbols exist in libSystem but are deprecated/unavailable-
 * annotated in the SDK; verify on device. */
#pragma once
#include <stddef.h>
#include <signal.h>
#include <mach/thread_status.h>
#ifdef __cplusplus
extern "C" {
#endif
struct __darwin_mcontext64 {
  arm_exception_state64_t __es;
  arm_thread_state64_t __ss;
  arm_neon_state64_t __ns;
};
typedef struct __darwin_mcontext64 *mcontext_t;
typedef struct __darwin_ucontext {
  int uc_onstack;
  sigset_t uc_sigmask;
  stack_t uc_stack;
  struct __darwin_ucontext *uc_link;
  size_t uc_mcsize;
  mcontext_t uc_mcontext;
  char __pad[8];
  char __mcontext_data[816];
} ucontext_t;
int getcontext(ucontext_t *);
int setcontext(const ucontext_t *);
int swapcontext(ucontext_t *, const ucontext_t *);
void makecontext(ucontext_t *, void (*)(void), int, ...);
#ifdef __cplusplus
}
#endif
