/* Grouped hardware counters, own thread and userspace only. Never change perf policy. */
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <unistd.h>
#if defined(__has_include)
#if __has_include(<linux/perf_event.h>) && defined(SYS_perf_event_open)
#include <linux/perf_event.h>
#define RVP_PERF 1
#endif
#endif

#ifdef RVP_PERF
static int unavailable(void) {
    if (errno == EACCES || errno == EPERM) puts("pmu_skip=permission");
    else if (errno == ENOSYS || errno == ENOENT || errno == EOPNOTSUPP || errno == ENODEV || errno == EINVAL)
        puts("pmu_skip=unsupported");
    else puts("pmu_skip=unavailable");
    return 77;
}

static int counter(uint64_t event, int group) {
    struct perf_event_attr attr = {
        .type = PERF_TYPE_HARDWARE, .size = sizeof(attr), .config = event,
        .disabled = group < 0, .exclude_kernel = 1, .exclude_hv = 1,
        .read_format = PERF_FORMAT_GROUP | PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING
    };
    return syscall(SYS_perf_event_open, &attr, 0, -1, group, PERF_FLAG_FD_CLOEXEC);
}

int main(void) {
    int cycles = counter(PERF_COUNT_HW_CPU_CYCLES, -1);
    if (cycles < 0) return unavailable();
    int inst = counter(PERF_COUNT_HW_INSTRUCTIONS, cycles);
    if (inst < 0 || ioctl(cycles, PERF_EVENT_IOC_RESET, PERF_IOC_FLAG_GROUP)
            || ioctl(cycles, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP)) return unavailable();
    uint64_t x = 1234567;
    for (int i = 0; i < 4000000; ++i) {
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        x *= UINT64_C(2685821657736338717);
    }
    __asm__ volatile("" : "+r"(x) :: "memory");
    if (ioctl(cycles, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP)) return 2;
    if (x != UINT64_C(0xd2aaeafe8fa88762)) return 1;
    struct { uint64_t nr, enabled, running, cycles, instructions; } group = {0};
    if (read(cycles, &group, sizeof(group)) != sizeof(group) || group.nr != 2) {
        puts("pmu_skip=incomplete");
        return 77;
    }
    close(inst);
    close(cycles);
    if (!group.cycles || !group.instructions || !group.enabled ||
            (double)group.running / group.enabled < 0.95) {
        puts("pmu_skip=coverage");
        return 77;
    }
    printf("ipc=%.9g\n", (double)group.instructions / group.cycles);
    return 0;
}
#else
int main(void) { puts("pmu_skip=headers"); return 77; }
#endif
