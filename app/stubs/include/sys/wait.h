/* PS3Native stub: Darwin <sys/wait.h>. (No child processes in an
 * iOS app sandbox; declared for compile compatibility.) */
#pragma once
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
#define WNOHANG 1
#define WUNTRACED 2
#define WEXITSTATUS(x) (((x) >> 8) & 0xff)
#define WTERMSIG(x) ((x) & 0x7f)
#define WSTOPSIG(x) WEXITSTATUS(x)
#define WIFEXITED(x) (WTERMSIG(x) == 0)
#define WIFSIGNALED(x) (WTERMSIG(x) != 0 && WTERMSIG(x) != 0x7f)
#define WIFSTOPPED(x) (WTERMSIG(x) == 0x7f)
pid_t wait(int *);
pid_t waitpid(pid_t, int *, int);
#ifdef __cplusplus
}
#endif
