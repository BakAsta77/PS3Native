/* PS3Native stub: Darwin <setjmp.h>.
 * Buffers are deliberately oversized vs the real arm64 jmp_buf, which
 * is ABI-safe for caller-allocated storage (setjmp writes only its
 * own layout at offset 0). Do not embed these in shared structs. */
#pragma once
#ifdef __cplusplus
extern "C" {
#endif
typedef long jmp_buf[48];
typedef long sigjmp_buf[64];
int setjmp(jmp_buf) __attribute__((returns_twice));
void longjmp(jmp_buf, int) __attribute__((noreturn));
int _setjmp(jmp_buf) __attribute__((returns_twice));
void _longjmp(jmp_buf, int) __attribute__((noreturn));
int sigsetjmp(sigjmp_buf, int) __attribute__((returns_twice));
void siglongjmp(sigjmp_buf, int) __attribute__((noreturn));
#ifdef __cplusplus
}
#endif
