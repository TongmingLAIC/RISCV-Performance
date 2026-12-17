"""Strict, declarative inventory. No shell command, secret or arbitrary environment fields."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path

from .common import Problem, checked_name, read_json


@dataclass(frozen=True)
class Profile:
    samples: int
    memory_mib: int
    file_mib: int
    workers: int
    stress_seconds: int
    coremark: bool


PROFILES = {
    "quick": Profile(1, 8, 4, 2, 2, False),
    "standard": Profile(3, 32, 16, 4, 10, True),
    "extended": Profile(5, 64, 32, 8, 60, True),
}


@dataclass(frozen=True)
class ISA:
    mode: str = "plan"
    group: str = "rv64i-I"
    evidence: Path | None = None
    env_file: Path | None = None
    build: bool = False
    prepare: bool = False
    instructions: tuple[str, ...] = ()
    suites: tuple[str, ...] = ()
    per_test: int = 60
    deadline: int = 3600
    hart: int | None = None
    simulator_dir: Path | None = None


@dataclass(frozen=True)
class Device:
    id: str
    platform: str = "auto"
    transport: str = "ssh"
    host: str = ""
    port: int | None = None
    isa: ISA = ISA()
    guest_dir: Path = Path(".work/rvemu")


def _fields(obj, fields, where):
    if not isinstance(obj, dict):
        raise Problem(f"{where} 须为对象")
    invalid = set(obj) - set(fields)
    if invalid:
        raise Problem(f"{where} 含不支持的字段 {', '.join(sorted(invalid))}")


def _integer(value, lower, upper, field):
    if type(value) is not int or not lower <= value <= upper:
        raise Problem(f"{field} 须为 {lower}–{upper} 的整数")
    return value


def _file(item, field, base):
    if field not in item:
        return None
    value = item[field]
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise Problem(f"{field} 需要文件路径")
    return (base / value).resolve()


def _isa(item, base):
    _fields(item, ISA.__dataclass_fields__, "isa")
    mode = item.get("mode", "plan")
    if mode not in ("plan", "evidence", "offline", "hardware", "simulator"):
        raise Problem("isa.mode 须为 plan、evidence、offline、hardware 或 simulator")
    if ("simulator_dir" in item) != (mode == "simulator"):
        raise Problem("simulator 模式需要且仅使用 simulator_dir 指定自检文件目录")
    if mode == "simulator" and (item.get("group", "rv64i-I") != "rv64i-I"
            or set(item) - {"mode", "group", "simulator_dir", "per_test", "deadline"}):
        raise Problem("模拟模式只支持完整的 rv64i-I 测试组和超时设置")
    if ("evidence" in item) != (mode == "evidence"):
        raise Problem("isa.evidence 路径与 evidence 模式需要同时指定")
    for key in ("build", "prepare"):
        if type(item.get(key, False)) is not bool:
            raise Problem(f"{key} 须为布尔值")
    names = {}
    for key in ("instructions", "suites"):
        values = item.get(key, [])
        if not isinstance(values, list) or len(values) > 4096:
            raise Problem(f"{key} 须为数组，最多 4096 项")
        names[key] = tuple(dict.fromkeys(checked_name(v, key) for v in values))
    if mode in ("plan", "evidence") and set(item) - {"mode", "group", "evidence"}:
        raise Problem("计划和证据导入模式不接受上板参数或子集选择")
    return ISA(
        mode, checked_name(item.get("group", "rv64i-I"), "group"),
        _file(item, "evidence", base), _file(item, "env_file", base),
        item.get("build", False), item.get("prepare", False),
        names["instructions"], names["suites"],
        _integer(item.get("per_test", 60), 1, 3600, "per_test"),
        _integer(item.get("deadline", 3600), 10, 172800, "deadline"),
        _integer(item["hart"], 0, 4095, "hart") if "hart" in item else None,
        _file(item, "simulator_dir", base),
    )


def _host(value):
    if not isinstance(value, str) or len(value) > 320 or value.count("@") > 1:
        raise Problem("host 需要 SSH 别名或 [user@]主机")
    user, sep, host = value.rpartition("@")
    if sep and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}", user):
        raise Problem("SSH 用户名无效")
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,252}", host):
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise Problem("SSH 主机名无效，端口请用 port 字段") from exc
        if "%" in host:
            raise Problem("请为带作用域的 IPv6 地址配置 SSH 别名")
    return value


def inventory(obj, base=Path(".")) -> tuple[str, list[Device]]:
    _fields(obj, ("profile", "devices"), "配置")
    profile = obj.get("profile", "standard")
    if not isinstance(profile, str) or profile not in PROFILES:
        raise Problem("profile 须为 quick、standard 或 extended")
    items = obj.get("devices")
    if not isinstance(items, list) or not 1 <= len(items) <= 128:
        raise Problem("devices 需要 1–128 台设备")
    devices = []
    seen = set()
    for item in items:
        _fields(item, Device.__dataclass_fields__, "设备")
        name = checked_name(item.get("id"))
        try:
            ipaddress.ip_address(name)
        except ValueError:
            pass
        else:
            raise Problem("设备 id 将出现在公开报告中，请使用不含 IP 地址的代号")
        if name.lower() in seen:
            raise Problem(f"设备 id 重复 {name}")
        seen.add(name.lower())
        platform = checked_name(item.get("platform", "auto"), "platform")
        transport = item.get("transport", "ssh")
        if transport not in ("ssh", "local", "qemu", "none"):
            raise Problem("transport 须为 ssh、local、qemu 或 none")
        if transport == "none" and platform == "auto":
            raise Problem("没有 Linux 连接时需要显式设置 platform")
        if transport != "ssh" and ("host" in item or "port" in item):
            raise Problem("host 和 port 仅适用于 ssh")
        if "guest_dir" in item and transport != "qemu":
            raise Problem("guest_dir 仅适用于 qemu")
        isa = _isa(item.get("isa", {}), base)
        if transport == "qemu" and isa.mode not in ("plan", "simulator"):
            raise Problem("模拟器不允许混入实板证据或请求 JTAG")
        if transport == "qemu" and platform != "auto":
            raise Problem("模拟器不允许指定为实板平台")
        if isa.mode == "simulator" and (transport != "qemu" or platform != "auto"):
            raise Problem("ACT4 模拟模式只接受 qemu 连接及自动识别的平台")
        if isa.mode not in ("plan", "simulator") and platform == "auto":
            raise Problem("导入、离线和硬件测试须明确 platform")
        devices.append(Device(
            name, platform, transport, _host(item.get("host")) if transport == "ssh" else "",
            _integer(item["port"], 1, 65535, "port") if "port" in item else None,
            isa, _file(item, "guest_dir", base) or Path(".work/rvemu"),
        ))
    return profile, devices


def load(path: Path):
    return inventory(read_json(path), path.resolve().parent)
