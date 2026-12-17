/* Additional RV64GC instruction checks. No privileged access or host-side oracle required. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int muldiv(void) {
    uint64_t hi, quotient, remainder, overflow;
    uint64_t x = UINT64_C(0x8000000000000000), minus_one = UINT64_MAX;
    __asm__ volatile("mulhu %0,%1,%2" : "=r"(hi) : "r"(x), "r"(minus_one));
    __asm__ volatile("divu %0,%1,zero" : "=r"(quotient) : "r"(x));
    __asm__ volatile("rem %0,%1,zero" : "=r"(remainder) : "r"(x));
    __asm__ volatile("div %0,%1,%2" : "=r"(overflow) : "r"(x), "r"(minus_one));
    return hi == x - 1 && quotient == minus_one && remainder == x && overflow == x;
}

static int atomic_add(void) {
    volatile uint64_t value = UINT64_MAX - 3;
    uint64_t previous;
    __asm__ volatile("amoadd.d.aqrl %0,%2,(%1)" : "=&r"(previous)
                     : "r"(&value), "r"((uint64_t)9) : "memory");
    return previous == UINT64_MAX - 3 && value == 5;
}

static int floating(void) {
    unsigned long saved, flags;
    float single;
    double fused;
    uint32_t bits;
    __asm__ volatile("frcsr %0\n\tfscsr zero\n\tfdiv.s %2,%3,%4,rne\n\tfrflags %1\n\tfscsr %0"
                     : "=&r"(saved), "=&r"(flags), "=&f"(single) : "f"(1.0f), "f"(0.0f) : "memory");
    memcpy(&bits, &single, sizeof(bits));
    __asm__ volatile("fmadd.d %0,%1,%2,%3,rne" : "=f"(fused)
                     : "f"(-1.5), "f"(4.0), "f"(6.5));
    return bits == 0x7f800000U && flags == 8 && fused == 0.5;
}

static int compressed(void) {
    uintptr_t value = 31;
    __asm__ volatile(".option push\n.option rvc\nc.addi %0,-32\n.option pop" : "+r"(value));
    return value == UINTPTR_MAX;
}

int main(void) {
    int m = muldiv(), a = atomic_add(), fd = floating(), c = compressed();
    printf("M=%d A=%d FD=%d C=%d\n", m, a, fd, c);
    return !(m && a && fd && c);
}
