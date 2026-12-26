/* PS3Native stub: Darwin <pthread/qos.h>. Class values are Darwin's. */
#pragma once
#include <pthread.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef enum {
  QOS_CLASS_USER_INTERACTIVE = 0x21,
  QOS_CLASS_USER_INITIATED = 0x19,
  QOS_CLASS_DEFAULT = 0x15,
  QOS_CLASS_UTILITY = 0x11,
  QOS_CLASS_BACKGROUND = 0x09,
  QOS_CLASS_UNSPECIFIED = 0x00
} qos_class_t;
int pthread_set_qos_class_self_np(qos_class_t, int);
int pthread_get_qos_class_np(pthread_t, qos_class_t *, int *);
#ifdef __cplusplus
}
#endif
