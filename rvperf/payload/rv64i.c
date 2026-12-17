/* Linux user-mode sanity checks, one per rv64i-I mnemonic. No ACT4 or Sail claims. */
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

#if !defined(__riscv) || __riscv_xlen != 64
#error "RV64 target required"
#endif
#define BEGIN ".option push\n.option norvc\n.option norelax\n"
#define END "\n.option pop\n"
static unsigned errors;
static void check(const char *name, uint64_t got, uint64_t ref) {
    if (got != ref) {
        fprintf(stderr, "%s: got 0x%" PRIx64 ", expected 0x%" PRIx64 "\n", name, got, ref);
        ++errors;
    }
    printf("INS %s %s\n", name, got == ref ? "PASS" : "FAIL");
}
#define REG(ins, a, b, ref) do { \
    __asm__ volatile(BEGIN #ins " %0,%1,%2" END : "=r"(x) : "r"((uint64_t)(a)), "r"((uint64_t)(b))); \
    check(#ins, x, (uint64_t)(ref)); \
} while (0)
#define IMM(ins, a, b, ref) do { \
    __asm__ volatile(BEGIN #ins " %0,%1," #b END : "=r"(x) : "r"((uint64_t)(a))); \
    check(#ins, x, (uint64_t)(ref)); \
} while (0)
#define BRANCH(ins, a, b) do { \
    uint64_t test = 0; \
    __asm__ volatile(BEGIN #ins " %1,%2,1f\naddi %0,%0,1\n1:" END \
        : "+r"(test) : "r"((uint64_t)(a)), "r"((uint64_t)(b))); \
    check(#ins, test, 0); \
} while (0)
#define LOAD(ins, ref) do { \
    __asm__ volatile(BEGIN #ins " %0,0(%1)" END : "=r"(x) : "r"(&word) : "memory"); \
    check(#ins, x, (uint64_t)(ref)); \
} while (0)
#define STORE(ins, ref) do { \
    word = 0; \
    __asm__ volatile(BEGIN #ins " %0,0(%1)" END :: "r"(UINT64_MAX), "r"(&word) : "memory"); \
    check(#ins, word, ref); \
} while (0)

int main(void) {
    uint64_t x, pc, link;
    volatile uint64_t word = UINT64_C(0x8181818181818181);
    REG(add, UINT64_MAX, 4, 3);
    IMM(addi, 24, -7, 17);
    REG(addw, 0x7fffffff, 1, -2147483648LL);
    IMM(addiw, 0xffffffffu, -1, -2);
    REG(sub, 1, 8, -7);
    REG(subw, UINT64_C(0x100000001), 4, -3);
    REG(and, 0x55, 0x17, 0x15);
    IMM(andi, 0x55, -2, 0x54);
    REG(or, 0x40, 0x17, 0x57);
    IMM(ori, 8, 1, 9);
    REG(xor, 0x55, 0x17, 0x42);
    IMM(xori, 8, -1, -9);
    REG(sll, 1, 65, 2);
    IMM(slli, 1, 40, UINT64_C(1) << 40);
    REG(sllw, 1, 31, -2147483648LL);
    IMM(slliw, 1, 31, -2147483648LL);
    REG(srl, UINT64_MAX, 60, 15);
    IMM(srli, UINT64_MAX, 61, 7);
    REG(srlw, UINT64_MAX, 28, 15);
    IMM(srliw, UINT64_MAX, 29, 7);
    REG(sra, -32, 2, -8);
    IMM(srai, -64, 5, -2);
    REG(sraw, 0x80000000u, 29, -4);
    IMM(sraiw, 0x80000000u, 30, -2);
    REG(slt, -8, 3, 1);
    IMM(slti, -4, -2, 1);
    REG(sltu, -1, 0, 0);
    IMM(sltiu, 4, -1, 1);
    BRANCH(beq, 3, 3);
    BRANCH(bne, 3, 4);
    BRANCH(blt, -1, 1);
    BRANCH(bge, 1, -1);
    BRANCH(bltu, 1, -1);
    BRANCH(bgeu, -1, 1);
    LOAD(lb, -127);
    LOAD(lbu, 0x81);
    LOAD(lh, -32383);
    LOAD(lhu, 0x8181);
    LOAD(lw, UINT64_C(0xffffffff81818181));
    LOAD(lwu, 0x81818181u);
    LOAD(ld, UINT64_C(0x8181818181818181));
    STORE(sb, 0xff);
    STORE(sh, 0xffff);
    STORE(sw, 0xffffffffu);
    STORE(sd, UINT64_MAX);
    __asm__ volatile(BEGIN "lui %0,0x80000" END : "=r"(x));
    check("lui", x, UINT64_C(0xffffffff80000000));
    __asm__ volatile(BEGIN "auipc %0,0\nauipc %1,1" END : "=&r"(pc), "=r"(x));
    check("auipc", x - pc, 4100);
    __asm__ volatile(BEGIN "auipc %0,0\njal %1,1f\naddi %1,%1,1\n1:" END
                     : "=&r"(pc), "=r"(link));
    check("jal", link - pc, 8);
    __asm__ volatile(BEGIN "auipc %0,0\njalr %1,12(%0)\naddi %1,%1,1" END
                     : "=&r"(pc), "=r"(link));
    check("jalr", link - pc, 8);
    __asm__ volatile(BEGIN "fence rw,rw" END ::: "memory");
    check("fence", word, UINT64_MAX);
    x = 7;
    __asm__ volatile(BEGIN "nop" END : "+r"(x));
    check("nop", x, 7);
    return errors ? 1 : 0;
}
