/* Linux-visible platform checks. This cannot validate privileged-mode or boot protocols. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/auxv.h>
#include <sys/mman.h>
#include <unistd.h>

static _Atomic uint64_t count;

static void *increment(void *unused) {
    (void)unused;
    for (int i = 0; i < 50000; ++i)
        atomic_fetch_add_explicit(&count, 1, memory_order_relaxed);
    return NULL;
}

static int architecture(void) {
    const unsigned long hwcap = getauxval(AT_HWCAP);
    const long page = sysconf(_SC_PAGESIZE);
    printf("pagesize=%ld\nhwcap=%lx\n", page, hwcap);
    if (page < 1024 || page > (1 << 24) || (page & (page-1)) || sizeof(void *) != 8) return 1;
    const char *required = "ima";
    if (!hwcap) return 77;
    while (*required) {
        if (!(hwcap & (1UL << (*required - 'a')))) return 1;
        ++required;
    }
    unsigned char *p = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) return 2;
    /* Unaligned read and write spanning two mapped pages, via standard C byte-copy semantics. */
    for (int i = 1; i < 8; i++) {
        uint64_t value = UINT64_C(0x8172635445362718) + i, readback;
        memcpy(p + page - i, &value, sizeof value);
        __asm__ volatile("" ::: "memory");
        memcpy(&readback, p + page - i, sizeof readback);
        if (readback != value) return 1;
    }
    if (munmap(p, 2 * page)) return 2;
    pthread_t other;
    if (pthread_create(&other, NULL, increment, NULL)) return 2;
    increment(NULL);
    if (pthread_join(other, NULL)) return 2;
    return atomic_load(&count) == 100000 ? 0 : 1;
}

static uint32_t be32(const unsigned char *s) {
    return ((uint32_t)s[0] << 24) | ((uint32_t)s[1] << 16) | ((uint32_t)s[2] << 8) | s[3];
}

static uint32_t le32(const unsigned char *s) {
    return ((uint32_t)s[3] << 24) | ((uint32_t)s[2] << 16) | ((uint32_t)s[1] << 8) | s[0];
}

static int checksum(const unsigned char *p, uint32_t n) {
    unsigned sum = 0;
    for (uint32_t i = 0; i < n; ++i) sum += p[i];
    return sum % 256;
}

static int firmware(const char *type) {
    const char *path = NULL;
    if (!strcmp(type, "fdt")) path = "/sys/firmware/fdt";
    if (!strcmp(type, "acpi")) path = "/sys/firmware/acpi/tables/FACP";
    if (!strcmp(type, "smbios")) path = "/sys/firmware/dmi/tables/smbios_entry_point";
    if (!path) return 2;
    FILE *f = fopen(path, "rb");
    if (!f) return (errno == EACCES || errno == ENOENT || errno == EPERM) ? 77 : 2;
    unsigned char buf[4096];
    size_t n = fread(buf, 1, sizeof(buf), f);
    if (ferror(f)) { fclose(f); return 2; }
    fclose(f);
    if (!strcmp(type, "fdt")) {
        if (n < 40 || be32(buf) != 0xd00dfeed) return 1;
        uint32_t size = be32(buf + 4), st = be32(buf + 8), strings = be32(buf + 12);
        if (size < 40 || st < 40 || strings < 40 || st > size || strings > size) return 1;
        return be32(buf + 32) > size - strings || be32(buf + 36) > size - st;
    }
    if (!strcmp(type, "acpi")) {
        if (n < 36 || memcmp(buf, "FACP", 4)) return 1;
        uint32_t size = le32(buf + 4);
        return size < 36 || size > n || checksum(buf, size);
    }
    if (n >= 24 && !memcmp(buf, "_SM3_", 5))
        return buf[6] < 24 || buf[6] > n || checksum(buf, buf[6]);
    if (n >= 31 && !memcmp(buf, "_SM_", 4))
        return buf[5] < 31 || buf[5] > n || checksum(buf, buf[5]);
    return 1;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    return !strcmp(argv[1], "architecture") ? architecture() : firmware(argv[1]);
}
