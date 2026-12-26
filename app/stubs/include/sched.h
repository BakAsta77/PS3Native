/* PS3Native stub: Darwin <sched.h>. No cpu_set_t / CPU_ZERO /
 * sched_setaffinity on Darwin (use pthread thread policies instead). */
#pragma once
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
struct sched_param { int sched_priority; };
#define SCHED_OTHER 1
#define SCHED_RR 2
#define SCHED_FIFO 4
int sched_yield(void);
int sched_get_priority_max(int);
int sched_get_priority_min(int);
int sched_setscheduler(pid_t, int, const struct sched_param *);
int sched_getscheduler(pid_t);
int sched_setparam(pid_t, const struct sched_param *);
int sched_getparam(pid_t, struct sched_param *);
#ifdef __cplusplus
}
#endif
