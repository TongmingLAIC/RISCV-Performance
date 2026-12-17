/* Check Linux delivery of synchronous, process-local RISC-V exceptions. */
#define _POSIX_C_SOURCE 200809L
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>

static sigjmp_buf resume;
static volatile sig_atomic_t seen;
static volatile sig_atomic_t origin;

static void handler(int number, siginfo_t *info, void *context) {
    (void)context;
    seen = number;
    origin = info->si_code;
    siglongjmp(resume, 1);
}

static int deliver(int sig) {
    seen = origin = 0;
    if (sigsetjmp(resume, 1) == 0) {
        if (sig == SIGILL) __asm__ volatile(".word 0x00000000" ::: "memory");
        if (sig == SIGTRAP) __asm__ volatile("ebreak" ::: "memory");
        return 1;
    }
    printf("signal=%d code=%d\n", (int)seen, (int)origin);
    return seen != sig || origin <= 0;
}

int main(void) {
    struct sigaction action = { .sa_sigaction = handler, .sa_flags = SA_SIGINFO };
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGILL, &action, NULL) || sigaction(SIGTRAP, &action, NULL)) return 2;
    return deliver(SIGILL) || deliver(SIGTRAP);
}
