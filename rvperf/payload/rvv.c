/* Exercise RVV 1.0 with a tail, including load, arithmetic and store. */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

int main(void) {
    int32_t a[263], b[263], c[263];
    size_t vlenb;
    __asm__ volatile("csrr %0, vlenb" : "=r"(vlenb));
    for (int i = 0; i < 263; i++) {
        a[i] = i * 2 + 1;
        b[i] = 3 - i;
        c[i] = 0;
    }
    for (size_t i = 0; i < 263;) {
        size_t vl;
        __asm__ volatile(
            "vsetvli %0, %1, e32, m1, ta, ma\n"
            "vle32.v v8, (%2)\n"
            "vle32.v v9, (%3)\n"
            "vadd.vv v10, v8, v9\n"
            "vse32.v v10, (%4)\n"
            : "=&r"(vl) : "r"(263 - i), "r"(a + i), "r"(b + i), "r"(c + i) : "memory");
        if (!vl || vl > 263 - i) return 1;
        i += vl;
    }
    for (int i = 0; i < 263; i++) if (c[i] != i + 4) return 1;
    printf("vlen_bits=%zu\n", vlenb * 8);
    return 0;
}
