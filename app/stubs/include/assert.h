/* PS3Native stub: Darwin <assert.h>. Real assert via __assert_rtn
 * (was a no-op macro; NDEBUG still disables). */
#pragma once
#ifdef __cplusplus
extern "C" {
#endif
void __assert_rtn(const char *, const char *, int, const char *)
    __attribute__((noreturn));
#ifdef __cplusplus
}
#endif
#ifdef NDEBUG
#define assert(x) ((void)0)
#else
#define assert(x) ((x) ? (void)0 : __assert_rtn(__func__, __FILE__, __LINE__, #x))
#endif
