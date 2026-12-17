/* Build twice as separate objects. Exercises LP64, spill arguments and a mixed aggregate. */
#include <stdint.h>

struct mixed { double a; int64_t b; };
struct mixed transform(struct mixed x, int a, int b, int c, int d, int e, int f,
                       int g, int h, int i, double scale);
#ifdef CALLEE
struct mixed transform(struct mixed x, int a, int b, int c, int d, int e, int f,
                       int g, int h, int i, double scale) {
    uintptr_t sp;
    __asm__ volatile("mv %0,sp" : "=r"(sp));
    if (sp & 15) return (struct mixed){0, 0};
    x.a = x.a * scale + h;
    x.b += a - b + c - d + e - f + g + i;
    return x;
}
#else
int main(void) {
    if (sizeof(long) != 8 || sizeof(void *) != 8) return 1;
    struct mixed x = transform((struct mixed){3.25, INT64_C(0x100000000)}, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2.0);
    return !(x.a == 14.5 && x.b == INT64_C(0x10000000d));
}
#endif
