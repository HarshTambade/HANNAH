#include <uapi/linux/ptrace.h>
#include <linux/sched.h>

struct open_event_t {
    u32 pid;
    u32 uid;
    int flags;
    char comm[TASK_COMM_LEN];
};

BPF_PERF_OUTPUT(events);

TRACEPOINT_PROBE(syscalls, sys_enter_openat) {
    struct open_event_t event = {};
    u64 pid_tgid = bpf_get_current_pid_tgid();
    u64 uid_gid = bpf_get_current_uid_gid();

    event.pid = pid_tgid >> 32;
#ifdef HANNAH_SELF_PID
    /* The loader's own opens (forwarding an event can open files) would feed back into the stream. */
    if (event.pid == HANNAH_SELF_PID)
        return 0;
#endif
    event.uid = uid_gid & 0xffffffff;
    event.flags = args->flags;
    bpf_get_current_comm(&event.comm, sizeof(event.comm));
    events.perf_submit(args, &event, sizeof(event));
    return 0;
}
