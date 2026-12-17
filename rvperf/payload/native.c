/* Bounded Linux microbenchmarks. Wall time includes pthread start/join for multi-worker tests. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static double now(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) exit(2);
    return (double)ts.tv_sec + ts.tv_nsec * 1e-9;
}
static void metric(const char *key, double value) {
    if (!isfinite(value) || value <= 0) exit(2);
    printf("%s=%.9g\n", key, value);
}

static uint64_t mix(uint64_t x) {
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    return x * UINT64_C(2685821657736338717);
}

enum { ITER = 4000000, MAX_THREADS = 8, MIB = 1024 * 1024 };
struct task {
    double stop;
    uint64_t loops;
    int ok;
    int monitor;
    long peak;
};

static _Atomic int too_hot;

static long temperature(void) {
    glob_t zones = {0};
    long peak = 0;
    if (!glob("/sys/class/thermal/thermal_zone*/temp", GLOB_NOSORT, NULL, &zones)) {
        for (size_t i = 0; i < zones.gl_pathc; ++i) {
            FILE *zone = fopen(zones.gl_pathv[i], "r");
            if (zone) {
                long value;
                if (fscanf(zone, "%ld", &value) == 1 && value > 1000 && value <= 150000 && value > peak)
                    peak = value;
                fclose(zone);
            }
        }
    }
    globfree(&zones);
    return peak;
}

/* Four independent chains. The reference was calculated using binary64, no FP contraction. */
static int fp_chain(void) {
    volatile double seed = 1.0;
    double a = seed, b = 2, c = 3, d = 4;
    for (int i = 0; i < ITER; i++) {
        a = a * 1.00000001 + 1.;
        b = b * 1.00000002 + 2.;
        c = c * 1.00000003 + 3.;
        d = d * 1.00000004 + 4.;
    }
    return a == 0x1.f22db3828739ep+21 && b == 0x1.fc5813657b654p+22 &&
           c == 0x1.8516f0ad51810p+23 && d == 0x1.08c1b36abd597p+24;
}

/* Independently generated check value for seed 1234567 after 4,000,000 iterations. */
static void *worker(void *data) {
    struct task *task = data;
    volatile uint64_t seed = 1234567;
    double next_check = 0;
    do {
        uint64_t x = seed;
        for (int i = 0; i < ITER; i++) x = mix(x);
        if (x != UINT64_C(0xd2aaeafe8fa88762)) return NULL;
        if (task->stop && !fp_chain()) return NULL;
        task->loops++;
        if (task->monitor && now() >= next_check) {
            long t = temperature();
            if (t > task->peak) task->peak = t;
            if (t >= 85000) atomic_store(&too_hot, 1);
            next_check = now() + 1.;
        }
    } while (task->stop && !atomic_load(&too_hot) && now() < task->stop);
    task->ok = 1;
    return NULL;
}

static int concurrent(int n, int seconds) {
    struct task tasks[MAX_THREADS] = {0};
    pthread_t threads[MAX_THREADS];
    if (n < 1 || n > MAX_THREADS || seconds < 0 || seconds > 86400) return 2;
    tasks[0].monitor = seconds > 0;
    const double start = now();
    for (int i = 0; i < n; i++) {
        if (seconds) tasks[i].stop = start + seconds;
        if (pthread_create(&threads[i], NULL, worker, &tasks[i])) return 2;
    }
    uint64_t loops = 0;
    for (int i = 0; i < n; i++) {
        if (pthread_join(threads[i], NULL)) return 2;
        if (!tasks[i].ok) return 1;
        loops += tasks[i].loops;
    }
    const double elapsed = now() - start;
    if (seconds) {
        printf("stress_peak_mc=%ld\n", tasks[0].peak);
        if (atomic_load(&too_hot)) return 78;
        metric("stress_elapsed", elapsed);
        metric("stress_blocks", (double)loops);
    } else {
        metric("parallel", loops * (double)ITER / elapsed / 1e6);
    }
    return 0;
}

static int cpu(int threads) {
    struct task one = {0};
    const double start = now();
    worker(&one);
    const double t = now() - start;
    if (!one.ok) return 1;
    metric("integer", ITER / t / 1e6);

    const double fp_start = now();
    if (!fp_chain()) return 1;
    const double fp_elapsed = now() - fp_start;
    metric("fp64", ITER * 8.0 / fp_elapsed / 1e6);
    return concurrent(threads, 0);
}

