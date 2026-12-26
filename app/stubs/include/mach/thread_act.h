/* PS3Native stub: Darwin <mach/thread_act.h>. */
#pragma once
#include <mach/mach_types.h>
#include <mach/thread_status.h>
#ifdef __cplusplus
extern "C" {
#endif
struct thread_basic_info {
  time_value_t user_time;
  time_value_t system_time;
  integer_t cpu_usage;
  policy_t policy;
  integer_t run_state;
  integer_t flags;
  integer_t suspend_count;
  integer_t sleep_time;
};
#define THREAD_BASIC_INFO 3
#define THREAD_BASIC_INFO_COUNT \
  ((mach_msg_type_number_t)(sizeof(struct thread_basic_info) / sizeof(uint32_t)))
kern_return_t thread_suspend(thread_act_t);
kern_return_t thread_resume(thread_act_t);
kern_return_t thread_get_state(thread_act_t, thread_state_flavor_t,
                               thread_state_t, mach_msg_type_number_t *);
kern_return_t thread_set_state(thread_act_t, thread_state_flavor_t,
                               thread_state_t, mach_msg_type_number_t);
kern_return_t thread_info(thread_act_t, thread_flavor_t, thread_info_t,
                          mach_msg_type_number_t *);
#ifdef __cplusplus
}
#endif
