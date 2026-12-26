/* PS3Native stub: Darwin <mach/mach_types.h> (arm64). Types/constants
 * only; functions are declared in the mach/*.h stubs that use them.
 * Layouts follow the public Darwin headers. */
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef int kern_return_t;
typedef int boolean_t;
typedef int integer_t;
typedef unsigned int natural_t;
typedef unsigned int mach_port_t;
typedef mach_port_t mach_port_name_t;
typedef mach_port_t thread_act_t;
typedef mach_port_t task_t;
typedef mach_port_t vm_map_t;
typedef unsigned int mach_msg_type_number_t;
typedef int *thread_state_t;
typedef int thread_state_flavor_t;
typedef int *thread_info_t;
typedef int thread_flavor_t;
typedef int *vm_region_info_t;
typedef int vm_region_flavor_t;
typedef int vm_prot_t;
typedef int vm_inherit_t;
typedef int vm_behavior_t;
typedef int policy_t;
typedef uint64_t mach_vm_address_t;
typedef uint64_t mach_vm_size_t;
typedef uint64_t memory_object_offset_t;
typedef struct { int seconds; int microseconds; } time_value_t;
#define KERN_SUCCESS 0
#define MACH_PORT_NULL ((mach_port_t)0)
#define VM_PROT_NONE 0x00
#define VM_PROT_READ 0x01
#define VM_PROT_WRITE 0x02
#define VM_PROT_EXECUTE 0x04
extern mach_port_t mach_task_self_;
#define mach_task_self() mach_task_self_
kern_return_t mach_port_deallocate(task_t, mach_port_t);
#ifdef __cplusplus
}
#endif
