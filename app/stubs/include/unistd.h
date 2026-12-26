/* PS3Native stub: Darwin <unistd.h>. _SC_* values are Darwin's.
 * No environ declaration: Darwin exposes it via _NSGetEnviron(), and a
 * plain extern may not resolve inside a guest dylib. */
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
#define STDIN_FILENO 0
#define STDOUT_FILENO 1
#define STDERR_FILENO 2
#define F_OK 0
#define X_OK 1
#define W_OK 2
#define R_OK 4
#define SEEK_SET 0
#define SEEK_CUR 1
#define SEEK_END 2
#define _SC_ARG_MAX 1
#define _SC_CHILD_MAX 2
#define _SC_CLK_TCK 3
#define _SC_NGROUPS_MAX 4
#define _SC_OPEN_MAX 5
#define _SC_JOB_CONTROL 6
#define _SC_SAVED_IDS 7
#define _SC_VERSION 8
#define _SC_PAGESIZE 29
#define _SC_PAGE_SIZE 29
#define _SC_NPROCESSORS_CONF 57
#define _SC_NPROCESSORS_ONLN 58
#define _SC_PHYS_PAGES 200
#define _PC_PATH_MAX 4
#define _PC_NAME_MAX 3
#define _PC_PIPE_BUF 2
extern char *optarg;
extern int optind, opterr, optopt;
int getopt(int, char *const *, const char *);
ssize_t read(int, void *, size_t);
ssize_t write(int, const void *, size_t);
ssize_t pread(int, void *, size_t, off_t);
ssize_t pwrite(int, const void *, size_t, off_t);
int close(int);
off_t lseek(int, off_t, int);
int fsync(int);
int fdatasync(int);
int ftruncate(int, off_t);
int truncate(const char *, off_t);
int access(const char *, int);
int faccessat(int, const char *, int, int);
int unlink(const char *);
int unlinkat(int, const char *, int);
int rmdir(const char *);
int link(const char *, const char *);
int symlink(const char *, const char *);
ssize_t readlink(const char *, char *, size_t);
int chdir(const char *);
int fchdir(int);
char *getcwd(char *, size_t);
int dup(int);
int dup2(int, int);
int pipe(int[2]);
pid_t getpid(void);
pid_t getppid(void);
uid_t getuid(void);
uid_t geteuid(void);
gid_t getgid(void);
gid_t getegid(void);
int setuid(uid_t);
int setgid(gid_t);
pid_t setsid(void);
pid_t getpgrp(void);
int setpgid(pid_t, pid_t);
pid_t fork(void);
int execve(const char *, char *const *, char *const *);
int execl(const char *, const char *, ...);
int execv(const char *, char *const *);
int execvp(const char *, char *const *);
void _exit(int) __attribute__((noreturn));
unsigned int sleep(unsigned int);
int usleep(useconds_t);
int pause(void);
long sysconf(int);
long pathconf(const char *, int);
long fpathconf(int, int);
int getpagesize(void);
int gethostname(char *, size_t);
int isatty(int);
char *ttyname(int);
int chown(const char *, uid_t, gid_t);
int fchown(int, uid_t, gid_t);
int lchown(const char *, uid_t, gid_t);
int getentropy(void *, size_t);
void *sbrk(intptr_t);
int brk(const void *);
#ifdef __cplusplus
}
#endif