static int memory(int mib) {
    /* Sattolo shuffle gives a deterministic single cycle, even for non-powers of two. */
    const uint32_t n = (uint32_t)mib * MIB / sizeof(uint32_t);
    uint32_t *links = malloc((size_t)n * sizeof(*links));
    if (!links) return 2;
    for (uint32_t i = 0; i < n; i++) links[i] = i;
    uint64_t state = 31;
    for (uint32_t i = n - 1; i; i--) {
        state = mix(state);
        uint32_t j = state % i, v = links[i];
        links[i] = links[j];
        links[j] = v;
    }
    uint32_t k = 0;
    const double start = now();
    for (uint32_t i = 0; i < n; i++) k = links[k];
    const double elapsed = now() - start;
    free(links);
    if (k != 0) return 1;
    metric("latency", elapsed * 1e9 / n);
    return 0;
}

static int system_cost(void) {
    const int calls = 100000, pairs = 4000;
    const pid_t pid = getpid();
    const double start = now();
    for (int i = 0; i < calls; i++) if (syscall(SYS_getpid) != pid) return 1;
    metric("getpid", (now() - start) * 1e9 / calls);
    int forward[2], back[2];
    if (pipe(forward) || pipe(back)) return 2;
    pid_t child = fork();
    if (child < 0) return 2;
    char value = 42;
    if (child == 0) {
        close(forward[1]);
        close(back[0]);
        for (int i = 0; i <= pairs; i++) {
            if (read(forward[0], &value, 1) != 1 || write(back[1], &value, 1) != 1) _exit(2);
        }
        _exit(0);
    }
    close(forward[0]);
    close(back[1]);
    double begin = 0;
    for (int i = 0; i <= pairs; i++) {
        if (i == 1) begin = now();
        if (write(forward[1], &value, 1) != 1 || read(back[0], &value, 1) != 1) return 2;
        if (value != 42) return 1;
    }
    const double elapsed = now() - begin;
    close(forward[1]);
    close(back[0]);
    int status = 0;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) return 2;
    metric("pipe_rtt", elapsed * 1e6 / pairs);
    return 0;
}

static int file_cost(int mib) {
    struct statvfs stat;
    const size_t len = (size_t)mib * MIB;
    if (statvfs(".", &stat)) return 2;
    if ((double)stat.f_bavail * stat.f_frsize < len + 16 * MIB) return 77;
    char name[] = "io.XXXXXX";
    int fd = mkstemp(name);
    if (fd < 0 || unlink(name)) return 2;
    unsigned char buf[65536], verify[65536];
    uint64_t seed = 321;
    for (size_t i = 0; i < sizeof(buf); i++) buf[i] = (unsigned char)(seed = mix(seed));
    const double start = now();
    for (size_t i = 0; i < len; i += sizeof(buf)) {
        buf[0] = (unsigned char)(i / sizeof(buf));
        if (write(fd, buf, sizeof(buf)) != (ssize_t)sizeof(buf)) return 2;
    }
    if (fsync(fd)) return 2;
    metric("file_sync", len / (now() - start) / 1e6);
    if (lseek(fd, 0, SEEK_SET) < 0) return 2;
    const double read_start = now();
    for (size_t i = 0; i < len; i += sizeof(buf)) {
        buf[0] = (unsigned char)(i / sizeof(buf));
        if (read(fd, verify, sizeof(verify)) != (ssize_t)sizeof(verify)) return 2;
        if (memcmp(buf, verify, sizeof(buf))) return 1;
    }
    metric("file_read", len / (now() - read_start) / 1e6);
    return close(fd) ? 2 : 0;
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    int n = atoi(argv[2]), seconds = atoi(argv[3]);
    if (n < 1 || n > 64) return 2;
    if (!strcmp(argv[1], "cpu")) return cpu(n);
    if (!strcmp(argv[1], "memory")) return memory(n);
    if (!strcmp(argv[1], "system")) return system_cost();
    if (!strcmp(argv[1], "file")) return file_cost(n);
    if (!strcmp(argv[1], "stress")) return concurrent(n, seconds);
    return 2;
}
