/* PS3Native stub: <stdatomic.h> mapped to clang __atomic builtins.
 * Works in C and (as a clang extension) C++. */
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
typedef enum memory_order {
  memory_order_relaxed = __ATOMIC_RELAXED,
  memory_order_consume = __ATOMIC_CONSUME,
  memory_order_acquire = __ATOMIC_ACQUIRE,
  memory_order_release = __ATOMIC_RELEASE,
  memory_order_acq_rel = __ATOMIC_ACQ_REL,
  memory_order_seq_cst = __ATOMIC_SEQ_CST
} memory_order;
#ifdef __cplusplus
typedef _Atomic bool atomic_bool;
#else
typedef _Atomic _Bool atomic_bool;
#endif
typedef _Atomic char atomic_char;
typedef _Atomic signed char atomic_schar;
typedef _Atomic unsigned char atomic_uchar;
typedef _Atomic short atomic_short;
typedef _Atomic unsigned short atomic_ushort;
typedef _Atomic int atomic_int;
typedef _Atomic unsigned int atomic_uint;
typedef _Atomic long atomic_long;
typedef _Atomic unsigned long atomic_ulong;
typedef _Atomic long long atomic_llong;
typedef _Atomic unsigned long long atomic_ullong;
typedef _Atomic int_least32_t atomic_int_least32_t;
typedef _Atomic uint_least32_t atomic_uint_least32_t;
typedef _Atomic int_least64_t atomic_int_least64_t;
typedef _Atomic uint_least64_t atomic_uint_least64_t;
typedef _Atomic int_fast32_t atomic_int_fast32_t;
typedef _Atomic uint_fast32_t atomic_uint_fast32_t;
typedef _Atomic int_fast64_t atomic_int_fast64_t;
typedef _Atomic uint_fast64_t atomic_uint_fast64_t;
typedef _Atomic intptr_t atomic_intptr_t;
typedef _Atomic uintptr_t atomic_uintptr_t;
typedef _Atomic size_t atomic_size_t;
typedef _Atomic ptrdiff_t atomic_ptrdiff_t;
#define ATOMIC_VAR_INIT(v) (v)
#define atomic_init(obj, v) __c11_atomic_store(obj, v, __ATOMIC_RELAXED)
#define atomic_load_explicit(obj, order) __c11_atomic_load(obj, order)
#define atomic_load(obj) __c11_atomic_load(obj, __ATOMIC_SEQ_CST)
#define atomic_store_explicit(obj, v, order) __c11_atomic_store(obj, v, order)
#define atomic_store(obj, v) __c11_atomic_store(obj, v, __ATOMIC_SEQ_CST)
#define atomic_exchange_explicit(obj, v, order) __c11_atomic_exchange(obj, v, order)
#define atomic_exchange(obj, v) __c11_atomic_exchange(obj, v, __ATOMIC_SEQ_CST)
#define atomic_fetch_add_explicit(obj, v, order) __c11_atomic_fetch_add(obj, v, order)
#define atomic_fetch_add(obj, v) __c11_atomic_fetch_add(obj, v, __ATOMIC_SEQ_CST)
#define atomic_fetch_sub_explicit(obj, v, order) __c11_atomic_fetch_sub(obj, v, order)
#define atomic_fetch_sub(obj, v) __c11_atomic_fetch_sub(obj, v, __ATOMIC_SEQ_CST)
#define atomic_fetch_or_explicit(obj, v, order) __c11_atomic_fetch_or(obj, v, order)
#define atomic_fetch_or(obj, v) __c11_atomic_fetch_or(obj, v, __ATOMIC_SEQ_CST)
#define atomic_fetch_and_explicit(obj, v, order) __c11_atomic_fetch_and(obj, v, order)
#define atomic_fetch_and(obj, v) __c11_atomic_fetch_and(obj, v, __ATOMIC_SEQ_CST)
#define atomic_fetch_xor_explicit(obj, v, order) __c11_atomic_fetch_xor(obj, v, order)
#define atomic_fetch_xor(obj, v) __c11_atomic_fetch_xor(obj, v, __ATOMIC_SEQ_CST)
#define atomic_compare_exchange_strong_explicit(obj, exp, v, s, f) \
  __c11_atomic_compare_exchange_strong(obj, exp, v, s, f)
#define atomic_compare_exchange_strong(obj, exp, v) \
  __c11_atomic_compare_exchange_strong(obj, exp, v, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)
#define atomic_compare_exchange_weak_explicit(obj, exp, v, s, f) \
  __c11_atomic_compare_exchange_weak(obj, exp, v, s, f)
#define atomic_compare_exchange_weak(obj, exp, v) \
  __c11_atomic_compare_exchange_weak(obj, exp, v, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)
#define atomic_thread_fence(order) __atomic_thread_fence(order)
#define atomic_signal_fence(order) __atomic_signal_fence(order)
#define atomic_is_lock_free(obj) __atomic_is_lock_free(sizeof(*(obj)), obj)
typedef struct atomic_flag { atomic_bool _Value; } atomic_flag;
#define ATOMIC_FLAG_INIT { 0 }
#define atomic_flag_test_and_set_explicit(obj, order) \
  __c11_atomic_exchange(&(obj)->_Value, 1, order)
#define atomic_flag_test_and_set(obj) \
  __c11_atomic_exchange(&(obj)->_Value, 1, __ATOMIC_SEQ_CST)
#define atomic_flag_clear_explicit(obj, order) \
  __c11_atomic_store(&(obj)->_Value, 0, order)
#define atomic_flag_clear(obj) __c11_atomic_store(&(obj)->_Value, 0, __ATOMIC_SEQ_CST)
