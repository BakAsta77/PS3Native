/* PS3Native stub: Darwin <semaphore.h>.
 * WARNING: Darwin sem_init() is a stub that fails with ENOSYS and
 * there is no sem_timedwait; only named sem_open() works. Upstream
 * ps3recomp uses its own mutex+cond semaphore (posix_sem.h) instead. */
#pragma once
#include <sys/types.h>
#include <time.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct { int __sem; } sem_t;
#define SEM_FAILED ((sem_t *)-1)
#define SEM_VALUE_MAX 32767
int sem_init(sem_t *, int, unsigned int);
int sem_destroy(sem_t *);
sem_t *sem_open(const char *, int, ...);
int sem_close(sem_t *);
int sem_unlink(const char *);
int sem_post(sem_t *);
int sem_wait(sem_t *);
int sem_trywait(sem_t *);
int sem_getvalue(sem_t *, int *);
#ifdef __cplusplus
}
#endif
