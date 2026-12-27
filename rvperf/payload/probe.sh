#!/bin/sh
# Read-only, unprivileged Linux inventory. Never print host names, IPs or serial numbers.
export LC_ALL=C
item() { printf 'RVP:%s=%s\n' "$1" "$(printf '%s' "$2" | tr -d '\r\n' | cut -c1-1024)"; }
field() { awk -F: -v k="$1" '{gsub(/[ \t]/,"",$1); if($1==k) {sub(/^[ \t]+/,"",$2); print $2; exit}}' /proc/cpuinfo; }
present() { if test -e "$2"; then item "$1" yes; else item "$1" no; fi; }
item system "$(uname -s)"
item arch "$(uname -m)"
[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = riscv64 ] || exit 40
item kernel "$(uname -r)"
item os "$(sed -n 's/^ID=//p' /etc/os-release 2>/dev/null | tr -d '"')"
item os_version "$(sed -n 's/^VERSION_ID=//p' /etc/os-release 2>/dev/null | tr -d '"')"
item isa "$(field isa)"
item uarch "$(field uarch)"
item mmu "$(field mmu)"
item vendor "$(field mvendorid)"
item marchid "$(field marchid)"
item cores "$(grep -c '^processor' /proc/cpuinfo)"
item available_cores "$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null)"
# Keep kernel CPU lists separate from nproc, which can also reflect a quota.
awk 'NR==1 && length($0)<=1024 && /^[0-9,-]+$/ {print "RVP:cpu_online=" $0}' \
    /sys/devices/system/cpu/online 2>/dev/null
awk '$1=="Cpus_allowed_list:" && length($2)<=1024 && $2~/^[0-9,-]+$/ {print "RVP:cpu_allowed=" $2}' \
    /proc/self/status 2>/dev/null
awk -F: '
    BEGIN {cpu=""; printf "RVP:cpu_marchids="}
    /^[[:space:]]*processor[[:space:]]*:/ {cpu=$2; gsub(/[[:space:]]/, "", cpu)}
    /^[[:space:]]*marchid[[:space:]]*:/ {
        id=$2; gsub(/[[:space:]]/, "", id)
        if (cpu~/^[0-9]+$/ && length(cpu)<=4 && id~/^0x[0-9a-fA-F]+$/ && length(id)<=18) {
            if (++n>4096) {printf "overflow"; exit}
            printf "%s:%s ", cpu, id
        }
        cpu=""
    }
    END {print ""}
' /proc/cpuinfo 2>/dev/null
item memory_kib "$(awk '/^MemTotal:/{print $2}' /proc/meminfo)"
item free_kib "$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
item load1 "$(awk '{print $1}' /proc/loadavg)"
item pagesize "$(getconf PAGESIZE 2>/dev/null)"
dt=/sys/firmware/devicetree/base
[ -d "$dt" ] || dt=/proc/device-tree
if [ -r "$dt/model" ]; then item model "$(tr -d '\000' < "$dt/model")"; fi
if [ -r "$dt/compatible" ]; then item compatible "$(tr '\000' ' ' < "$dt/compatible")"; fi
present devicetree "$dt"
present efi /sys/firmware/efi
present acpi /sys/firmware/acpi/tables
present smbios /sys/firmware/dmi/tables/smbios_entry_point
present kvm /dev/kvm
present iommu /sys/class/iommu
if [ -r /usr/include/tirpc/rpc/rpc.h ] || [ -r /usr/include/rpc/rpc.h ]; then
    echo "RVP:rpc_headers=yes"
fi
for tool in gcc clang cc timeout mktemp; do
    if command -v "$tool" >/dev/null 2>&1; then item "$tool" yes; else item "$tool" no; fi
done
for tool in gcc clang; do
    if command -v "$tool" >/dev/null 2>&1; then
        item "${tool}_version" "$("$tool" -dumpfullversion -dumpversion 2>/dev/null || "$tool" -dumpversion 2>/dev/null)"
    fi
done
freq=/sys/devices/system/cpu/cpu0/cpufreq
for key in scaling_governor cpuinfo_max_freq scaling_cur_freq; do
    if [ -r "$freq/$key" ]; then item "$key" "$(cat "$freq/$key")"; fi
done
for tool in gcc clang cc; do
    if command -v "$tool" >/dev/null 2>&1; then
        item compiler "$tool"
        item compiler_version "$("$tool" -dumpfullversion -dumpversion 2>/dev/null || "$tool" -dumpversion 2>/dev/null)"
        break
    fi
done
item done 1
