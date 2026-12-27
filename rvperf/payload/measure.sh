#!/bin/sh
# Only constants and bounded integers selected by the controller are substituted.
set -u
export LC_ALL=C
umask 077
ulimit -c 0 2>/dev/null || :
[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = riscv64 ] || exit 40
command -v timeout >/dev/null 2>&1 && command -v mktemp >/dev/null 2>&1 || exit 41
work=$(mktemp -d /tmp/rvperf.XXXXXXXX) || exit 42
case "$work" in /tmp/rvperf.????????) ;; *) exit 42 ;; esac
trap 'cd /; rm -rf -- "$work"' EXIT
trap 'exit 125' HUP INT TERM
cd "$work" || exit 42
export TMPDIR="$work"
cc=@CC@
rounds=@SAMPLES@
mib=@MEMORY@
file_mib=@FILE@
workers=@WORKERS@
seconds=@STRESS@
mkdir posix || exit 42
@SOURCES@
printf 'RVP:fs=%s\n' "$(stat -f -c %T . 2>/dev/null || echo unknown)"

temperature() {
    for f in /sys/class/thermal/thermal_zone*/temp; do
        if [ -r "$f" ]; then cat "$f" 2>/dev/null; fi
    done | awk '/^[0-9]+$/ && $1 > 1000 && $1 <= 150000 && $1 > top {top=$1} END {print top+0}'
}
start() { printf '\nRVP_BEGIN %s\n' "$1"; }
end() { printf '\nRVP_END %s %s\n' "$1" "$2"; }
note() { start "$1"; end "$1" "$2"; }
hot=0
run() {
    which_test=$1
    limit=$2
    shift 2
    temp=$(temperature)
    printf 'RVP:temp=%s\n' "$temp"
    if [ "$temp" -ge 85000 ]; then hot=1; fi
    if [ "$hot" -eq 1 ]; then note "$which_test" 78; return; fi
    start "$which_test"
    timeout -k 3 "$limit" "$@" </dev/null 2>&1
    rc=$?
    if [ "$rc" -eq 78 ]; then hot=1; fi
    end "$which_test" "$rc"
}
build() { timeout -k 3 120 "$@" </dev/null 2>&1; }
# @cases rv64i
if build "$cc" -O2 rv64i.c -o isa; then run rv64i 20 ./isa; else note rv64i 70; fi
# @cases gc
if [ @GC@ -eq 1 ]; then
    if build "$cc" -O2 -march=rv64gc -mabi=lp64d gc.c -o gc; then run gc 20 ./gc; else note gc 70; fi
else note gc 77; fi
# @cases rvv
if [ @VECTOR@ -eq 1 ]; then
    if build "$cc" -O2 -fno-tree-vectorize -march=rv64gcv -mabi=lp64d rvv.c -o vector; then
        run rvv 20 ./vector
    else note rvv 70; fi
else note rvv 77; fi
# @cases traps
if build "$cc" -O2 traps.c -o traps; then run traps 15 ./traps; else note traps 70; fi
# @cases architecture fdt acpi smbios
if build "$cc" -O2 -pthread platform.c -o platform; then
    for case_name in @PLATFORM@; do run "$case_name" 20 ./platform "$case_name"; done
else
    for case_name in @PLATFORM@; do note "$case_name" 70; done
fi

# @cases abi gcc_clang clang_gcc
abi_case() {
    if build "$2" -O2 -c abi.c -o caller.o &&
       build "$3" -O2 -DCALLEE -c abi.c -o callee.o &&
       build "$cc" caller.o callee.o -o abi; then
        run "$1" 20 ./abi
    else note "$1" 70; fi
}
# @cases abi
abi_case abi "$cc" "$cc"
# @cases gcc_clang clang_gcc
if command -v gcc >/dev/null 2>&1 && command -v clang >/dev/null 2>&1; then
# @cases gcc_clang
    abi_case gcc_clang gcc clang
# @cases clang_gcc
    abi_case clang_gcc clang gcc
# @cases gcc_clang clang_gcc
else @ABI_SKIPS@; fi

# @cases cpu memory system file stress
if build "$cc" -O2 -ffp-contract=off -pthread native.c -o native; then
# @cases cpu memory system file
    for task in @TASKS@; do
        case "$task" in
            cpu) amount=$workers ;;
            memory) amount=$mib ;;
            file) amount=$file_mib ;;
            system) amount=1 ;;
        esac
        if [ "$amount" -eq 0 ]; then note "$task" 77; continue; fi
        i=0
        while [ "$i" -lt "$rounds" ]; do
            run "$task" 120 ./native "$task" "$amount" 0
            i=$((i + 1))
        done
    done
# @cases stress
    run stress "$((seconds+30))" ./native stress "$workers" "$seconds"
# @cases cpu memory system file stress
else
    for task in @NATIVE@; do note "$task" 70; done
fi
# @cases pmu
if build "$cc" -O2 pmu.c -o pmu; then run pmu 30 ./pmu; else note pmu 70; fi

# @cases stream
if [ -f stream.c ] && [ "$mib" -gt 0 ]; then
    if build "$cc" -O3 "-DSTREAM_ARRAY_SIZE=$((mib*131072))" -DNTIMES=10 stream.c -lm -o stream; then
        i=0
        while [ "$i" -lt "$rounds" ]; do
            run stream 180 ./stream
            i=$((i + 1))
        done
    else note stream 70; fi
else note stream 77; fi

# @cases coremark coremark_test
if [ -f core_main.c ]; then
    if build "$cc" -O2 -Iposix -I. '-DFLAGS_STR="-O2"' core_list_join.c core_main.c core_matrix.c \
        core_state.c core_util.c posix/core_portme.c -lrt -o coremark; then
        run coremark_test 180 ./coremark 0x3415 0x3415 0x66 0 7 1 2000
        run coremark 180 ./coremark 0 0 0x66 0 7 1 2000
    else note coremark_test 70; note coremark 70; fi
else note coremark_test 77; note coremark 77; fi

# @cases lmbench
if [ -f lat_syscall.c ]; then
    if build "$cc" -std=gnu11 -O2 -I@RPC_INCLUDE@ -ffunction-sections -Wl,--gc-sections \
        lat_syscall.c lib_timing.c \
        lib_sched.c lib_stats.c lib_debug.c getopt.c -lm -o lat_syscall; then
        run lmbench 180 ./lat_syscall -N 5 null
    else note lmbench 70; fi
else note lmbench 77; fi
# @cases *
printf 'RVP:temp=%s\nRVP:finished=1\n' "$(temperature)"
